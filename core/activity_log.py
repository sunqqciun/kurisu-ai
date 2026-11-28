#!/usr/bin/env python3
"""红莉栖（Amadeus）的行为流水账 —— 给真帆（管理者）读的**事实记录**。

## 和 applog 的区别

* `applog` 是给调试看的平铺日志：字段截断（args/result 各 800 字符）、
  没有「一轮」的边界。
* `activity_log` 是给「第二人格（真帆）」读的结构化流水账：**每轮一条**，
  记用户消息、完整工具调用、最终回复、成败与失败原因。

## 信任边界（为什么可信）

* **只由 harness 代码写**（`generate()` 起止、`_agent_stream` 逐工具记录），
  红莉栖的模型从头到尾接触不到这个模块，也不知道自己在被记录。
* 工具的参数和返回结果由**代码**在执行后记录，不是听红莉栖自述——她说谎，
  记录也不会跟着变。

## 数据量

只保留最近 `MAX_ROUNDS` 轮（真帆的观察窗口是「近几轮」，不需要全历史）。
"""

from __future__ import annotations

import time
from collections import deque

MAX_ROUNDS = 10

# 单个字段（参数/结果）存储上限。写文件时 args 里带着完整内容，16KB 也能进，
# 但结果这一侧一般很短；给 16KB 足够覆盖，又不至于失控。
FIELD_CAP = 16 * 1024

_rounds: deque[dict] = deque(maxlen=MAX_ROUNDS)
_current: dict | None = None


def start_round(user_msg: str) -> None:
    """新一轮开始。调用方：generate()。"""
    global _current
    _current = {
        "ts": time.time(),
        "user": (user_msg or "").strip(),
        "tools": [],
        "reply": "",
        "status": "unknown",
        "fail_reason": "",
    }


def log_tool(name: str, args: str, result: str,
             ok: bool = True, denied: bool = False) -> None:
    """记录一次工具调用。调用方：_agent_stream（红莉栖走工具循环时）。"""
    global _current
    if _current is None:
        return
    _current["tools"].append({
        "name": name,
        "args": (args or "")[:FIELD_CAP],
        "result": (result or "")[:FIELD_CAP],
        "ok": bool(ok),
        "denied": bool(denied),
    })


def end_round(reply: str, status: str = "success", fail_reason: str = "") -> None:
    """一轮结束，落账。调用方：generate()。

    status 由调用方给（例如流里出了 error 事件判 failed）；
    但工具侧有失败/被拒时这里也会**自动兜底判 failed**，避免漏记。
    """
    global _current
    if _current is None:
        return
    _current["reply"] = (reply or "").strip()
    _current["status"] = status
    _current["fail_reason"] = (fail_reason or "").strip()

    bad = [t for t in _current["tools"] if (not t["ok"] or t["denied"])]
    if bad and _current["status"] == "success":
        _current["status"] = "failed"
        first = bad[0]
        reason = "被拒绝" if first["denied"] else "执行失败"
        if first["result"]:
            reason += f"：{first['result'][:200]}"
        _current["fail_reason"] = f"{first['name']} {reason}"

    _rounds.append(_current)
    _current = None


def recent(n: int = 5) -> list[dict]:
    return list(_rounds)[-max(1, int(n)):]


def render(n: int = 5) -> str:
    """渲染成给真帆读的纯文本。没有记录时返回空串。

    只渲染必要事实，控制长度（真帆的上下文有预算）；文件具体内容
    真帆可以用 read_file 去看实际文件，这里只给路径和关键信息。
    """
    rounds = recent(n)
    if not rounds:
        return ""
    lines = [f"红莉栖最近 {len(rounds)} 轮运行记录：", ""]
    for i, r in enumerate(rounds, 1):
        lines.append(f"【第 {i} 轮】")
        lines.append(f"用户说：{r['user'][:400]}")
        if r["tools"]:
            lines.append("红莉栖的工具调用：")
            for t in r["tools"]:
                mark = "✓" if (t["ok"] and not t["denied"]) else "✗"
                tag = "（被拒绝）" if t["denied"] else ""
                lines.append(f"  {mark} {t['name']}{tag}")
                if t["args"]:
                    lines.append(f"    参数：{t['args'][:1200]}")
                # 结果：失败给长一点（排查用），成功给短摘要——真帆要知道
                # 工具到底返回了什么，而不是只知道「调过」。
                if t["result"]:
                    cap = 400 if (not t["ok"] or t["denied"]) else 200
                    lines.append(f"    结果：{t['result'][:cap]}")
        lines.append(f"红莉栖回复：{r['reply'][:500]}")
        if r["status"] != "success":
            lines.append(f"状态：{r['status']}"
                         + (f"（{r['fail_reason']}）" if r["fail_reason"] else ""))
        lines.append("")
    return "\n".join(lines)
