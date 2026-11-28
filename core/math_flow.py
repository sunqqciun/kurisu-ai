#!/usr/bin/env python3
"""数学流程：把路由结果接到具体执行路径上。

三条路：
  calc  —— 主模型 + sympy 工具（function calling）
  proof —— deepseek-reasoner 打证明草稿
  lean  —— 生成 Lean 代码并真正交给 Lean 验证

所有对外文案都遵守一条底线：**不夸大**。「草稿」就说草稿，
Lean 没通过就直说没通过，绝不把模型的声称当成验证结果。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from openai import OpenAI

import lean_tool
import proof_engine
from config import (
    CHAT_TEMPERATURE,
    MATH_TOOL_ENABLED,
    MATH_TOOL_MAX_ROUNDS,
    PROOF_MAX_TOKENS,
)
from math_tool import TOOL_NAME, TOOL_SCHEMA, run_tool_call

MATH_HINT = (
    "\n\n[数学规则]\n"
    "- 涉及任何计算、解方程、化简、求导、积分、极限、等式核验时，"
    "必须调用 sympy_compute 工具拿精确结果，不要自己心算或凭记忆报数值。\n"
    "- 工具返回的是精确符号结果，转述时保留精确形式（例如 1/2 而不是 0.5），"
    "需要近似值再另外说明。\n"
    "- 如果工具报错，就把错因告诉对方，不要绕过去编一个答案。\n"
    "- 保持角色语气，不要变成答题机器。"
)


@dataclass
class MathOutcome:
    """一次数学流程的结果，交给 main 打印。"""

    kind: str = ""
    reply: str = ""              # 最终要说给用户的话
    prelude: list[str] = field(default_factory=list)   # 需要先打印的过程信息
    tool_trace: list[str] = field(default_factory=list)
    drafts: list[str] = field(default_factory=list)    # 证明草稿
    verified: bool | None = None
    model_reply: str = ""        # 交给主模型转述的部分


def _is_reasoner(model: str) -> bool:
    return "reasoner" in (model or "").lower()


def calc_with_tools(
    client: OpenAI,
    model: str,
    user_text: str,
    messages: list[dict],
    max_rounds: int = MATH_TOOL_MAX_ROUNDS,
    user_content=None,
) -> MathOutcome:
    """让模型通过 function calling 调用 sympy，最后流式产出回复。

    messages 应当已包含 system（带记忆注入）与历史；
    这里只负责追加用户输入并处理工具循环。

    user_content：可选的**多模态**用户消息内容（带图片时用）。
    传了它就按它走，不再用 user_text 拼纯文本。
    """
    outcome = MathOutcome(kind="calc")
    content = user_text if user_content is None else user_content
    convo = [*messages, {"role": "user", "content": content}]
    tools = [TOOL_SCHEMA] if MATH_TOOL_ENABLED else None

    for round_index in range(max_rounds):
        kwargs: dict = {"model": model, "messages": convo, "temperature": CHAT_TEMPERATURE}
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"

        try:
            resp = client.chat.completions.create(**kwargs)
        except Exception as exc:  # noqa: BLE001
            outcome.reply = f"（数学工具调用出错了：{exc}）"
            return outcome

        message = resp.choices[0].message
        calls = getattr(message, "tool_calls", None) or []

        if not calls:
            # 模型不需要（或不再需要）工具，这一轮的文本就是答案
            outcome.model_reply = (message.content or "").strip()
            if outcome.model_reply:
                outcome.reply = outcome.model_reply
                return outcome
            # 没内容也没工具调用，强行收尾
            convo.append({"role": "assistant", "content": "……"})
            outcome.reply = "……这一步我没能算出来，换个说法再试一次？"
            return outcome

        # 记录助手发起的工具调用
        convo.append({
            "role": "assistant",
            "content": message.content or "",
            "tool_calls": [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {
                        "name": call.function.name,
                        "arguments": call.function.arguments,
                    },
                }
                for call in calls
            ],
        })

        for call in calls:
            if call.function.name != TOOL_NAME:
                result_text = f"[未知工具 {call.function.name}]"
            else:
                result_text = run_tool_call(call.function.arguments)
                outcome.tool_trace.append(result_text)
            convo.append({
                "role": "tool",
                "tool_call_id": call.id,
                "content": result_text,
            })

    # 轮数用尽：让模型基于已有工具结果直接作答，不再给工具
    convo.append({
        "role": "user",
        "content": "（工具调用次数已达上限）请直接基于上面的计算结果回答，不要再调用工具。",
    })
    try:
        resp = client.chat.completions.create(
            model=model, messages=convo, temperature=CHAT_TEMPERATURE,
        )
        outcome.model_reply = (resp.choices[0].message.content or "").strip()
    except Exception as exc:  # noqa: BLE001
        outcome.model_reply = ""
        outcome.reply = f"（收尾时出错：{exc}）"
        return outcome

    outcome.reply = outcome.model_reply or "……算到一半卡住了。"
    return outcome


def run_proof(
    client: OpenAI,
    question: str,
    context: str = "",
    use_lean: bool = False,
    model: str | None = None,
) -> MathOutcome:
    """证明流程。use_lean=True 时走真正的 Lean 验证。"""
    outcome = MathOutcome(kind="lean" if use_lean else "proof")

    if use_lean:
        status = lean_tool.check_lean()
        if not status.available:
            outcome.prelude.append(
                f"（Lean 环境检测：不可用 —— {status.reason}）"
            )
            outcome.drafts.append(lean_tool.INSTALL_HINT)
            outcome.verified = False
            outcome.reply = (
                "本机没有 Lean，形式化验证做不了。\n"
                "上面是安装方法；装好后我就能真正机器验证，而不是嘴上说说。"
            )
            return outcome
        outcome.prelude.append(f"（Lean 可用：{status.version}）")

    result = proof_engine.prove(
        client, question, context=context, use_lean=use_lean, model=model
    )

    if not result.ok and not result.text:
        outcome.reply = f"证明过程中出错了：{result.error}"
        return outcome

    if use_lean:
        outcome.verified = result.lean_verified
        outcome.drafts.append(result.text)
        if result.lean_verified:
            outcome.prelude.append("（Lean 编译通过，exit 0，无 error / sorry）")
            outcome.reply = (
                "这一条是真的机器验证过了——Lean 接受了我写的证明。\n"
                "……哼，别用那种眼神看我，这种程度本来就不算什么。"
            )
        else:
            outcome.prelude.append(result.lean_output or "（Lean 验证未通过）")
            outcome.reply = (
                "Lean 没接受。上面是它给出的真实报错——"
                "我没法把它算成「证明成功」。\n"
                "要看我写的代码也可以，但没通过就是没通过。"
            )
        return outcome

    # 草稿路线
    if result.reasoning:
        outcome.prelude.append("（思考过程）\n" + result.reasoning)
    outcome.drafts.append(result.text)
    outcome.reply = (
        "上面是我推的证明草稿。**这是草稿，不是机器验证过的结论**，"
        "你自己再核一遍推导。\n"
        "如果你要的是真正形式化的验证，跟我说「用 Lean 证明」，"
        "我把它写成 Lean 代码交给机器检查。"
    )
    return outcome
