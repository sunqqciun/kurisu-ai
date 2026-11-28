#!/usr/bin/env python3
"""统一 agent 循环：模型自主调用工具，多轮直到给出最终回答。

与 math_flow.calc_with_tools 的区别：那个只暴露 sympy，这个暴露全部工具
（文件、执行、上网、sympy）。两者共用同一套审批闸门。

关键：工具结果回传给模型时，外部内容已经被 trust 层包成「数据」。
即使这样，真正的安全仍然靠 permissions —— 模型被骗了也读不到 .ssh、
也发不出数据，因为那两步都需要用户当场批准。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from openai import OpenAI

from agent_tools import TOOL_NAMES, execute, tool_schemas
from config import (CHAT_TEMPERATURE, CHAT_TOOL_MAX_ROUNDS,
                    MAX_REPEAT_TOOL)


@dataclass
class Trace:
    """一次工具调用的记录，用于展示给用户。"""

    name: str
    arguments: str
    ok: bool
    suspicious: bool = False
    denied: bool = False
    preview: str = ""

    def line(self) -> str:
        mark = "✓" if self.ok else ("✗" if self.denied else "!")
        warn = "  ⚠️ 内容含可疑指令" if self.suspicious else ""
        return f"  {mark} {self.name}({self.arguments[:120]}){warn}"


@dataclass
class AgentResult:
    reply: str = ""
    traces: list[Trace] = field(default_factory=list)
    rounds: int = 0
    error: str = ""
    hit_limit: bool = False

    @property
    def had_denial(self) -> bool:
        return any(t.denied for t in self.traces)


def run_agent(
    client: OpenAI,
    model: str,
    messages: list[dict],
    max_rounds: int = CHAT_TOOL_MAX_ROUNDS,
    enabled_tools: list[str] | None = None,
    on_tool=None,
) -> AgentResult:
    """跑一个完整的工具调用循环，直到模型给出不带工具调用的最终回复。

    messages 应当已包含 system 与历史，且**不含**本轮用户输入。
    最后一个元素应当是当前用户消息。
    """
    result = AgentResult()
    convo = list(messages)

    # ---- 让模型知道本轮预算 ----
    # 踩过：预算对模型是黑箱，它按"无限"规划，撞墙后被系统逼着"给最终回答"，
    # 于是编造进度把"完整答案"的形状填满。把预算写进 system 让它自己规划。
    budget = (f"本轮你最多有 {max_rounds} 次工具调用机会。"
              f"长任务要分批做：做不完就如实说明已做到哪一步、还缺什么、下次从哪继续，"
              f"绝不要假装完成或编造进度。")
    if convo and convo[0].get("role") == "system":
        convo[0] = dict(convo[0])
        convo[0]["content"] = (convo[0].get("content", "") or "") + "\n\n" + budget
    else:
        convo.insert(0, {"role": "system", "content": budget})

    tools = tool_schemas(enabled_tools)

    # 卡死检测：同一个调用（同名同参数）重复超过阈值就停
    repeat_count: dict = {}
    stop_reason: str | None = None

    for round_index in range(max_rounds):
        result.rounds = round_index + 1
        try:
            response = client.chat.completions.create(
                model=model,
                messages=convo,
                tools=tools,
                tool_choice="auto",
                temperature=CHAT_TEMPERATURE,
            )
        except Exception as exc:  # noqa: BLE001
            result.error = str(exc)
            return result

        message = response.choices[0].message
        calls = getattr(message, "tool_calls", None) or []

        if not calls:
            result.reply = (message.content or "").strip()
            return result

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
            name = call.function.name
            raw_args = call.function.arguments or "{}"

            # 卡死检测：同一个调用重复超过阈值就停
            key = (name, raw_args)
            repeat_count[key] = repeat_count.get(key, 0) + 1
            if repeat_count[key] > MAX_REPEAT_TOOL:
                stop_reason = (f"同一个调用 {name} 已重复超过 "
                               f"{MAX_REPEAT_TOOL} 次，判定为卡死")
                break

            if name not in TOOL_NAMES:
                payload = f"[未知工具 {name}]"
                result.traces.append(Trace(name=name, arguments=raw_args, ok=False))
            else:
                outcome = execute(name, raw_args)
                payload = outcome.text
                result.traces.append(Trace(
                    name=name, arguments=raw_args, ok=outcome.ok,
                    suspicious=outcome.suspicious, denied=outcome.denied,
                    preview=payload[:200],
                ))
                if on_tool:
                    on_tool(result.traces[-1])

            convo.append({
                "role": "tool",
                "tool_call_id": call.id,
                "content": payload,
            })
        if stop_reason:
            break

    # 收尾（轮数用尽 或 卡死）
    result.hit_limit = True
    if stop_reason:
        tail = (f"（{stop_reason}）请停止重复，如实说明你卡在哪一步、"
                f"已经完成哪些、还缺什么。不要假装完成。")
    else:
        tail = ("（工具调用次数已达上限）请如实说明：你已做到哪一步、"
                "还有哪些没做、下次该从哪继续。绝不要假装完成或编造进度。")
    convo.append({"role": "user", "content": tail})
    try:
        # 刻意**不再传 tools**：这样模型在结构上就无法继续调用工具，
        # 而不是只在提示里"请求"它别调。
        response = client.chat.completions.create(
            model=model, messages=convo, temperature=CHAT_TEMPERATURE,
        )
        message = response.choices[0].message
        result.reply = (getattr(message, "content", "") or "").strip()
        # 兜底：模型仍可能只给工具调用或空内容，不能把空回复丢给用户
        if not result.reply:
            still_calling = getattr(message, "tool_calls", None) or []
            if still_calling:
                names = "、".join(getattr(c.function, "name", "?") for c in still_calling)
                result.reply = (
                    f"（工具调用次数用完了，还想调用 {names}）"
                    "这轮信息不太够，换个更具体的说法再问我一次？"
                )
            else:
                result.reply = "……这轮我没得出结论。换个说法再试一次？"
    except Exception as exc:  # noqa: BLE001
        result.error = str(exc)
    return result
