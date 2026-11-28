#!/usr/bin/env python3
"""数学导师流程：一次解答 → 短评（形象嘴边） + 完整过程（小黑板）。

和 math_flow.calc_with_tools 的区别：
  那个只产出给用户看的最终文本；
  这个要求模型按 [短评]/[过程] 两段输出，并保证**计算仍由 sympy 执行**。

流程：
  1. 给模型 math_tutor 的系统提示 + sympy / 技能工具
  2. 模型可以调用 sympy 拿精确结果、读技能全文、跑技能脚本（function calling）
  3. 最终输出被解析成 Explainer(aside, detail)
  4. 解析失败也不丢内容：整段当 detail

## 为什么数学流程也要 read_skill / run_program

踩过两次：
  * 只把「可用技能」清单拼进提示、却不给 read_skill —— 模型只能看见
    「integral-skill 存在」，永远读不到里面的纪律和流程，技能等于摆设。
  * 提示里写着「可以直接用 run_program 跑技能脚本」，但工具列表里没有它 ——
    模型照做会失败，然后退回口算。**说得到但做不到，比不说更糟。**

所以这里把三个工具一起给它：sympy_compute（快速计算）、read_skill（读技能）、
run_program（跑技能脚本）。审批仍走 permissions 闸门，模型无法绕过。

read_skill 的结果**不进 tool_trace**：它是「查资料」，不是「做了计算」。
评测里的证据合规看的是有没有真的计算/复核，不能靠读文档刷过去。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from openai import OpenAI

import agent_tools
import math_tutor
from math_tool import TOOL_SCHEMA, run_tool_call

MAX_TOOL_ROUNDS = 5

# 数学流程可用的工具。
#
# 数学题有 5 种输入形式：打字 / 图片 / PDF / Word / PPT。
# 所以除了算（sympy_compute）和跑技能（read_skill / run_program），
# 还要能**读文件**——否则「读 PDF/Word/PPT 里的题」就落空。
#
# 注意：run_program 不在白名单里的程序（包括 python）一律要用户批准；
# 这里只负责把工具递给模型，是否放行由 permissions 闸门决定。
TOOLS = [
    TOOL_SCHEMA,                      # sympy_compute 符号计算
    agent_tools.READ_SKILL_TOOL,      # read_skill 读技能说明
    agent_tools.EXEC_TOOL,            # run_program 执行白名单程序
    agent_tools.LIST_DIR_TOOL,        # list_dir 列目录（先找到文件）
    agent_tools.SEARCH_FILES_TOOL,    # search_files 按名字搜文件
    agent_tools.READ_FILE_TOOL,       # read_file 纯文本（.txt/.md 题目）
    agent_tools.READ_PDF_TOOL,        # read_pdf 文字型 PDF 题目
    agent_tools.READ_PDF_PAGES_TOOL,  # read_pdf_pages 扫描版 PDF 题目
    agent_tools.READ_DOCUMENT_TOOL,   # read_document Word/PPT 题目
]

# ---------------------------------------------------------------- harness 可改写面
#
# 这段纪律提示**单独放在一个文件里**，不是写死在代码里。
# 原因：它是 L3 外层回路的「可改写面」——外层可以改这段文本，再用 bench
# 的 holdout 判定改完是变好还是变坏。写死在 .py 里就只能改代码，风险大得多。
HARNESS_POLICY_PATH = Path(__file__).resolve().parent / "prompts" / "math_policy.md"

_DEFAULT_POLICY = (
    "你可以用 `read_skill` 读技能全文，也可以用 `run_program` 跑技能自带的脚本"
    "（解释器路径见上面的技能清单）。\n"
    "任务落在某个技能范围内时，**先 read_skill 读它的纪律和流程，再照做**；"
    "技能要求跑脚本就拿结果，确实跑不了才退到 sympy_compute 核验。\n"
    "能用工具就别口算 —— 哪怕你觉得一眼就能看出来。"
)


def load_math_policy() -> str:
    """每次讲题都重新读 —— 外层回路换掉文件后，下一题就生效，不用重启。"""
    try:
        text = HARNESS_POLICY_PATH.read_text(encoding="utf-8").strip()
    except OSError:
        return _DEFAULT_POLICY
    return text or _DEFAULT_POLICY


def _brief_args(name: str, arguments: str) -> str:
    """给界面看的参数摘要（不重放完整参数，避免把长路径/文件内容贴出来）。"""
    try:
        args = json.loads(arguments or "{}")
    except (json.JSONDecodeError, TypeError):
        return ""
    if not isinstance(args, dict):
        return ""
    if name == "read_skill":
        return str(args.get("name", "") or "")
    if name == "sympy_compute":
        return str(args.get("operation", "") or "")
    if name == "run_program":
        program = Path(str(args.get("program", "") or "")).name
        script = ""
        for item in args.get("args") or []:
            if str(item).endswith((".py", ".sh", ".js")):
                script = Path(str(item)).name
                break
        return " ".join(x for x in (program, script) if x)
    return ""

# 输出 token 预算，逐级递增。
#
# 为什么需要递增：deepseek-flash 默认走思考模式，**思维链算在输出 token 里**。
# 实测一道 Banach 压缩映射的证明题，max_tokens=3200 时思维链就烧掉了全部预算，
# 结果是 finish_reason=length 且**正文为空**——用户看到「模型没有返回内容」。
# 纯逻辑证明的思维链特别长，所以这里做两档重试，而不是简单调大一个固定值。
TOKEN_STEPS = (3200, 8000, 16000)

# 估算思维链大致需要多少 token 时，中文字符数与 token 的经验比
CHARS_PER_TOKEN = 1.5


@dataclass
class TutorTurn:
    aside: str = ""
    detail: str = ""
    tool_trace: list[str] = field(default_factory=list)
    # 读过的技能（read_skill 的结果不混进 tool_trace —— 查资料 ≠ 做了计算）
    skill_reads: list[str] = field(default_factory=list)
    # 本轮工具轨迹（给界面展示用）：name / detail / ok / denied。
    # 和 tool_trace 分开：tool_trace 是证据（评测用），tool_events 是可见性。
    tool_events: list[dict] = field(default_factory=list)
    parse_ok: bool = True
    error: str = ""
    rounds: int = 0
    had_image: bool = False
    image_note: str = ""
    token_step: int = 0        # 用到了第几档预算（0=3200, 1=8000, 2=16000）
    budget_note: str = ""      # 预算不够时给用户的说明
    truncated: bool = False    # 最终是否仍被截断（正文可能为空）


def _create_with_budget(client: OpenAI, model: str, has_image: bool,
                        messages: list[dict], tools: list[dict] | None,
                        start_step: int = 0):
    """带预算递增的调用。

    返回 (response, step_index, note)。note 在发生重试时说明原因。

    为什么需要这个：思考模式下思维链计入 completion token，
    长证明题会把预算烧光导致正文为空（finish_reason='length'）。
    所以先小预算试，发现被截断就自动加大重试——既不为普通问题多花钱，
    又不会在长推导上失败。
    """
    note = ""
    last = None
    for step in range(start_step, len(TOKEN_STEPS)):
        budget = TOKEN_STEPS[step]
        kwargs: dict = {
            "model": model,
            "messages": messages,
            "max_tokens": budget,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        # 有图时不传 temperature（与思考模式冲突，可能静默返回空正文）
        if not has_image:
            kwargs["temperature"] = 0.3

        response = client.chat.completions.create(**kwargs)
        last = response
        choice = response.choices[0]
        content = (choice.message.content or "").strip()
        finish = choice.finish_reason

        # 正文非空，或者不是被长度截断 -> 就用这个结果
        if content or finish != "length":
            return response, step, note

        # 被截断且正文为空：加大预算重试
        if step + 1 < len(TOKEN_STEPS):
            note = (f"输出被 token 上限截断（思维链吃光了 {budget} tokens），"
                    f"已自动提高到 {TOKEN_STEPS[step + 1]} 重试")
            continue
        note = (f"即使把预算提到 {budget} tokens 仍被截断。"
                "这道题的思维链太长——可以拆成几小问依次问，"
                "或者把证明的关键步骤单独发给我。")
        break
    return last, len(TOKEN_STEPS) - 1, note


def teach(
    client: OpenAI,
    model: str,
    question: str,
    history: list[dict] | None = None,
    max_rounds: int = MAX_TOOL_ROUNDS,
    images: list[str] | None = None,
    context_hint: str = "",
) -> TutorTurn:
    """解答一道数学题，产出短评 + 完整过程。

    images 是 data URL 列表（已经过 image_util 压缩转码）。
    有图时走多模态输入，但不传 temperature——实测它与思考模式冲突，
    可能让请求静默返回空正文。
    """
    turn = TutorTurn()
    has_image = bool([u for u in (images or []) if str(u).startswith("data:image/")])
    turn.had_image = has_image
    if has_image:
        turn.image_note = f"已附图 {len([u for u in images if str(u).startswith('data:image/')])} 张"

    # 数学教学流程也要知道有哪些技能。
    #
    # 为什么：走 calc 路由时不经过 agent 循环，模型手里**没有** read_skill
    # 工具，于是技能对它等于不存在。实测踩到：「帮我核验 172x+20y=1001 有解吗」
    # 走 calc，它凭 gcd 判据口算给结论 —— 明明有现成的技能能跑脚本核验。
    #
    # 这里把清单塞进系统提示，并授权它**直接调技能脚本**（用 run_program），
    # 这样即使没有 read_skill 也能用上技能。
    try:
        import skills as _skills

        _manifest = _skills.manifest_block()
    except Exception:  # noqa: BLE001
        _manifest = ""

    _system = math_tutor.MATH_SYSTEM
    # 这台机器的真实路径（桌面重定向到 D 盘，不是惯例的 C 盘）。
    # 数学流现在有读文件工具，必须知道真实路径，否则按惯例猜 C 盘会扑空。
    try:
        import tool_flow  # noqa: PLC0415
        _system += "\n\n" + tool_flow.KNOWN_DIRS_HINT
    except Exception:  # noqa: BLE001
        pass
    if _manifest:
        # 纪律段来自 prompts/math_policy.md（harness 可改写面），不是写死的字符串。
        _system += _manifest + "\n\n" + load_math_policy()
    if context_hint:
        _system += "\n\n" + context_hint

    convo: list[dict] = [{"role": "system", "content": _system}]
    if history:
        # 只带少量最近历史，避免把上下文撑大
        convo.extend(history[-6:])
    convo.append({"role": "user",
                  "content": math_tutor.build_user_content(question, images)})

    for index in range(max_rounds):
        turn.rounds = index + 1
        try:
            response, step, note = _create_with_budget(
                client, model, has_image, convo, TOOLS,
                start_step=turn.token_step,
            )
            turn.token_step = step
            if note:
                turn.budget_note = note
                turn.tool_trace.append("（" + note + "）")
        except Exception as exc:  # noqa: BLE001
            turn.error = f"{type(exc).__name__}: {exc}"
            return turn

        message = response.choices[0].message
        calls = getattr(message, "tool_calls", None) or []

        if not calls:
            explainer = math_tutor.parse_explanation(message.content or "")
            turn.aside = explainer.aside
            turn.detail = explainer.detail
            turn.parse_ok = explainer.parse_ok
            # 兜底：模型有时忘记 [短评] 段（尤其在调用工具之后）。
            # 短评要显示在角色嘴边，不能是空的——从过程里取第一句顶上。
            if not turn.aside and turn.detail:
                turn.aside = math_tutor.first_line_summary(turn.detail)

            # 正文为空且是被长度截断的 -> 明确告知原因，别只说「没有返回内容」
            if not turn.detail and not turn.aside:
                finish = response.choices[0].finish_reason
                if finish == "length":
                    turn.truncated = True
                    if not turn.budget_note:
                        turn.budget_note = (
                            "思维链把输出预算用完了，没能生成正文。"
                            "把题目拆小一点再问，或者只发关键步骤。"
                        )
                    if not turn.error:
                        turn.error = turn.budget_note
                else:
                    turn.error = f"模型返回了空正文（finish_reason={finish}）"
            return turn

        # 执行工具调用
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
            brief = _brief_args(name, call.function.arguments)
            if name == "sympy_compute":
                result = run_tool_call(call.function.arguments)
                turn.tool_trace.append(result)
                turn.tool_events.append(
                    {"name": name, "detail": brief, "ok": True, "denied": False})
            elif name in ("read_skill", "list_skills"):
                # 查技能文档：结果给模型看，但**不进 tool_trace**。
                # 否则「证据合规」会被读文档刷过去，评测就失去意义。
                outcome = agent_tools.execute(name, call.function.arguments)
                result = outcome.text
                turn.skill_reads.append(f"{name}: {outcome.text[:200]}")
                turn.tool_events.append(
                    {"name": name, "detail": brief, "ok": outcome.ok,
                     "denied": bool(outcome.denied)})
            elif name == "run_program":
                # 跑技能脚本：这是真实计算/复核，算证据。
                outcome = agent_tools.execute(name, call.function.arguments)
                result = outcome.text
                turn.tool_trace.append(result)
                turn.tool_events.append(
                    {"name": name, "detail": brief, "ok": outcome.ok,
                     "denied": bool(outcome.denied)})
            else:
                # 文件读取 / 列目录 / 搜索 / 文档解析等工具：统一走
                # agent_tools.execute，结果算证据。这样以后新增读文件工具
                # 也不用改这里。真正未知的工具 execute 会返回「未知工具」。
                outcome = agent_tools.execute(name, call.function.arguments)
                result = outcome.text
                turn.tool_trace.append(result)
                turn.tool_events.append(
                    {"name": name, "detail": brief, "ok": outcome.ok,
                     "denied": bool(outcome.denied)})
            convo.append({
                "role": "tool",
                "tool_call_id": call.id,
                # 带上格式提醒：实测模型在调用工具后容易忘记 [短评]/[过程] 结构，
                # 结果是短评为空——而短评是显示在角色嘴边的那句话，不能丢。
                "content": (
                    f"{result}\n\n"
                    "（以上是工具返回。请继续按 [短评]/[过程] 两段格式给出最终答案，"
                    "短评控制在 25 字以内。）"
                ),
            })

    # 轮数用尽：不给工具，强制收尾
    convo.append({
        "role": "user",
        "content": "（工具调用次数已达上限）请立刻按 [短评]/[过程] 格式给出最终答案。",
    })
    try:
        response, step, note = _create_with_budget(
            client, model, has_image, convo, None, start_step=turn.token_step,
        )
        turn.token_step = step
        if note:
            turn.budget_note = note
        explainer = math_tutor.parse_explanation(response.choices[0].message.content or "")
        turn.aside = explainer.aside
        turn.detail = explainer.detail
        turn.parse_ok = explainer.parse_ok
        if not turn.aside and turn.detail:
            turn.aside = math_tutor.first_line_summary(turn.detail)
    except Exception as exc:  # noqa: BLE001
        turn.error = f"{type(exc).__name__}: {exc}"
    return turn
