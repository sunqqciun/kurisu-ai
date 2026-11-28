#!/usr/bin/env python3
"""给对话模型暴露的 sympy 工具（OpenAI function calling 格式）。

设计：模型自己决定什么时候算，但**算的部分一律由 sympy 执行**，
模型只负责把自然语言翻译成参数。这样既不牺牲角色扮演，
又把数值正确性交给可靠的工具。
"""

from __future__ import annotations

import json

from sympy_engine import OPERATIONS, compute

TOOL_NAME = "sympy_compute"

TOOL_SCHEMA = {
    "type": "function",
    "function": {
        "name": TOOL_NAME,
        "description": (
            "用 sympy 做精确数学计算或核验。任何需要算数、解方程、化简、"
            "求导、积分、求极限、验证等式的地方都必须调用它，不要自己心算，"
            "也不要凭记忆给出数值。返回的是精确符号结果（分数不化成小数）。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "operation": {
                    "type": "string",
                    "enum": sorted(OPERATIONS),
                    "description": (
                        "evaluate=求值/化简成最简；simplify=化简；expand=展开；"
                        "factor=因式分解；solve=解方程（需 variable，等式可写 '='）；"
                        "diff=求导（需 variable，可选 order）；"
                        "integrate=积分（需 variable，定积分加 limits=[下,上]）；"
                        "limit=极限（需 variable 和 point，如 point='0' 或 'oo'）；"
                        "series=泰勒展开（需 variable 和 point）；"
                        "verify=验证等式（expr 与 expression2，kind 选 symbolic/numeric/solution）；"
                        "matrix=矩阵（用 Matrix([[1,2],[3,4]])）；truth=判断真假"
                    ),
                },
                "expression": {
                    "type": "string",
                    "description": "要计算的表达式，如 'x^2-5x+6'、'1/3+1/6'、'sin(x)/x'。用 ^ 表示幂。",
                },
                "variable": {
                    "type": "string",
                    "description": "主变量名，如 'x'。solve/diff/integrate/limit/series 必填。",
                },
                "expression2": {
                    "type": "string",
                    "description": "verify 用的等式右边。",
                },
                "limits": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "定积分端点，如 ['0','pi']。",
                },
                "order": {
                    "type": "integer",
                    "description": "求导阶数，默认 1。",
                },
                "point": {
                    "type": "string",
                    "description": "limit/series 的趋近点，如 '0'、'oo'、'pi'。",
                },
                "kind": {
                    "type": "string",
                    "enum": ["symbolic", "numeric", "solution"],
                    "description": "verify 的验证类型：symbolic=符号恒等；numeric=数值相等；solution=代入验证解。",
                },
            },
            "required": ["operation", "expression"],
        },
    },
}


def run_tool_call(arguments: str | dict) -> str:
    """执行模型发来的工具调用，返回给模型看的文本结果。"""
    if isinstance(arguments, str):
        try:
            args = json.loads(arguments or "{}")
        except json.JSONDecodeError as exc:
            return f"[工具调用失败] 参数不是合法 JSON：{exc}"
    else:
        args = dict(arguments or {})

    if not isinstance(args, dict):
        return "[工具调用失败] 参数必须是对象"

    limits = args.get("limits")
    if limits is not None and not isinstance(limits, list):
        limits = [limits]

    try:
        order = int(args.get("order") or 1)
    except (TypeError, ValueError):
        order = 1

    result = compute(
        operation=str(args.get("operation", "")),
        expression=str(args.get("expression", "")),
        variable=args.get("variable"),
        expression2=args.get("expression2"),
        limits=limits,
        order=order,
        point=args.get("point"),
        kind=args.get("kind"),
    )
    return result.render()
