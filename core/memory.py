#!/usr/bin/env python3
"""记忆编排：短期窗口 + 长期注入 + 抽取调度 + /memory 命令。"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime

from openai import OpenAI

from config import (
    ACTIVITY_STM_LIMIT,
    CORE_FACTS_ENABLED,
    CORE_FACTS_LIMIT,
    CORE_FACTS_MIN_IMPORTANCE,
    LTM_EXTRACT_EVERY_TURNS,
    PERSONAL_QUERY_BOOST,
    PERSONAL_QUERY_EXTRA,
    RELATED_HISTORY_TURNS,
    RETRIEVAL_TOP_K,
    STM_MAX_TURNS,
)
from extractor import extract as extract_facts
from retrieval import build_injection_block, is_personal_query, retrieve
from store import STATUS_CONFIRMED, Fact, MemoryStore

# 注入块在 system 消息里的位置：紧跟人设，位于「对话规则」之后。
INJECTION_HEADER = "\n\n"

# 人设 prompt 里的占位符，会被这一轮的长期记忆块替换。
MEMORY_MARKER = "{MEMORY}"


@dataclass
class Injection:
    """这一轮要往上下文里塞的东西。"""

    block: str = ""
    hits: list = field(default_factory=list)
    related: list[str] = field(default_factory=list)
    core: list = field(default_factory=list)
    # 情节记忆：过去相关的对话片段（含日期），用于「记得我们聊过…」
    episodes: list[dict] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not self.block and not self.related


class MemoryManager:
    def __init__(
        self,
        store: MemoryStore,
        client: OpenAI | None = None,
        small_model: str = "",
        system_prompt: str = "",
    ) -> None:
        self.store = store
        self.client = client
        self.small_model = small_model
        self.system_prompt = system_prompt

        self.short_term: list[dict] = []   # 最近 STM_MAX_TURNS 轮的 user/assistant
        self.turn = 0                      # 已完成轮数（一问一答算一轮）
        self.pending_utterances: list[str] = []  # 还没被抽取的用户原话
        self.last_extract_turn = 0
        self.last_extract_note = ""

        # 情节记忆 / 会话连续性
        self.session_id = datetime.now().strftime("s%Y%m%d-%H%M%S")
        self.last_seen_ts = 0              # 上次对话最后一条的时间戳
        self.restored = False

        # 屏幕活动观测：本地日志，不占对话轮次，也不会被当成用户发言
        self.activity_log: list[str] = []
        self._activity_lock = threading.Lock()

    # ------------------------------------------------------------ 屏幕活动

    def record_activity(self, line: str) -> None:
        """记一条屏幕活动。

        刻意**不放进 short_term**：
          * 它耗时耗 token，如果每 5 分钟塞一条进对话历史，20 轮的窗口
            很快就会被活动日志挤满，真正的对话反而被挤出去
          * 它在注入时作为独立的「你正在做什么」段落，而不是伪装成对话
        """
        line = " ".join((line or "").split())
        if not line:
            return
        with self._activity_lock:
            self.activity_log.append(line)
            if len(self.activity_log) > ACTIVITY_STM_LIMIT:
                self.activity_log = self.activity_log[-ACTIVITY_STM_LIMIT:]

    def recent_activity(self, count: int = 6) -> list[str]:
        with self._activity_lock:
            return list(self.activity_log[-count:])

    def activity_block(self, count: int = 6) -> str:
        """给模型的「你正在做什么」段落。没有活动就返回空串。"""
        recent = self.recent_activity(count)
        if not recent:
            return ""
        return (
            "[对方最近的电脑活动（本地观测，仅供你了解他在忙什么）]\n"
            + "\n".join(f"  - {line}" for line in recent)
            + "\n\n用法：可以自然地提到（比如「你刚才在改那个脚本？」），"
            "但不要逐条复述，也不要把这些内容当成他对你说的话。"
        )

    # ------------------------------------------------------------ 记录

    def record_user(self, text: str, images: list[str] | None = None) -> None:
        """记一条用户消息。

        **images 必须存下来。** 踩过的坑：原来只存 text，图片是发请求前
        临时挂到消息上的，于是——

            第 1 轮（带图）: 图挂上去 -> 她看得到 ✓
            第 2 轮（不带图）: 从 short_term 重建消息 -> 图没了 ✗
                             她只能说"那张图没到我这边"

        用户报的现象就是这个：发图后第二轮就不记得图了。
        不是上下文长度问题，是图片**从来没进过历史**。

        但 base64 很占 token，所以只保留**最近一张**：
        记新图时先把旧的剥掉，_trim 里也会再兜一次底。
        """
        clean = [u for u in (images or [])
                 if isinstance(u, str) and u.startswith("data:image/")]
        if clean:
            self._drop_old_images()
            content: str | list[dict] = [
                {"type": "text", "text": text or "请看这张图。"},
                *[{"type": "image_url", "image_url": {"url": u}} for u in clean],
            ]
            self.short_term.append({"role": "user", "content": content})
        else:
            self.short_term.append({"role": "user", "content": text})
        self.pending_utterances.append(text)
        # 原始对话进情节记忆（跨会话可见）；只存文字，不存 base64。
        self.store.append_turn("user", text, session=self.session_id)

    def restore_session(self, limit: int | None = None) -> bool:
        """把上一次会话的最近对话接回来。

        为什么需要：short_term 只在内存里，程序一关就空了，于是「今天打开
        她就不记得昨天聊过什么」。这里从 SQLite 的 turns 表恢复最近若干条，
        让对话有连续性（但不重复计入抽取队列，避免重复写事实）。
        """
        limit = limit or max(STM_MAX_TURNS * 2, 20)
        rows = self.store.recent_turns(limit=limit)
        if not rows:
            return False
        self.last_seen_ts = int(rows[-1].get("ts") or 0)
        self.short_term = [
            {"role": row["role"], "content": row["text"]}
            for row in rows
            if row.get("role") in {"user", "assistant"} and row.get("text")
        ]
        # 恢复的对话不算「未抽取的用户原话」，否则会重复抽事实。
        self.pending_utterances = []
        self.turn = sum(1 for m in self.short_term if m["role"] == "user")
        self.restored = True
        return True

    def _drop_old_images(self) -> None:
        """把历史里旧的图片剥掉，只留文字。

        图片留在上下文里是**要给模型看**的，不是存档 ——
        看过的旧图再重复发只是白烧 token。
        所以只保留最近一张，更早的降级成文字。
        """
        for i, msg in enumerate(self.short_term):
            if not isinstance(msg.get("content"), list):
                continue
            texts = [p.get("text", "") for p in msg["content"]
                     if p.get("type") == "text"]
            self.short_term[i] = {
                "role": msg["role"],
                "content": " ".join(t for t in texts if t) or "（发过一张图）",
            }

    def record_assistant(self, text: str) -> None:
        self.short_term.append({"role": "assistant", "content": text})
        self.store.append_turn("assistant", text, session=self.session_id)
        self.turn += 1
        self._trim()

    def _trim(self) -> None:
        """只保留最近 STM_MAX_TURNS 轮。超出部分已被抽取或本就不该带走。"""
        user_idx = [i for i, m in enumerate(self.short_term) if m["role"] == "user"]
        if len(user_idx) <= STM_MAX_TURNS:
            return
        cut = user_idx[len(user_idx) - STM_MAX_TURNS]
        self.short_term = self.short_term[cut:]
        # 理论上不会，但防御一下：窗口不能以 assistant 开头。
        while self.short_term and self.short_term[0]["role"] != "user":
            self.short_term.pop(0)

    # ------------------------------------------------------------ 注入

    def plan_injection(self, user_text: str) -> Injection:
        """为这一轮挑选长期记忆。纯本地计算，不调模型。

        无论有没有命中，都返回一个非空 block —— 约束句必须每轮都在。

        核心身份信息（重要度高、已确认）**常驻**，不参与关键词筛选：
        否则用户问「你还记得我吗」时关键词一条都命中不了，
        模型就会老实回答「我不记得」。
        """
        facts = self.store.injectable()
        core = self.store.core_facts(
            min_importance=CORE_FACTS_MIN_IMPORTANCE, limit=CORE_FACTS_LIMIT
        ) if CORE_FACTS_ENABLED else []

        # 泛问（记得/我们/关于我…）时放宽召回条数，多想起一些
        top_k = RETRIEVAL_TOP_K
        if PERSONAL_QUERY_BOOST and is_personal_query(user_text):
            top_k = RETRIEVAL_TOP_K + PERSONAL_QUERY_EXTRA

        block = build_injection_block(
            user_text,
            facts,
            current_turn=self.turn,
            top_k=top_k,
            core_facts=core,
        )
        hits = retrieve(user_text, facts, current_turn=self.turn, top_k=top_k)
        related = self._related_turns()
        episodes = self.store.search_turns(
            user_text, limit=3, exclude_recent=max(STM_MAX_TURNS * 2, 20)
        )
        return Injection(block=block, hits=hits, related=related, core=core,
                         episodes=episodes)

    def _related_turns(self) -> list[str]:
        """最近几轮的原文（今日话题），作为短期上下文的补充。"""
        if RELATED_HISTORY_TURNS <= 0:
            return []
        pairs: list[str] = []
        for msg in self.short_term:
            if msg["role"] != "user":
                continue
            content = msg["content"]
            if isinstance(content, list):
                # 多模态消息：只取文字部分（这里要的是"上轮说了什么"）
                text = " ".join(p.get("text", "") for p in content
                                if isinstance(p, dict) and p.get("type") == "text")
                pairs.append(text.strip() or "（发了一张图）")
            else:
                pairs.append(str(content))
        return pairs[-RELATED_HISTORY_TURNS:]

    def build_messages(self, injection: Injection) -> list[dict]:
        system = self._render_system(injection)
        return [{"role": "system", "content": system}, *self.short_term]

    @staticmethod
    def _when_text(ts: int) -> str:
        """把时间戳说成人话：刚刚 / 今天 / 昨天 / N 天前。"""
        if not ts:
            return "之前"
        now = datetime.now()
        then = datetime.fromtimestamp(ts)
        days = (now.date() - then.date()).days
        if days <= 0:
            return "今天"
        if days == 1:
            return "昨天"
        if days < 30:
            return f"{days} 天前"
        return then.strftime("%Y-%m-%d")

    def _episode_block(self, episodes: list[dict]) -> str:
        """过去相关对话片段：按时间给日期，供模型自然衔接。"""
        if not episodes:
            return ""
        lines = ["[过去相关的对话（按时间；用来自然衔接，不是完整记录）]"]
        for item in episodes:
            who = "她" if item.get("role") == "user" else "你"
            text = " ".join(str(item.get("text", "")).split())
            if len(text) > 160:
                text = text[:159].rstrip() + "…"
            lines.append(f"- {self._when_text(int(item.get('ts') or 0))} {who}：{text}")
        lines.append(
            "用法：对方提到以前的事时可以自然接上；不确定就说记不清细节，"
            "不要编造没发生过的对话。"
        )
        return "\n".join(lines)

    def _render_system(self, injection: Injection) -> str:
        """把人设和记忆块拼成 system 内容。

        人设里的 {MEMORY} 占位符会被替换成记忆块；没有占位符就追加在末尾。
        """
        block = injection.block
        if MEMORY_MARKER in self.system_prompt:
            system = self.system_prompt.replace(MEMORY_MARKER, block)
        else:
            system = self.system_prompt + INJECTION_HEADER + block

        # 时间感：人类记得「上次聊是什么时候」，模型也需要这个锚点。
        now = datetime.now()
        time_lines = [f"[时间] 现在是 {now:%Y-%m-%d %H:%M}。"]
        if self.last_seen_ts:
            time_lines.append(
                f"你们上次对话在{self._when_text(self.last_seen_ts)}。")
        system += "\n\n" + "\n".join(time_lines)

        # 情节记忆：过去相关片段（含日期）
        episodes = self._episode_block(injection.episodes)
        if episodes:
            system += "\n\n" + episodes

        # 屏幕活动：独立段落，不伪装成对话
        activity = self.activity_block()
        if activity:
            system += "\n\n" + activity

        if injection.related:
            joined = "\n".join(f"- {t}" for t in injection.related)
            system += "\n\n[最近的对话（供衔接语气，不是长期事实）]\n" + joined
        return system

    # ------------------------------------------------------------ 抽取

    def should_extract(self) -> bool:
        return bool(
            self.pending_utterances
            and self.turn > 0
            and self.turn % LTM_EXTRACT_EVERY_TURNS == 0
        )

    def maybe_extract(self) -> str:
        if not self.should_extract():
            return ""
        return self.extract_now()

    def extract_now(self, reason: str = "periodic") -> str:
        """把待抽取的用户原话交给小模型，写入长期库。"""
        if self.client is None or not self.pending_utterances:
            return ""

        topics = [f.topic for f in self.store.all_facts()]
        window = [{"role": "user", "content": t} for t in self.pending_utterances]
        result = extract_facts(
            self.client, self.small_model, window, topics
        )

        self.last_extract_turn = self.turn
        self.pending_utterances = []

        if result.error:
            self.last_extract_note = f"抽取失败：{result.error}"
            return self.last_extract_note
        if not result.facts:
            self.last_extract_note = "本轮没有值得长期记住的新信息。"
            return self.last_extract_note

        saved: list[str] = []
        for fact in result.facts:
            try:
                stored = self.store.upsert(fact, turn=self.turn)
            except ValueError:
                continue
            tag = "覆盖" if stored.replaced else ("待确认" if stored.status != STATUS_CONFIRMED else "记住")
            saved.append(f"{tag} [{stored.id}] {stored.topic}: {stored.value}")

        self.last_extract_note = f"（{reason}）" + "；".join(saved)
        return self.last_extract_note

    def flush(self) -> str:
        """退出前补抽。不足一个周期的尾巴不补就丢了。"""
        if not self.pending_utterances:
            return ""
        return self.extract_now(reason="退出补抽")

    # ------------------------------------------------------------ 命令

    def handle_command(self, text: str) -> str | None:
        """/memory 系列命令。返回要打印的文本；不是命令则返回 None。"""
        lowered = text.strip().lower()
        if lowered == "/memory" or lowered == "/memory list":
            return self.render_memory_list()
        if lowered == "/memory stats":
            return self.render_stats()
        if lowered == "/recall" or lowered.startswith("/recall "):
            return self.render_recall(text.strip()[7:].strip())

        if lowered.startswith("/memory del "):
            return self._cmd_delete(text.strip()[12:].strip())
        if lowered.startswith("/memory confirm "):
            return self._cmd_confirm(text.strip()[16:].strip())
        if lowered.startswith("/memory add "):
            return self._cmd_add(text.strip()[12:].strip())
        if lowered.startswith("/memory "):
            return "用法：/memory | /memory del <id> | /memory confirm <id> | /memory add <topic> = <value> | /memory stats"
        return None

    def render_memory_list(self) -> str:
        facts = self.store.all_facts()
        if not facts:
            return "长期记忆是空的。多聊几轮，或者用 /memory add <topic> = <value> 手工加。"
        lines = [f"长期记忆（{len(facts)} 条）："]
        for f in facts:
            mark = {"confirmed": "✓", "pending": "?", "superseded": "×"}.get(f.status, "?")
            src = {"user_stated": "用户", "manual": "手工", "assistant_inferred": "猜测"}.get(
                f.source, f.source
            )
            lines.append(
                f"  [{f.id}] {mark} {f.topic}: {f.value}"
                f"   （{src}，置信 {f.confidence:.2f}，重要度 {f.importance}）"
            )
        lines.append(
            "  ✓=已确认（当作事实）  ?=待确认（只是「可能是」，召回门槛更高，"
            "注入时会标注，可用 confirm 提升）"
        )
        return "\n".join(lines)

    def render_stats(self) -> str:
        return (
            f"短期窗口：{len([m for m in self.short_term if m['role'] == 'user'])}/{STM_MAX_TURNS} 轮\n"
            f"已完成轮数：{self.turn}\n"
            f"待抽取原话：{len(self.pending_utterances)} 条\n"
            f"长期记忆条数：{self.store.count()}\n"
            f"上次抽取：第 {self.last_extract_turn} 轮 {self.last_extract_note or '（无）'}"
        )

    def render_recall(self, query: str) -> str:
        """离线看检索效果——不花一分钱，方便你调权重。"""
        if not query:
            return "用法：/recall <一句话>"
        hits = retrieve(
            query, self.store.injectable(), current_turn=self.turn, top_k=RETRIEVAL_TOP_K
        )
        if not hits:
            return f"「{query}」没有命中任何长期记忆（阈值之下）。"
        lines = [f"「{query}」命中的长期记忆（按分数降序）："]
        for h in hits:
            lines.append(
                f"  {h.score:.3f}  [{h.fact.id}] {h.fact.topic}: {h.fact.value}"
                f"   命中词：{'、'.join(h.matched) or '（无）'}"
            )
        return "\n".join(lines)

    # ------------------------------------------------------------ 命令实现

    def _cmd_delete(self, arg: str) -> str:
        if not arg.isdigit():
            return "用法：/memory del <id>（id 用 /memory 查）"
        fact_id = int(arg)
        fact = self.store.get(fact_id)
        if not fact:
            return f"没有 id={fact_id} 的记忆。"
        self.store.delete(fact_id)
        return f"已删除 [{fact_id}] {fact.topic}: {fact.value}"

    def _cmd_confirm(self, arg: str) -> str:
        if not arg.isdigit():
            return "用法：/memory confirm <id>"
        fact_id = int(arg)
        fact = self.store.get(fact_id)
        if not fact:
            return f"没有 id={fact_id} 的记忆。"
        self.store.confirm(fact_id)
        return f"已确认 [{fact_id}] {fact.topic}: {fact.value} —— 以后会当作事实注入。"

    def _cmd_add(self, arg: str) -> str:
        if "=" not in arg:
            return "用法：/memory add <topic> = <value>"
        topic, _, value = arg.partition("=")
        topic, value = topic.strip(), value.strip()
        if not topic or not value:
            return "用法：/memory add <topic> = <value>（两边都不能空）"
        fact: Fact = self.store.add_manual(topic, value)
        return f"已写入 [{fact.id}] {fact.topic}: {fact.value}"

    # ------------------------------------------------------------ 清空

    def reset_short_term(self) -> None:
        self.short_term = []
        self.pending_utterances = []
        self.turn = 0

    def all_topics(self) -> list[str]:
        return [f.topic for f in self.store.all_facts()]
