#!/usr/bin/env python3
"""证明引擎。

两条路：
  * draft  —— 交给 deepseek-reasoner 打草稿（非形式化，会保留它的思考过程）
  * lean   —— 交给 Lean 真正形式化验证（本机没装就明确报告不可用）

术语上必须诚实：
  「草稿」不等于「已证明」。reasoner 的输出可能出错，所以对外一律用
  「证明草稿（未形式化验证）」这样的说法，绝不说「已证明」。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from openai import OpenAI

import lean_tool
from config import PROOF_MODEL

PROOF_SYSTEM = """你在为一个数学助手做证明草稿。要求严谨、可核查。

规矩：
1. 先明确写出**要证的命题**（含所有前提和量词）。
2. 给出证明：每一步都要说清依据（用的是哪条定义、定理或推到方式）。
3. 如果命题需要额外前提才成立，必须指出来，并说明反例或边界情况。
4. 如果你不确定某一步，明确标注「此处存疑」，不要含糊带过。
5. 如果命题本身是**错的**，直接说它不成立，并给出反例。这比硬凑一个证明有价值得多。
6. 结尾给出「结论」一行，明确写：成立 / 不成立 / 在补充前提 X 下成立 / 未能确定。

不要为了显得完整而编造步骤。宁可承认卡住。"""


@dataclass
class ProofResult:
    ok: bool
    text: str = ""
    reasoning: str = ""
    error: str = ""
    model: str = ""
    verified_by: str = "none"      # none / lean
    lean_verified: bool = False
    lean_output: str = ""


def _split_reasoning(message) -> tuple[str, str]:
    """取出 (content, reasoning_content)。不同 SDK 版本字段名可能不同。"""
    content = getattr(message, "content", "") or ""
    reasoning = ""
    for attr in ("reasoning_content", "reasoning"):
        value = getattr(message, attr, None)
        if value:
            reasoning = value
            break
    return content, reasoning


def draft_proof(
    client: OpenAI,
    question: str,
    context: str = "",
    model: str | None = None,
) -> ProofResult:
    """让 reasoner 打一份证明草稿。"""
    model = model or PROOF_MODEL
    user = question if not context else f"{context}\n\n要证明或判断的命题：{question}"

    try:
        resp = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": PROOF_SYSTEM},
                {"role": "user", "content": user},
            ],
        )
        message = resp.choices[0].message
        content, reasoning = _split_reasoning(message)
    except Exception as exc:  # noqa: BLE001
        return ProofResult(ok=False, error=str(exc), model=model, verified_by="none")

    return ProofResult(
        ok=True, text=content.strip(), reasoning=reasoning.strip(),
        model=model, verified_by="none",
    )


def draft_to_lean(client: OpenAI, question: str, model: str | None = None) -> ProofResult:
    """先让模型写 Lean 代码，再真正交给 Lean 验证。

    验证不过时会把 Lean 的真实报错回传给模型修一次。
    这里最多重试 2 轮，避免无限烧钱。
    """
    status = lean_tool.check_lean()
    if not status.available:
        return ProofResult(
            ok=False,
            error="Lean 不可用",
            text=lean_tool.INSTALL_HINT,
            model=model or PROOF_MODEL,
            verified_by="none",
        )

    model = model or PROOF_MODEL
    ask = (
        "请把下面这个命题写成 Lean 4 的完整代码，要求能被 `lean` 直接编译通过。\n"
        "要求：\n"
        "- 只用 Mathlib 之外的标准库也能通过；如果必须用 Mathlib，请在开头 import。\n"
        "- **绝对不要使用 sorry**。证不出来时，用注释说明卡在哪里，"
        "并让文件保持可编译（比如把命题写成 example 后给出你确实证出的那部分）。\n"
        "- 只输出 Lean 代码，不要 markdown 代码块，不要额外解释。\n\n"
        f"命题：{question}"
    )

    messages = [
        {"role": "system", "content": "你是 Lean 4 形式化专家。只输出可编译的 Lean 代码。"},
        {"role": "user", "content": ask},
    ]

    last: ProofResult | None = None
    for attempt in range(2):
        try:
            resp = client.chat.completions.create(
                model=model, messages=messages, temperature=0.1,
            )
            code = (resp.choices[0].message.content or "").strip()
        except Exception as exc:  # noqa: BLE001
            return ProofResult(ok=False, error=f"生成 Lean 代码失败：{exc}",
                               model=model, verified_by="none")

        code = _strip_fence(code)
        result = lean_tool.verify(code)
        last = ProofResult(
            ok=result.verified,
            text=code,
            reasoning="",
            model=model,
            verified_by="lean",
            lean_verified=result.verified,
            lean_output=result.render(),
            error="" if result.verified else "Lean 验证未通过",
        )
        if result.verified:
            return last

        # 未通过：把真实报错发回去让它改
        messages.append({"role": "assistant", "content": code})
        messages.append({
            "role": "user",
            "content": (
                "Lean 编译失败了，报错如下：\n"
                f"{result.output[:1500]}\n\n"
                "请修正后重新给出完整的 Lean 代码。不要用 sorry。只输出代码。"
            ),
        })

    assert last is not None
    last.error = f"Lean 验证未通过（已重试 {2} 轮）"
    return last


def _strip_fence(text: str) -> str:
    text = (text or "").strip()
    text = re.sub(r"^```(?:lean)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    return text.strip()


def prove(
    client: OpenAI,
    question: str,
    context: str = "",
    use_lean: bool = False,
    model: str | None = None,
    on_status=None,
) -> ProofResult:
    """统一入口：按需选草稿或 Lean。"""
    if use_lean:
        if on_status:
            on_status("正在生成 Lean 代码并交给 Lean 验证…")
        return draft_to_lean(client, question, model)
    if on_status:
        on_status("正在生成证明草稿…")
    return draft_proof(client, question, context, model)
