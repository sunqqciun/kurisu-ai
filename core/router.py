#!/usr/bin/env python3
"""任务路由：判断一条用户输入该走哪条路。

纯正则 + 关键词，本地零成本。设计上刻意保守：
宁可漏判成普通聊天（角色还能顺口聊数学），也不要动不动就触发一次
昂贵的证明调用。

路由结果：
  lean   —— 用户明确要求形式化验证
  proof  —— 数学证明类，交给 deepseek-reasoner 打草稿
  calc   —— 算术/符号计算，交给 sympy
  chat   —— 普通对话
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# 只用它的「题目指代」判定。math_tutor 不反向导入 router，所以没有循环。
import math_tutor

CHAT, CALC, PROOF, LEAN = "chat", "calc", "proof", "lean"
TOOL = "tool"   # 需要环境能力：读文件 / 执行程序 / 上网
TOOLS = "tools"  # 别名，接受外部传 "tools"

# ---------------------------------------------------------------- 触发词

# 明确要求形式化验证
LEAN_PATTERNS = [
    r"\blean\b", r"形式化", r"形式验证", r"机器验证", r"严格证明",
    r"用\s*lean\s*(证明|验证|检查)", r"形式化证明", r"lean4",
]

# 证明类：需要「证明意图」+「数学内容」同时出现，避免误判口语
PROOF_INTENT = [
    r"证明", r"求证", r"证一下", r"论证", r"推导", r"演绎",
    r"反证", r"归纳法", r"数学归纳", r"定理", r"引理", r"命题",
    r"收敛", r"发散", r"整除", r"同余", r"恒等", r"不等式",
    r"是否成立", r"为什么成立", r"一般情形",
]

# 数学内容特征（用来和口语里的「证明」区分开）
MATH_SUBJECT = [
    r"素数", r"质数", r"无理数", r"有理数", r"实数", r"复数", r"整数",
    r"自然数", r"奇数", r"偶数", r"倍数", r"因数", r"约数",
    r"数列", r"级数", r"极限", r"导数", r"积分", r"微分",
    r"矩阵", r"向量", r"群", r"环", r"域", r"模", r"拓扑", r"集合",
    r"概率", r"期望", r"方差", r"排列", r"组合", r"递推", r"闭式",
    r"勾股", r"费马", r"欧拉", r"柯西", r"拉格朗日", r"泰勒", r"傅里叶",
    r"n\s*次", r"\bn\b", r"任意", r"对所有", r"存在",
    # 常见的数学对象，避免「证明：两个奇数的和是偶数」这类漏判
    r"平方", r"立方", r"根号", r"底数", r"对数", r"多项式", r"方程",
    r"函数", r"单调", r"有界", r"连续", r"可导", r"对称", r"等式", r"不等式",
]

# 计算类
CALC_PATTERNS = [
    r"计算", r"算一下", r"算算", r"求解", r"解方程", r"解这个方程",
    r"化简", r"展开", r"因式分解", r"求导", r"求积分", r"积分", r"微分",
    r"求极限", r"极限", r"等于多少", r"是多少", r"求值", r"估值",
    r"验证一下", r"核对", r"检查一下这个等式", r"解出",
    r"矩阵", r"行列式", r"特征值", r"特征向量",
]

# 需要动用「环境能力」（读文件 / 执行程序 / 上网）的特征
TOOL_PATTERNS = [
    # 文件与目录
    r"文件", r"目录", r"文件夹", r"路径", r"磁盘", r"硬盘",
    r"读一下", r"读读", r"打开.*(文件|目录)", r"看看.*(文件|目录)",
    r"帮我找", r"找一下", r"搜索一下文件", r"列出",
    r"\.(py|txt|md|json|log|cfg|ini|yaml|yml|toml|csv|js|ts|html|css|xml|sh|bat|ps1)\b",
    r"[A-Za-z]:\\", r"~/", r"\.\./",
    # 执行
    r"运行", r"执行", r"跑一下", r"调用", r"启动",
    r"\bgit\b", r"\bffmpeg\b", r"\bpip\b", r"\bnpm\b", r"\bdocker\b",
    r"命令行", r"终端", r"shell", r"cmd",
    # 上网
    r"搜索", r"搜一下", r"谷歌", r"百度", r"必应", r"查一下", r"查查",
    r"上网", r"网上", r"网页", r"网址", r"链接", r"网站",
    r"https?://", r"www\.",
    # 实时信息：必须带查询意图，否则「今天天气不错」这种闲聊会被误判
    r"(查|搜|看|知道|告诉我).{0,6}(天气|新闻|股价|汇率|比分|日程)",
    r"(天气|新闻|股价|汇率).{0,4}(怎么样|如何|多少|是什么)",
]

# 数学符号特征
SYMBOL_PATTERNS = [
    r"\d+\s*[\+\-\*/^]\s*\d+",          # 3+4
    r"[a-zA-Z]\s*\^\s*\d",              # x^2
    r"\bsqrt\s*\(", r"\bsin\s*\(", r"\bcos\s*\(", r"\btan\s*\(",
    r"\blog\s*\(", r"\bln\s*\(", r"\bexp\s*\(",
    r"\bMatrix\s*\(", r"\bpi\b", r"\\pi", r"\\frac", r"\bfrac\b",
    r"\bintegral\b", r"∫", r"∑", r"√", r"±",
    r"=\s*[a-zA-Z0-9\(]",               # 含等号且右边是式子
    r"[a-zA-Z]\s*=\s*[-0-9]",           # x = 3
]

# 明显是普通聊天里的「数字」，不要触发计算
CASUAL_NUMBER = [
    r"^\s*\d+\s*(岁|年|月|日|点|分|秒|个|人|次|遍|块|元|级|楼|路|号线)\s*[?？。！!]*$",
    r"今天.*(几号|星期几|礼拜几)",
]

_CALC_RE = [re.compile(p, re.IGNORECASE) for p in CALC_PATTERNS]
_TOOL_RE = [re.compile(p, re.IGNORECASE) for p in TOOL_PATTERNS]
_SYMBOL_RE = [re.compile(p) for p in SYMBOL_PATTERNS]
_LEAN_RE = [re.compile(p, re.IGNORECASE) for p in LEAN_PATTERNS]
_PROOF_RE = [re.compile(p) for p in PROOF_INTENT]
_SUBJECT_RE = [re.compile(p) for p in MATH_SUBJECT]
_CASUAL_RE = [re.compile(p) for p in CASUAL_NUMBER]


@dataclass
class Route:
    kind: str = CHAT
    reasons: list[str] = field(default_factory=list)
    forced: bool = False

    def __str__(self) -> str:
        return self.kind


def _hits(text: str, patterns: list[re.Pattern]) -> list[str]:
    out = []
    for pattern in patterns:
        match = pattern.search(text)
        if match:
            out.append(match.group(0))
    return out


def classify(text: str) -> Route:
    """判断输入的路由。"""
    raw = (text or "").strip()
    if not raw:
        return Route(CHAT)

    # 口语里的数字别当计算题
    if any(p.match(raw) for p in _CASUAL_RE):
        return Route(CHAT, ["像普通聊天里的数字"])

    lean_hits = _hits(raw, _LEAN_RE)
    if lean_hits:
        return Route(LEAN, [f"命中形式化关键词 {lean_hits}"])

    proof_hits = _hits(raw, _PROOF_RE)
    subject_hits = _hits(raw, _SUBJECT_RE)
    symbol_hits = _hits(raw, _SYMBOL_RE)
    calc_hits = _hits(raw, _CALC_RE)
    tool_hits = _hits(raw, _TOOL_RE)

    # 证明类：需要证明意图，且（有数学主题 或 有数学符号）
    # 单说「证明」而没有任何数学内容，当普通对话处理
    if proof_hits and (subject_hits or symbol_hits):
        return Route(
            PROOF,
            [f"证明意图 {proof_hits[:3]}", f"数学内容 {(subject_hits + symbol_hits)[:3]}"],
        )

    # 计算类：有计算指令，或明显的算式
    if calc_hits:
        return Route(CALC, [f"计算指令 {calc_hits[:3]}"])
    if symbol_hits:
        return Route(CALC, [f"算式特征 {symbol_hits[:3]}"])

    # 环境能力：读文件 / 执行 / 上网
    if tool_hits:
        return Route(TOOL, [f"环境能力特征 {tool_hits[:3]}"])

    # 题目指代：用户没复述题面，而是指着图或上文说「这道题」。
    #
    # 为什么放在这里：实测「写一下这道题」「这道题怎么做」这些**最常见**的
    # 问法一条都不命中下面的模式（那里只有「是多少」「计算」这类动作词），
    # 于是被判成 chat -> 走普通聊天流 -> 模型随手给个答案不写过程。
    # 用户反馈的「偶尔只输出简短答案」根因就在这。
    #
    # 只查「题目指代」这一类，不把整个数学意图表搬过来：
    # 那张表里有些模式（比如 \bsin\b）单独出现时语义还不够明确，
    # 交给上层 math_tutor.looks_like_math 判断更合适。
    if math_tutor.looks_like_problem_reference(raw):
        return Route(CALC, ["题目指代（题面在图里或上文里）"])

    # 只有数学主题词、没有动作，也算计算（比如「x^2-1 的根」其实已由 symbol 覆盖）
    if subject_hits and len(subject_hits) >= 2 and symbol_hits:
        return Route(CALC, [f"数学主题 {subject_hits[:3]}"])

    return Route(CHAT, ["没有命中计算或证明特征"])


def classify_with_override(text: str, override: str | None) -> Route:
    """命令强制指定路由。"""
    if override == TOOLS:
        override = TOOL
    if override in {CALC, PROOF, LEAN, CHAT, TOOL}:
        return Route(override, [f"由命令强制为 {override}"], forced=True)
    return classify(text)


# ---------------------------------------------------------------- 上下文指代
#
# 纯关键词路由有个硬伤：用户说「你能解决这个问题吗」时，句子里没有数学内容，
# 但「这个问题」指的很可能是上一轮的数学题，也可能是上一轮「读不了 PDF」那件事。
# 单看当前句必然猜错。这里用最近的对话历史补上指代解析。

# 指代/承接类说法：出现这些词，说明这句话单独看没有完整语义，要回看上一轮。
# 具体正则见下方 is_deictic 附近（那里带了「长句保护 + 具体名词排除」）。

# 上一轮助理表示「做不到/缺能力」——此时的「解决这个问题」多半是「把能力补上」。
_FAILURE_RE = re.compile(
    r"读不了|没有.{0,10}(工具|解析|能力)|无法|不可用|失败|报错|不支持|做不到|不行"
)


def _content_text(content) -> str:
    """从字符串或多模态 content 里取文字部分。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            str(part.get("text", ""))
            for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        )
    return ""


def _content_has_image(content) -> bool:
    return isinstance(content, list) and any(
        isinstance(part, dict) and part.get("type") == "image_url"
        for part in content
    )


def is_deictic(text: str) -> bool:
    """判断这句话是不是在「指代上文」。

    两个保护，防止把自包含的长任务误判成指代：

    1. **长度保护**：真正指代上文的句子都很短（「继续」「它」「这个问题」
       「你能解决吗」）。长句自带完整信息，不需要猜，直接判为不指代。
       踩过：用户发「我桌面的近世代数文件夹里有教材……答案保存到这个文件夹下面」
       这句 90 字、完全自包含，却因为含「这个文件夹」被判成指代，
       而上一轮恰好是数学题 → 强行改道数学流 → 数学流没有 list_dir/read_file
       → agent 只能去调 run_program(ls)/python3 → 死路。
    2. **具体名词不算指代**：「这个文件夹」「那个目录」是正常名词短语，
       不是在指代上文。只有「这个」「这个问题」这类才是指代。

    另外补上「这道题」「那道题」——原正则只认「这个/那个」，漏掉了「这题」。
    """
    t = text or ""
    if len(t) > 40:
        return False
    return bool(_DEICTIC_RE.search(t))


# 「这个/那个」后面跟这些具体名词时，是名词短语而不是指代
_CONCRETE_NOUN = r"(?:文件夹|目录|路径|磁盘|盘|文档夹)"

_DEICTIC_RE = re.compile(
    r"这个(?!%s)|那个(?!%s)|" % (_CONCRETE_NOUN, _CONCRETE_NOUN) +
    r"这道题|那道题|这题|那题|它|上面|刚才|上一条|上轮|之前|继续|接着|还是|换个|"
    r"你能|能不能|可不可以|怎么办|解决(?!.*(计算|积分|方程))|处理一下|修一下"
)


def _scan_history(history: list[dict]) -> tuple[str, bool, list[str]]:
    """取最近一轮 user 文本（是否带图）和最近两轮 assistant 文本。"""
    last_user = ""
    last_user_has_image = False
    recent_assistant: list[str] = []
    for item in reversed(history or []):
        role = item.get("role")
        content = item.get("content")
        if role == "assistant" and len(recent_assistant) < 2:
            recent_assistant.append(_content_text(content))
        elif role == "user" and not last_user:
            last_user = _content_text(content)
            last_user_has_image = _content_has_image(content)
        if last_user and recent_assistant:
            break
    return last_user, last_user_has_image, recent_assistant


def resolve_reference(message: str, history: list[dict] | None) -> str | None:
    """结合最近对话，解析「这个问题/它/继续」指的是什么。

    返回覆盖后的路由；返回 None 表示「当前句自己已经说清楚了，不用猜」。
    这里刻意保守：只在有明显指代词时才覆盖，避免把普通提问乱改道。
    """
    if not history or not is_deictic(message):
        return None

    last_user, last_user_has_image, recent_assistant = _scan_history(history)

    # 上一轮在说「这件事我做不到」→ 用户问「你能解决吗」= 把能力补上，
    # 该走带工具的 agent，而不是数学推导。
    if any(_FAILURE_RE.search(t or "") for t in recent_assistant):
        return TOOL

    # 上一轮用户发的是数学题（文字或图片）→「这个问题」= 那道题
    if last_user_has_image or (last_user and math_tutor.looks_like_math(last_user)):
        return CALC

    return CHAT


def reference_hint(message: str, history: list[dict] | None) -> str:
    """给模型的「指代提示」：明确告诉他这句话在承接哪件事。

    只靠关键词把路由改对还不够——进了对的路径，模型仍可能反问
    「你说的是哪个问题」。这句提示把上下文的解读直接写进 system。
    """
    if not history or not is_deictic(message):
        return ""
    last_user, last_user_has_image, recent_assistant = _scan_history(history)
    failure = next((t for t in recent_assistant if _FAILURE_RE.search(t or "")), "")
    if failure:
        snippet = " ".join(failure.split())[:80]
        return (
            "[上下文指代] 用户这句话是在承接上一轮，不是新问题。"
            f"上一轮你说过：「{snippet}」。"
            "他现在问「你能解决吗」，意思是请你把**那件事**解决掉"
            "（比如用可用工具试一次、换一种方法），不要反问是哪个问题。"
            "能解决就直接做；不能就说明具体缺什么。"
        )
    if last_user_has_image or (last_user and math_tutor.looks_like_math(last_user)):
        return (
            "[上下文指代] 用户这句话指的是上一轮那道数学题，"
            "请按那道题继续，不要当成新问题。"
        )
    return ""


# 「第X题 / 第X问 / 第X小题」：用户没复述题面，指的是之前读过的文件里的某道题。
# 这不是指代词（reference_hint 不触发），但同样要回看上一轮读的文件。
_PROBLEM_NUM_RE = re.compile(r"第\s*[一二三四五六七八九十百\d]+\s*[题问小题]")
# 上一轮在读文件的证据：文件扩展名，或用户/助手明确提到 PDF。
_FILE_READ_RE = re.compile(r"\.pdf|\.docx?|\.pptx?|PDF", re.IGNORECASE)


def problem_reference_hint(message: str, history: list[dict] | None) -> str:
    """「第三题你也做一下？」这类：指之前读的文件里的第 X 题。

    不是指代词（reference_hint 不触发），但同样要回看上一轮读的文件。
    只在上轮确实在读文件（PDF/Word/PPT）时提示，避免把无关的「第三题」
    强行解读成文件指代。
    """
    if not history or not _PROBLEM_NUM_RE.search(message or ""):
        return ""
    last_user, _, recent_assistant = _scan_history(history)
    evidence = " ".join([last_user or ""] + list(recent_assistant))
    if not _FILE_READ_RE.search(evidence):
        return ""
    return (
        "[题目指代] 用户这句话里的「第X题」指的是**上一轮读的那个文件**"
        "（PDF/Word/PPT）里的第X题。请先用 list_dir / search_files 重新找到"
        "那个文件，再用 read_pdf / read_pdf_pages / read_document 重新读出"
        "第X题的原始题面，**复述题面给用户确认后再作答**，不要凭记忆或编造题面。"
    )
