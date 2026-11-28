#!/usr/bin/env python3
"""长期记忆抽取：每 N 轮用小模型把对话压成原子事实。

成本控制：
  * 只在每 10 轮触发一次，不是每轮都调。
  * 抽取只看用户原话（助理的回复对「用户是谁」没有信息量，发过去纯烧钱）。
  * 单条 value 长度硬截断，避免模型写小作文。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from openai import OpenAI

from config import (
    EXTRACT_TEMPERATURE,
    LTM_MAX_FACTS_PER_EXTRACT,
    LTM_MAX_VALUE_CHARS,
)
from store import SOURCE_INFERRED, SOURCE_USER, STATUS_CONFIRMED, STATUS_PENDING, Fact

# 这些词一出现，无论模型多自信都只能进 pending。清单第 6 条。
SPECULATIVE_WORDS = (
    "可能", "也许", "大概", "似乎", "好像", "应该", "或许", "不确定",
    "我猜", "估计", "听说", "未必", "说不准",
)

# 纯寒暄、没有信息量的 topic，直接丢弃，别污染长期库。
JUNK_TOPICS = {
    "寒暄", "问候", "闲聊", "打招呼", "聊天", "对话", "无", "空", "null",
    "none", "其他", "未知",
}

PROMPT_TEMPLATE = """你在为角色扮演程序维护一份长期记忆库。任务：从下面这段「用户原话」里，抽出关于**用户本人**的原子事实。

每条事实必须包含字段：
- topic: 细粒度且稳定的英文或中文 key，例如 姓名 / 职业 / 居住地 / 宠物名 / 过敏源 / 生日 / 爱好_音乐 / 正在做的项目 / 称呼偏好。同一个人同一件事必须用同样的 topic。
- value: 一条一事，一句话，不超过 40 字，不要换行，不要多个事实用逗号堆在一起。
  value 要**自带主题词**、脱离上下文也能看懂，别写成只有本人能懂的省略句：
    好：「名字叫小明」「住在上海」「对花生过敏」「生日是 3 月 14 日」
    差：「叫小明」（少了「名字」，别人问「你叫什么」时检索不到）
    差：「上海」（光一个地名，检索不到「我住在哪」）
    差：「过敏」（没说对什么过敏）
  也就是说，value 里要包含 topic 的核心词，方便以后用问法直接命中。
  更重要的是：写「稳定状态」，不要写「变化事件」——
    好：「住在上海」（以后问「我住哪」永远能命中）
    差：「搬到上海了」（只描述了一次搬家，问「我住哪」检索不到）
    好：「对花生过敏」
    差：「昨天吃花生过敏了」（这是一次性事件）
  判断标准：这条 value 明年还成立吗？不成立的就别记，或者改写成成立的说法。
- evidence: 用户的原话片段（可截短）。
- source: 用户明确说出来的写 "user_stated"；你自己推断出来的写 "assistant_inferred"。
- confidence: 0 到 1 的小数。
- importance: 1 普通 / 2 重要 / 3 核心身份信息。

铁律：
1. 用户说的才是事实。凡是用户的原话里没有直接说出的内容，一律不许写成 user_stated。
2. 「可能是」「大概」「好像」这种不确定的说法，要在 value 里原样保留这个不确定性，并且 confidence 不高于 0.4，source 必须是 assistant_inferred。
3. 一条一事。禁止把多件事合成一句话，禁止输出段落。
4. 只写能长期复用的事实（身份、偏好、经历、约定、关系、目标）。纯粹的寒暄、情绪、一次性的闲聊，不要写。
5. 抽不出任何值得长期记住的内容时，返回空数组。
6. 最多 {max_facts} 条，按重要度排序。

已知的既有 topic（同一件事请复用同名 topic，这样新值会覆盖旧值）：
{existing_topics}

输出严格 JSON，不要 markdown 代码块，不要解释：
{{"facts":[{{"topic":"...","value":"...","evidence":"...","source":"...","confidence":0.9,"importance":2}}]}}
"""


@dataclass
class ExtractResult:
    facts: list[Fact]
    raw: str = ""
    error: str = ""


def _strip_fences(text: str) -> str:
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    # 模型有时会在 JSON 前后加话，截取最外层大括号。
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        text = text[start : end + 1]
    return text


def _looks_speculative(value: str, confidence: float) -> bool:
    if confidence < 0.7:
        return True
    return any(w in value for w in SPECULATIVE_WORDS)


def parse_facts(payload: str) -> list[Fact]:
    """把模型的 JSON 解析成 Fact。任何不合规的条目直接丢掉。"""
    try:
        data = json.loads(_strip_fences(payload))
    except (json.JSONDecodeError, TypeError):
        return []

    items = data.get("facts") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return []

    seen: dict[str, Fact] = {}
    for item in items:
        if not isinstance(item, dict):
            continue

        topic = " ".join(str(item.get("topic", "")).split())[:80]
        value = " ".join(str(item.get("value", "")).split())[:LTM_MAX_VALUE_CHARS]
        if not topic or not value:
            continue
        if topic.strip().lower() in JUNK_TOPICS:
            continue

        source = str(item.get("source", "")).strip()
        if source not in {SOURCE_USER, SOURCE_INFERRED}:
            source = SOURCE_INFERRED  # 说不清来源的一律降级，不进事实层

        try:
            confidence = float(item.get("confidence", 0.5))
        except (TypeError, ValueError):
            confidence = 0.5
        confidence = max(0.0, min(1.0, confidence))

        try:
            importance = int(item.get("importance", 2))
        except (TypeError, ValueError):
            importance = 2
        importance = max(1, min(3, importance))

        # 只有「用户直说 + 高置信 + 没有推测词」才算已确认事实。
        if source == SOURCE_USER and not _looks_speculative(value, confidence):
            status = STATUS_CONFIRMED
        else:
            status = STATUS_PENDING

        fact = Fact(
            topic=topic,
            value=value,
            evidence=" ".join(str(item.get("evidence", "")).split())[:200],
            source=source,
            status=status,
            importance=importance,
            confidence=confidence,
        )
        # 同一次输出里 topic 撞车，后来者覆盖（清单第 3 条）。
        seen[topic] = fact

    facts = list(seen.values())
    facts.sort(key=lambda f: (-f.importance, -f.confidence))
    return facts[:LTM_MAX_FACTS_PER_EXTRACT]


def extract(
    client: OpenAI,
    model: str,
    window_messages: list[dict],
    existing_topics: list[str],
    max_facts: int = LTM_MAX_FACTS_PER_EXTRACT,
) -> ExtractResult:
    """调用小模型抽取。window_messages 只包含用户的发言。"""
    user_lines = [
        f"- {m.get('content', '')}"
        for m in window_messages
        if m.get("role") == "user" and str(m.get("content", "")).strip()
    ]
    if not user_lines:
        return ExtractResult(facts=[], raw="", error="")

    topics_text = "、".join(existing_topics[:60]) if existing_topics else "（暂无）"
    system_prompt = PROMPT_TEMPLATE.format(
        max_facts=max_facts, existing_topics=topics_text
    )

    conversation = "用户原话（按时间顺序）：\n" + "\n".join(user_lines)

    try:
        resp = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": conversation},
            ],
            temperature=EXTRACT_TEMPERATURE,
            response_format={"type": "json_object"},
        )
        # 解析也要包在这里面：返回结构异常（被拦截、被代理改写、格式不对）
        # 同样是「抽取失败」，绝不能让主对话崩掉。
        raw = resp.choices[0].message.content or ""
    except Exception as exc:  # noqa: BLE001
        return ExtractResult(facts=[], error=str(exc))

    return ExtractResult(facts=parse_facts(raw), raw=raw)
