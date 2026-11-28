#!/usr/bin/env python3
"""规则检索：jieba 关键词打分，零额外 API 调用。

打分 = 归一化词重合 * W_TOKEN
     + 字符二元组重合 * W_BIGRAM   (中文兜底：分词切不出也能对上字)
     + 重要度 * W_IMPORTANCE
     + 时间衰减

用 IDF 压掉「我 / 是 / 你」这类到处都有的词，避免高频词把分数刷上去。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

import jieba

from config import (
    DECAY_HALFLIFE_TURNS,
    PENDING_SCORE_FACTOR,
    PENDING_TOP_K,
    RELATED_HISTORY_TURNS,
    RETRIEVAL_MIN_SCORE,
    RETRIEVAL_TOP_K,
    W_BIGRAM,
    W_CHAR,
    W_IMPORTANCE,
    W_TOKEN,
)
from store import STATUS_CONFIRMED, Fact

# ------------------------------------------------------------------ 分词

# 明显没有检索价值的词。宁可少召回，也别拿这些词去匹配记忆。
STOPWORDS = {
    "的", "了", "是", "在", "我", "你", "他", "她", "它", "我们", "你们", "他们",
    "这", "那", "这个", "那个", "什么", "怎么", "怎样", "为什么", "哪", "哪里",
    "一个", "一下", "一些", "有", "没有", "不", "没", "也", "都", "就", "还",
    "要", "会", "能", "可以", "和", "与", "跟", "对", "把", "被", "给", "让",
    "吗", "呢", "吧", "啊", "哦", "嗯", "呀", "嘛", "然后", "因为", "所以",
    "但是", "而且", "如果", "虽然", "以及", "或者", "还是", "只是", "已经",
    "知道", "觉得", "认为", "时候", "东西", "事情", "问题", "现在", "今天",
    "ok", "yes", "no", "the", "a", "an", "is", "are", "to", "of", "and", "in",
}

_TOKEN_OK = re.compile(r"^[0-9a-zA-Z\u4e00-\u9fff]+$")


def tokenize(text: str) -> list[str]:
    """jieba 分词 + 过滤。返回保留顺序的词列表（保留重复，用于算覆盖率）。"""
    if not text:
        return []
    out: list[str] = []
    for raw in jieba.cut(text):
        word = raw.strip().lower()
        if not word or word in STOPWORDS:
            continue
        if len(word) == 1 and not _TOKEN_OK.match(word):
            continue
        if not _TOKEN_OK.match(word):
            continue
        out.append(word)
    return out


def bigrams(text: str) -> set[str]:
    """中文/字母数字的字符二元组，分词切不出来时的兜底匹配。

    只保留至少一个汉字或长度 >= 2 的字母数字串的二元组；
    纯标点、纯单字的碎片一律不留，否则「天」「不」这种字会到处乱命中。
    """
    chars = [c.lower() for c in (text or "") if _TOKEN_OK.match(c)]
    out: set[str] = set()
    for i in range(len(chars) - 1):
        gram = chars[i] + chars[i + 1]
        if any("\u4e00" <= c <= "\u9fff" for c in gram) or len(gram) >= 2:
            out.add(gram)
    return out


_CJK = re.compile(r"[\u4e00-\u9fff]")


def cjk_chars(text: str) -> set[str]:
    """单个汉字集合（保留给测试/调试用）。"""
    return {c for c in (text or "") if _CJK.match(c)}


def _symbols(text: str) -> str:
    """压成符号串：去掉所有空白和标点，只留汉字和字母数字。"""
    return "".join(c.lower() for c in (text or "") if _TOKEN_OK.match(c))


def char_match_rate(query: str, doc: str) -> float:
    """查询有多少比例的连续字符片段能在 doc 里找到。

    为什么不用「单字重合率」：单个汉字（的/是/天/我）几乎在任何一句里都出现，
    按单字算重合会到处误召回。改成要求**连续两个及以上字符**成片匹配，
    才有资格算命中；单字连续片段单独处理并降权。

    例：query「我叫什么来着」里有连续片段「叫」，
        doc「叫小明」里也有「叫」-> 记为 1 个字命中。
    """
    q, d = _symbols(query), _symbols(doc)
    if not q or not d:
        return 0.0

    matched = [False] * len(q)
    i = 0
    while i < len(q):
        # 从当前位置找最长能匹配上的片段（必须包含至少一个字符，即 j >= i+1）
        best = 0
        for j in range(len(q), i, -1):
            piece = q[i:j]
            if piece and piece in d:
                best = j - i
                break
        if best >= 2:
            for k in range(i, i + best):
                matched[k] = True
            i += best
        else:
            i += 1

    # 连续片段为主，孤立单字只给三分之一权重
    score, i = 0.0, 0
    while i < len(q):
        if not matched[i]:
            i += 1
            continue
        j = i
        while j < len(q) and matched[j]:
            j += 1
        run = j - i
        score += run if run >= 2 else run / 3.0
        i = j

    # 单字回退层：词形不一致时（「住在上海」vs「我现在住在哪里」）唯一的线索
    # 可能就剩一个字。给很低的分母权重，保证它单独不足以越过精度闸门。
    if score == 0.0:
        single = sum(1 for c in set(q) if c in d)
        score = single / len(q) / 3.0

    return score / len(q)


# ------------------------------------------------------------------ 查询扩展

# 用户问「我的名字是什么」，长期库里存的是「名字: 小明」。
# 中文里同一件事有太多问法，纯词面匹配必然漏。这里做一层**本地、零成本**的
# 同义词扩展：把问法归一到 topic 常用的说法上。
# 维护成本极低（就是个字典），比为了召回再去调一次模型便宜得多。
QUERY_SYNONYMS: dict[str, tuple[str, ...]] = {
    "名字": ("姓名", "名字", "叫什么", "称呼"),
    "姓名": ("姓名", "名字", "叫什么", "称呼"),
    "叫什么": ("姓名", "名字"),
    "职业": ("职业", "工作", "做什么", "上班", "公司"),
    "工作": ("职业", "工作", "上班", "公司"),
    "做什么": ("职业", "工作"),
    "住所": ("城市", "住", "住在", "在哪"),
    "住在": ("城市", "住", "住所"),
    "城市": ("城市", "住", "在哪"),
    "宠物": ("宠物", "猫", "狗", "养"),
    "猫": ("宠物", "猫"),
    "音乐": ("音乐", "听", "喜欢听", "乐队", "歌"),
    "过敏": ("过敏", "过敏源"),
    "生日": ("生日", "出生", "几月", "哪天"),
    "项目": ("项目", "在做", "开发", "工作"),
    "称呼": ("称呼", "叫", "名字"),
    "睡觉": ("作息", "睡觉", "睡", "几点"),
    "作息": ("作息", "睡觉", "睡"),
}


def expand_query(text: str) -> list[str]:
    """返回问法对应的「探针」列表：原句 + 每个命中的同义词组。

    刻意返回多组而不是拼成一句：拼成一句会让 IDF 分母混入一堆文档里
    根本不可能出现的词，把覆盖率稀释掉，反而漏召回。分组打分再取最大值，
    同义词就只能提高召回、不会拉低原句的分数。
    """
    probes = [text]
    lowered = (text or "").lower()
    for trigger, syns in QUERY_SYNONYMS.items():
        if trigger in lowered:
            probes.append(" ".join(syns))
    return probes


# ------------------------------------------------------------------ 泛问识别

# 「你还记得我吗」「我们聊过什么」这类问法，关键词往往一条都命中不了。
# 命中这些特征时放宽召回条数，让模型多想起一些。
_PERSONAL_QUERY = [
    re.compile(p) for p in (
        r"记得", r"记不记得", r"还记得", r"认识我", r"了解我",
        r"关于我", r"我的事", r"我的情况", r"我是谁", r"我的资料",
        r"我们(聊|说|谈)过", r"之前(说|聊|提)过", r"以前(说|聊|提)过",
        r"我说过什么", r"你(都)?知道我", r"我的信息",
        r"(说说|讲讲|介绍).{0,4}我",
    )
]


def is_personal_query(text: str) -> bool:
    """是否是「跟对方本人有关」的泛问。"""
    raw = (text or "").strip()
    if not raw:
        return False
    return any(p.search(raw) for p in _PERSONAL_QUERY)


# ------------------------------------------------------------------ 结果

@dataclass
class Retrieved:
    fact: Fact
    score: float
    matched: list[str]

    def line(self) -> str:
        return f"{self.fact.topic}: {self.fact.value}"


def _fact_text(fact: Fact) -> str:
    """事实的可检索文本（含 topic）。"""
    return f"{fact.topic} {fact.value} {fact.evidence}"


def _fact_value_text(fact: Fact) -> str:
    """只含 value/evidence 的文本，用于单字信号。

    刻意排除 topic：否则「姓名」这个 topic 里的「名」字会去匹配所有
    带「名」的提问，凭空制造重合。
    """
    return f"{fact.value} {fact.evidence}"


def _idf(token: str, doc_freq: dict[str, int], n_docs: int) -> float:
    df = doc_freq.get(token, 0)
    return math.log((n_docs + 1) / (df + 1)) + 1.0


def retrieve(
    query: str,
    facts: list[Fact],
    top_k: int = RETRIEVAL_TOP_K,
    min_score: float = RETRIEVAL_MIN_SCORE,
    current_turn: int = 0,
    max_pending: int | None = PENDING_TOP_K,
) -> list[Retrieved]:
    """按关键词重合度给长期记忆打分排序。纯本地计算。

    关键点：词分和二元组分都做 IDF 归一化。否则「重要度」这一项自己就能
    把一条无关记忆顶过阈值，出现「问天气却召回了猫」这种误召回。
    """
    query = (query or "").strip()
    if not query or not facts:
        return []

    # 把问法拆成探针（原句 + 各同义词组），逐组打分取最大值。
    probes = expand_query(query)
    probe_sets = [
        (set(tokenize(p)), bigrams(p))
        for p in probes
        if tokenize(p) or bigrams(p)
    ]
    if not probe_sets:
        return []

    # 字符匹配仍用原句，避免把同义词的字面也算成重合。
    q_char_text = query if _symbols(query) else probes[0]

    # 缓存每条事实的分词特征，并统计文档频率（IDF 用）。
    docs: list[tuple[Fact, set[str], set[str]]] = []
    token_df: dict[str, int] = {}
    gram_df: dict[str, int] = {}
    for fact in facts:
        text = _fact_text(fact)
        toks = set(tokenize(text))
        grams = bigrams(text)
        docs.append((fact, toks, grams))
        for token in toks:
            token_df[token] = token_df.get(token, 0) + 1
        for gram in grams:
            gram_df[gram] = gram_df.get(gram, 0) + 1

    n_docs = max(1, len(docs))
    results: list[Retrieved] = []

    def coverage(query_units: set[str], doc_units: set[str], df: dict[str, int]) -> float:
        """命中单位的 IDF 和 / 查询单位的 IDF 和 -> 0..1"""
        if not query_units:
            return 0.0
        denom = sum(_idf(u, df, n_docs) for u in query_units)
        if not denom:
            return 0.0
        return sum(_idf(u, df, n_docs) for u in (query_units & doc_units)) / denom

    for fact, toks, grams in docs:
        token_score = max(
            (coverage(ps, toks, token_df) for ps, _ in probe_sets), default=0.0
        )
        gram_score = max(
            (coverage(pg, grams, gram_df) for _, pg in probe_sets), default=0.0
        )
        # 连续字符命中率：只在 value/evidence 上算，topic 不算，
        # 否则「姓名」这个 topic 里的「名」会去凑所有带「名」的提问。
        char_score = char_match_rate(q_char_text, _fact_value_text(fact))

        # 精度闸门：只有词层明确命中，或者字面大片重合，才允许进候选。
        # 光靠 importance 蹭过阈值的一律挡掉——这是防误召回的关键一步。
        if token_score < 0.34 and char_score < 0.5:
            continue

        relevance = (
            W_TOKEN * token_score
            + W_BIGRAM * gram_score
            + W_CHAR * char_score
        )
        if relevance <= 0.0:
            continue

        importance_score = (fact.importance - 1) / 2.0  # 1..3 -> 0..1

        # 时间衰减只作用在「内容和问题确实相关」的部分上，
        # 重要度不衰减，否则老的核心身份信息会凭空消失。
        decay = 1.0
        if current_turn and DECAY_HALFLIFE_TURNS > 0:
            age = max(0, current_turn - fact.turn_created)
            decay = 0.5 ** (age / DECAY_HALFLIFE_TURNS)

        score = relevance * decay + W_IMPORTANCE * importance_score

        # 待确认事实用更高的门槛（清单第 6 条）：它只是「可能是」，
        # 不该像已确认事实那样容易被翻出来当谈资。
        if fact.status != STATUS_CONFIRMED and score < min_score * PENDING_SCORE_FACTOR:
            continue

        if score < min_score:
            continue

        matched = sorted(
            {t for ps, _ in probe_sets for t in (ps & toks)}
        )
        results.append(Retrieved(fact=fact, score=score, matched=matched))

    results.sort(key=lambda r: (-r.score, -r.fact.importance, -r.fact.updated_at))

    # 待确认事实总额外限流：最多带这么多条进上下文。
    if max_pending is not None:
        kept: list[Retrieved] = []
        pending_used = 0
        for item in results:
            if item.fact.status != STATUS_CONFIRMED:
                if pending_used >= max_pending:
                    continue
                pending_used += 1
            kept.append(item)
        results = kept

    return results[:top_k]


def build_injection_block(
    query: str,
    facts: list[Fact],
    current_turn: int = 0,
    top_k: int = RETRIEVAL_TOP_K,
    core_facts: list[Fact] | None = None,
) -> str:
    """拼成注入用的文本。清单第 4 条在这里落地。

    分两部分：
      * 核心记忆（core_facts）—— **常驻**，不参与关键词筛选。
        这样「你还记得我吗」这种泛问也能答上来。
      * 相关记忆 —— 本轮关键词命中的。

    约束句永远都会输出，哪怕一条都没命中。这是刻意的——
    如果没命中就不注入任何东西，模型反而会开始自由发挥、脑补对方的信息。
    明确告诉它「没有任何相关记忆」，才是最省事也最准的做法。
    """
    hits = retrieve(query, facts, top_k=top_k, current_turn=current_turn)
    matched_ids = {h.fact.id for h in hits}

    # 核心记忆里去掉已经被相关检索命中的，避免同一行出现两次
    core = [f for f in (core_facts or []) if f.id not in matched_ids]

    sections: list[str] = ["[关于对方的长期记忆]"]

    if core:
        sections.append("· 基本信息（一直有效）：")
        sections.extend(f"  - [{f.id}] {f.topic}: {f.value}" for f in core)

    if hits:
        sections.append("· 与本次话题相关：")
        sections.extend(f"  - [{h.fact.id}] {h.fact.topic}: {h.fact.value}" for h in hits)

    if not core and not hits:
        sections.append("（没有任何相关记忆）")

    pending = [h for h in hits if h.fact.status != "confirmed"]
    if pending:
        ids = "、".join(f"[{h.fact.id}]" for h in pending)
        sections.append(
            f"其中 {ids} 只是待确认的推测，只能当作「你猜的」，"
            "不要当成事实来说，除非对方确认过。"
        )

    if core or hits:
        sections.append(
            "\n使用规则：只许使用上面列出的记忆。"
            "没列出来的一律当作不知道，不要推断、不要补充、不要现编。\n"
            "上面的「基本信息」说明你**认识对方**——不要再说"
            "「我不认识你」「我没有任何关于你的记录」这种话。"
        )
    else:
        sections.append(
            "\n使用规则：只许使用上面列出的记忆（现在是空的）。"
            "对方的相关信息你一律不知道，直接问对方，不要推断、不要补充、不要现编。"
        )

    return "\n".join(sections)
