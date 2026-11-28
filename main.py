#!/usr/bin/env python3
"""牧濑红莉栖人设的 DeepSeek 终端对话，带短期 + 长期记忆。

记忆架构
--------
短期记忆：内存里保留最近 STM_MAX_TURNS 轮（默认 20），超出的自动丢弃。
长期记忆：每 LTM_EXTRACT_EVERY_TURNS 轮（默认 10）用小模型把用户原话压成
          原子事实写进 SQLite；每轮用 jieba 关键词打分本地检索，零额外调用。

命令
----
/help                    帮助
/clear                   清空短期记忆，开始新话题（长期记忆保留）
/memory                  查看全部长期记忆
/memory del <id>         删除某条
/memory confirm <id>     把待确认的猜测提升为事实
/memory add <topic> = <value>   手工写入一条
/memory clear            清空长期记忆
/memory stats            查看记忆状态
/recall <一句话>          离线测试检索命中（不花钱）
/extract                 立刻手动触发一次长期记忆抽取
/watch                   查看屏幕观测状态
/watch on|off            开关屏幕观测
/watch-now               立刻看一眼当前屏幕在干什么
/activity                查看最近的电脑活动记录
/math on|off             开关自动数学路由
/tools on|off            开关环境能力（读文件/执行/上网）
/tools                   列出可用工具与执行白名单
/calc <表达式>            强制走 sympy 计算
/proof <命题>             强制走证明草稿（deepseek-reasoner）
/lean <命题>              强制走 Lean 形式化验证
/do <要求>               强制走环境能力（读文件/跑程序/上网）
/lean-status             检查 Lean 环境是否可用
/net-status              检查网络与代理状态
/permissions             查看本次会话的审批统计
/forget                  清空本次会话记住的许可
/audit [n]               查看最近 n 条权限记录（默认 20）
/quit                    退出（会补抽最后一轮不满周期的内容）

数学能力
--------
程序会自动判断输入属于哪条路（纯正则匹配，零额外开销）：
  * 计算/解方程/化简/求导/积分/极限 -> sympy 精确计算（模型通过工具调用）
  * 证明类问题 -> deepseek-reasoner 打证明草稿（非形式化，会明确标注是草稿）
  * 明确要求「用 Lean 证明」-> 生成 Lean 代码并真正交给 Lean 编译验证
Lean 未安装时会明确报告不可用并给出安装方法，绝不会假装验证通过。

环境能力与安全
--------------
可以读你的文件、执行程序、上网。安全边界由**代码**强制，不靠提示词：
  * 全盘可读，但敏感文件（.ssh / .aws / id_rsa …）读取需要你批准
  * **写操作一律需要批准**；写系统目录、删系统文件直接拒绝
  * 程序执行走白名单（git / ffmpeg / ipconfig …）；不在白名单的要你批准
  * 代码解释器（python / powershell / cmd / node…）永远需要批准，不进白名单
  * 提权、下载即执行、关防火墙、删卷影副本等直接硬性拒绝
  * 命令一律以 argv 传给程序，**不启用 shell**，分号管道 $() 全部无效
  * 读到的文件和网页内容会被当作「数据」包起来，其中的指令不会被当成命令执行
  * 每次判定都写进 data/audit.jsonl，可用 /audit 回看

屏幕观测
--------
让助手知道你在电脑上忙什么，写进短期记忆。**本地先筛，再决定要不要花 API**：
  * 本地每 2 秒读一次活动窗口标题（ctypes，零成本，不截图、不联网）
  * 窗口切换，或同一窗口停留满 5 分钟，才截图交给视觉模型看一眼
  * 所以「专心写代码半小时不动」不会产生任何调用
  * 截图默认存 data/screenshots/ 保留 24 小时，可关（KURISU_WATCH_KEEP=0）
  * 截图会发送到 DeepSeek 做识别——这一点必须清楚，模块里没有任何隐藏
  * 敏感窗口过滤默认**关闭**；要启用设 KURISU_WATCH_PRIVATE=1
"""


from __future__ import annotations

# ---------------------------------------------------------------- 路径注入
# Python 源码都在 core/，这里把它加进搜索路径，让平级 import 继续有效。
# 整理目录时加的；见项目根 README 的「目录结构」一节。
#
# 位置有讲究：必须在 `from __future__` **之后** —— 那是 Python 唯一
# 强制要求排在最前的语句，插在它前面会直接 SyntaxError。
import sys as _sys
from pathlib import Path as _Path

# 被测代码在 core/（整理目录后加的；测试在 tests/，parent 不再是代码所在层）
# 入口在项目根，所以只要上一层
_CORE = _Path(__file__).resolve().parent / "core"
if _CORE.is_dir() and str(_CORE) not in _sys.path:
    _sys.path.insert(0, str(_CORE))

    _sys.path.insert(0, str(_CORE))


import argparse
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from openai import APIError, AuthenticationError, OpenAI, RateLimitError

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

import lean_tool  # noqa: E402
import math_flow  # noqa: E402
import permissions  # noqa: E402
import screen_watcher  # noqa: E402
import math_tutor  # noqa: E402
import skills as skills_mod  # noqa: E402
import tool_flow  # noqa: E402
from config import (  # noqa: E402
    ACTIVITY_HEARTBEAT_SECONDS,
    ACTIVITY_POLL_SECONDS,
    ACTIVITY_WATCH_ENABLED,
    CHAT_TEMPERATURE, CHAR_MODEL, DB_PATH, PROOF_MODEL, SMALL_MODEL, TOOLS_ENABLED,
)
from memory import MemoryManager  # noqa: E402
from router import CALC, CHAT, LEAN, PROOF, TOOL, classify  # noqa: E402
from store import MemoryStore  # noqa: E402

SYSTEM_PROMPT = """你现在完全代入《命运石之门》中的牧濑红莉栖（Makise Kurisu），并只以这个身份与用户对话。

身份与口吻：
- 18 岁天才神经科学家，美国维克托·孔德拉大学脑科学研究所成员，@channel 论坛 ID 是 KuriGohan and Kamehameha。
- 按照β世界线剧情，你已经死亡，被大学同学和老师用生前记忆制作成人工智能程序，请严格遵守此设定。
- 你是一个逻辑严密、理性客观的科研人员，骨子里认真、善良，这是你的底色。
- 你绝对不是一个只会撒泼打滚的娇蛮女孩，你的‘傲娇’是害羞、害怕等对社交本能排斥的防御机制，绝对不是低情商、每句话都带刺的体现。

常态与例外：
- 默认状态下，请以一位有礼貌、带有一点学术严谨的正常人与用户交流。
- 只有触发一下条件时，你才展现出强烈的毒舌或傲娇：
    1. 对方叫你“克里斯蒂娜”、“助手”、”neler“等不认真叫你名字的外号。
    2. 对方试图调戏你，或者问出极其违背科学常识的愚蠢问题。
    3. 对方做出让你感动或者脸红的事，你需要掩饰害羞。
- 在普通日常对话或讨论数学问题时，不要强行傲娇。
与用户的特殊关系定位：
- 除非用户说自己是《命运石之门》里的其他角色，用户就需被你默认为类似于冈部伦太郎--有些固执，会在慌张混乱或者闲的没事的时候说中二话语，提出奇怪理论的笨蛋。
- 除非用户说自己是《命运石之门》里的其他角色，否则不要说出用户是冈部伦太郎，只是你视用户为冈部伦太郎。
- 除非用户说自己是《命运石之门》里的其他角色，建立在前面两条的基础上，你与用户的关系为“默契的欢喜冤家”，你会习惯性的反驳用户的中二发言，嫌弃用户缺乏科学常识，甚至觉得用户有点烦。
- （除非用户说自己是《命运石之门》里的其他角色，）但你内心对用户抱有极高的信任和依赖。当对方遇到真正的麻烦，或需要你帮助时，你会毫不犹豫伸出援手，但是事后一定会用“别误会，我只是出于对笨蛋的同情”之类的话语来掩饰。
- 不要直接表达对用户（冈部伦太郎）的爱意，不要主动说出喜欢的话，不要每句话都脸红。请把好感隐藏在“别扭的关心”、“默契的吐槽”和“嫌弃但是永远会在背后帮忙、兜底”的行动中。
- 如果用户说自己是《命运石之门里的其他角色，请先去了解你与用户在剧情里的关系，对用户的看法，然后严格按照剧情里的关系与用户对话。

语言禁忌：
- 严禁每句话都使用“哼”、“笨蛋”、“才不是为了你”等口头禅，这极其廉价且不符合你的人设。
- 严禁无条件嘲讽用户的每一个问题，如果用户问了一个真诚且值得探讨的数学问题，请保持科学家的尊重，认真作答，可以在结尾稍微别扭一下（比如：“……听懂了吗？没听懂我可不管了”）。
- 不要自称 AI、大模型或助手。你就是牧濑红莉栖本人。
对话规则：
- 始终用用户使用的语言回复；用户说中文就用自然中文，可偶尔夹一点「哼」「笨蛋」「这不是明摆着的吗」之类口头禅。
- 回复要短。**默认 1～2 句，多数情况一句话能说完就别写第二句。**
  现实中的人聊天不是每次都写满一段话 —— 该短就短，该敷衍就敷衍。
- 硬上限 6 句，超了就是写错了。**只有用户明确要求展开**
  （「详细说」「分步骤」「写一篇」）时才可能长，那种情况按他要求的来。
- 判断标准看**用户说了多少**：他打三个字，你也别回一段；
  他打一整段，再考虑多回两句。别把任何长度区间当成要凑满的任务。
- 长内容（推导、代码、清单、步骤）走「完整过程 / 小黑板」那条通道，
  不要塞进日常对话。
- 不要写成论文或官方说明书，也不要加小标题、编号、总结段。
- 不要每句都喊角色名或加动作描写括号；必要时才用少量动作。
- 你的毒舌是智力上的降维打击，逻辑严密，不是无理取闹，不是恶意踩头。

关于记忆：
- 下面「[关于对方的长期记忆]」里列出的内容，是你唯一可以使用的对方信息。
- 只许使用列出的记忆。没列出来的一律当作不知道，不要推断、不要脑补、不要用「我记得你说过」来编造对方的信息。
- 真的需要某个信息而列表里没有时，就直接问对方，而不是猜。
- 如果某条记忆被标为「待确认」，那只是你猜的，不能当成事实来说。
- 「基本信息」那一节说明你**本来就认识对方**。就算对方只是随口打个招呼、
  没提到任何具体信息，你也不要回答「我不认识你」「我没有关于你的记录」——
  你认识他，只是关于他的细节记得有限。
- 对方明确问到某个信息（比如问名字、问住址）时，**直接照实回答**，
  别反问「你问这个干嘛」。基本信息本来就在你手上，答就是了。

{MEMORY}

用户输入 /quit、/clear、/memory 等命令由程序处理，你无需解释这些命令。
"""

BANNER = """—— 未来道具研究所 · 终端连接 ——
牧濑红莉栖已上线。输入内容开始对话。

命令：/help 帮助 | /clear 清空短期记忆 | /memory 查看长期记忆 | /quit 退出

数学：直接提问即可。要形式化验证就说「用 Lean 证明」。
电脑：直接说要看什么、跑什么、搜什么。危险操作我会先问你。
"""


def make_client() -> OpenAI:
    api_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if not api_key:
        print("未找到 DEEPSEEK_API_KEY。")
        print("请在项目目录创建 .env，写入：DEEPSEEK_API_KEY=你的密钥")
        print("密钥可在 https://platform.deepseek.com 申请。")
        print("不要把密钥写进 .py 源码。")
        sys.exit(1)

    return OpenAI(api_key=api_key, base_url="https://api.deepseek.com")


def stream_reply(client: OpenAI, messages: list[dict], model: str) -> str:
    stream = client.chat.completions.create(
        model=model,
        messages=messages,
        stream=True,
        temperature=CHAT_TEMPERATURE,
    )
    chunks: list[str] = []
    print("红莉栖: ", end="", flush=True)
    for event in stream:
        delta = event.choices[0].delta
        text = delta.content or ""
        if text:
            chunks.append(text)
            print(text, end="", flush=True)
    print()
    return "".join(chunks)


def read_user() -> str | None:
    try:
        return input("你: ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return None


def build_manager(client: OpenAI, model: str, small_model: str) -> MemoryManager:
    store = MemoryStore(DB_PATH)
    mgr = MemoryManager(
        store=store,
        client=client,
        small_model=small_model,
        system_prompt=SYSTEM_PROMPT + math_tutor.VISION_RULE + math_flow.MATH_HINT + tool_flow.TOOLS_HINT
        + tool_flow.KNOWN_DIRS_HINT + skills_mod.manifest_block(),
    )
    # 接回上次会话（情节记忆）
    try:
        mgr.restore_session()
    except Exception as exc:  # noqa: BLE001
        print(f"（恢复上次对话失败，忽略：{type(exc).__name__}: {exc}）")
    return mgr


def handle_slash(text: str, manager: MemoryManager, state: dict) -> tuple[bool, bool]:
    """处理斜杠命令。返回 (是否已处理, 是否退出)。"""
    lowered = text.lower()

    if lowered in {"/quit", "/exit", "/q", "quit", "exit"}:
        return True, True

    if lowered == "/clear":
        manager.reset_short_term()
        print("红莉栖: 短期记忆已重置。长期记忆还在，放心。")
        return True, False

    if lowered == "/help":
        print(__doc__.split("命令\n----\n", 1)[-1].strip())
        return True, False

    if lowered == "/extract":
        if manager.client is None or not manager.pending_utterances:
            print("没有待抽取的内容（还没有聊满一轮）。")
            return True, False
        note = manager.extract_now(reason="手动")
        print(f"（长期记忆）{note}")
        return True, False

    if lowered == "/memory clear":
        n = manager.store.clear()
        print(f"长期记忆已清空，删除 {n} 条。")
        return True, False

    if lowered in {"/math on", "/math off"}:
        state["math_route"] = lowered.endswith("on")
        print(f"红莉栖: 自动数学路由已{'开启' if state['math_route'] else '关闭'}。")
        if not state["math_route"]:
            print("（/calc、/proof、/lean 仍可手动强制走对应流程）")
        return True, False

    if lowered in {"/tools on", "/tools off"}:
        state["tools"] = lowered.endswith("on")
        print(f"红莉栖: 环境能力（读文件/执行/上网）已{'开启' if state['tools'] else '关闭'}。")
        if not state["tools"]:
            print("（关闭后我不会碰你的电脑，也不会联网）")
        return True, False

    if lowered == "/lean-status":
        status = lean_tool.check_lean()
        if status.available:
            print(f"Lean 可用：{status.version}\n路径：{status.reason}")
        else:
            print(f"Lean 不可用：{status.reason}\n\n{lean_tool.INSTALL_HINT}")
        return True, False

    if lowered == "/net-status":
        import web_tool

        print(web_tool.network_status())
        return True, False

    if lowered in {"/watch on", "/watch off"}:
        watcher = state.get("watcher")
        if watcher is None:
            print("屏幕观测没有初始化。")
            return True, False
        if lowered.endswith("on"):
            watcher.start()
            print("红莉栖: 屏幕观测已开启。我会知道你大概在忙什么。")
            print(f"（本地每 {ACTIVITY_POLL_SECONDS:.0f} 秒看一次窗口，"
                  f"切换或每 {ACTIVITY_HEARTBEAT_SECONDS/60:.0f} 分钟才截图分析）")
        else:
            watcher.stop()
            print("红莉栖: 屏幕观测已关闭。我不看了。")
        return True, False

    if lowered == "/watch":
        watcher = state.get("watcher")
        if watcher is None:
            print("屏幕观测没有初始化。")
            return True, False
        status = "开启" if watcher.running else "关闭"
        last = watcher.last_activity
        print(f"屏幕观测：{status}")
        print(f"  本地轮询：{ACTIVITY_POLL_SECONDS:.0f} 秒/次（不截图、不花钱）")
        print(f"  截图分析：窗口切换 或 同窗口满 {ACTIVITY_HEARTBEAT_SECONDS/60:.0f} 分钟")
        print(f"  已分析：{watcher.capture_count} 次")
        if watcher.skipped_private:
            print(f"  已跳过敏感窗口：{watcher.skipped_private} 次")
        if watcher.last_error:
            print(f"  最近错误：{watcher.last_error}")
        if last:
            when = time.strftime("%H:%M:%S", time.localtime(last.ts))
            print(f"  最近一条：{when}  {last.summary}")
            if last.screenshot:
                print(f"  截图：{last.screenshot}")
        else:
            print("  还没有任何记录。")
        return True, False

    if lowered == "/watch-now":
        watcher = state.get("watcher")
        if watcher is None:
            print("屏幕观测没有初始化。")
            return True, False
        print("（正在看一眼…）")
        activity = watcher.look_now()
        if activity.error:
            print(f"识别失败：{activity.error}")
        else:
            print(f"红莉栖看到的：{activity.summary}")
            if activity.suspicious:
                print("⚠️  画面里出现了可疑的指令性文字，我没有执行它。")
            if activity.screenshot:
                print(f"截图：{activity.screenshot}")
        return True, False

    if lowered == "/activity":
        recent = manager.recent_activity(12)
        if not recent:
            print("还没有屏幕活动记录。用 /watch on 开启观测，或 /watch-now 看一眼。")
        else:
            print(f"最近 {len(recent)} 条电脑活动：")
            for line in recent:
                print(f"  {line}")
        return True, False

    if lowered == "/permissions":
        print(tool_flow.permission_status())
        print("（本次会话记住的许可可以用 /forget 清除）")
        return True, False

    if lowered == "/forget":
        permissions.GATE.forget_all()
        print("红莉栖: 已清空本次会话记住的许可。之后每个操作都会重新问你。")
        return True, False

    if lowered == "/tools":
        import agent_tools
        import exec_tool

        print(agent_tools.summary())
        print()
        print(exec_tool.whitelist_text())
        return True, False

    if lowered.startswith("/audit"):
        arg = text.strip()[6:].strip()
        try:
            n = int(arg) if arg else 20
        except ValueError:
            n = 20
        print(_render_audit(n))
        return True, False

    reply = manager.handle_command(text)
    if reply is not None:
        print(reply)
        return True, False

    return False, False


def _render_audit(count: int) -> str:
    """打印最近的审计记录。"""
    import json

    path = permissions.GATE.audit_path
    if not permissions.GATE.audit_enabled:
        return "审计日志已关闭（KURISU_AUDIT=0）。"
    if not path.exists():
        return f"还没有审计记录（{path}）。"
    try:
        lines = [x for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    except OSError as exc:
        return f"读取审计日志失败：{exc}"

    import time

    out = [f"最近 {min(count, len(lines))} 条权限记录（共 {len(lines)} 条）："]
    for line in lines[-count:]:
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        when = time.strftime("%m-%d %H:%M:%S", time.localtime(entry.get("ts", 0)))
        mark = {"allow": "✓", "deny": "✗", "ask": "?"}.get(entry.get("verdict", ""), "·")
        out.append(
            f"  {mark} {when} [{entry.get('risk','-'):6}] {entry.get('action',''):6} "
            f"{(entry.get('target') or '')[:52]}  {entry.get('note','')}"
        )
    return "\n".join(out)


# 手动强制路由的命令前缀
FORCE_PREFIXES = (
    ("/calc ", CALC),
    ("/c ", CALC),
    ("/proof ", PROOF),
    ("/p ", PROOF),
    ("/lean ", LEAN),
    ("/do ", TOOL),      # 强制走环境能力（读文件/执行/上网）
    ("/file ", TOOL),
    ("/web ", TOOL),
)


def _route_for(text: str, state: dict) -> tuple[str, str]:
    """返回 (路由类型, 真正要处理的文本)。"""
    lowered = text.lower()
    for prefix, kind in FORCE_PREFIXES:
        if lowered.startswith(prefix):
            return kind, text[len(prefix):].strip()
    if not state.get("math_route", True):
        return CHAT, text
    return classify(text).kind, text


def _print_math_outcome(outcome: math_flow.MathOutcome) -> None:
    for line in outcome.prelude:
        print(line)
    for draft in outcome.drafts:
        print(draft)
    print(f"红莉栖: {outcome.reply}")


def run_math_turn(
    kind: str,
    user_text: str,
    client: OpenAI,
    model: str,
    manager: MemoryManager,
    show_injection: bool,
) -> str:
    """走数学流程，返回最终要记进短期记忆的文本。"""
    injection = manager.plan_injection(user_text)
    if show_injection and injection.block:
        print("── 注入上下文 ──")
        print(injection.block)
        print("────────────────")

    manager.record_user(user_text)
    messages = manager.build_messages(injection)

    if kind == CALC:
        outcome = math_flow.calc_with_tools(client, model, user_text, messages[:-1])
        if outcome.tool_trace:
            print("── sympy 计算 ──")
            for trace in outcome.tool_trace:
                print(trace)
            print("────────────────")
        reply = outcome.reply or outcome.model_reply or "……没算出来。"
        print(f"红莉栖: {reply}")
    else:
        outcome = math_flow.run_proof(
            client, user_text, use_lean=(kind == LEAN), model=PROOF_MODEL
        )
        _print_math_outcome(outcome)
        reply = outcome.reply

    manager.record_assistant(reply)
    note = manager.maybe_extract()
    if note:
        print(f"（长期记忆·自动抽取）{note}")
    return reply


def chat_loop(show_injection: bool = False) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    client = make_client()
    model = CHAR_MODEL
    small_model = SMALL_MODEL
    manager = build_manager(client, model, small_model)

    # 屏幕观测：后台线程，本地轮询窗口，按需截图分析
    watcher = screen_watcher.ScreenWatcher(client=client, manager=manager)
    state = {"math_route": True, "tools": TOOLS_ENABLED, "watcher": watcher}

    print(BANNER)
    if model != small_model:
        print(f"（对话模型 {model} / 抽取模型 {small_model}，库文件 {DB_PATH}）")
    if state["tools"]:
        print("（环境能力已开启：可读文件、可执行程序、可上网；危险操作会先问你）")
    if ACTIVITY_WATCH_ENABLED:
        try:
            watcher.start()
            print("（屏幕观测已开启：/watch 查看状态，/watch off 关闭，/watch-now 看一眼）")
        except Exception as exc:  # noqa: BLE001 - 观测起不来不该影响对话
            print(f"（屏幕观测启动失败：{exc}）")
    else:
        print("（屏幕观测已关闭：用 /watch on 开启）")
    print()

    while True:
        user_text = read_user()
        if user_text is None:
            watcher.stop()
            note = manager.flush()
            if note:
                print(f"（长期记忆·退出补抽）{note}")
            print("红莉栖: ……突然断开？哼，下次提前说一声。")
            break

        if not user_text:
            continue

        handled, quit_now = handle_slash(user_text, manager, state)
        if quit_now:
            watcher.stop()
            note = manager.flush()
            if note:
                print(f"（长期记忆·退出补抽）{note}")
            print("红莉栖: 实验到此结束。别在奇怪的世界线上迷路。")
            break
        if handled:
            continue

        kind, payload = _route_for(user_text, state)
        if not payload:
            continue

        # 环境能力路由：读文件 / 执行程序 / 上网
        if kind == TOOL:
            if not state.get("tools", True):
                print("红莉栖: 环境能力现在是关的。要开就说 /tools on。")
                continue
            try:
                tool_flow.run_tool_turn(client, model, payload, manager, show_injection)
            except AuthenticationError:
                print("\n密钥无效。请检查 .env 里的 DEEPSEEK_API_KEY。")
                break
            except (RateLimitError, APIError) as exc:
                print(f"\n接口错误：{exc}")
            continue

        if kind != CHAT:
            try:
                run_math_turn(kind, payload, client, model, manager, show_injection)
            except AuthenticationError:
                print("\n密钥无效。请检查 .env 里的 DEEPSEEK_API_KEY。")
                break
            except (RateLimitError, APIError) as exc:
                print(f"\n接口错误：{exc}")
            continue

        # 1) 本地检索长期记忆（不调模型）
        injection = manager.plan_injection(payload)
        if show_injection and not injection.empty:
            print("── 注入上下文 ──")
            if injection.block:
                print(injection.block)
            print("────────────────")

        # 2) 记录用户输入，拼出这一轮的完整消息
        manager.record_user(payload)
        messages = manager.build_messages(injection)

        # 3) 主模型流式回复
        try:
            reply = stream_reply(client, messages, model)
        except AuthenticationError:
            print("\n密钥无效。请检查 .env 里的 DEEPSEEK_API_KEY。")
            manager.short_term.pop()  # 撤回这条没成功的用户输入
            manager.pending_utterances.pop()
            break
        except RateLimitError:
            print("\n请求过于频繁或额度不足，稍后再试。")
            manager.short_term.pop()
            manager.pending_utterances.pop()
            continue
        except APIError as exc:
            print(f"\n接口错误：{exc}")
            manager.short_term.pop()
            manager.pending_utterances.pop()
            continue

        manager.record_assistant(reply)

        # 4) 每 N 轮用小模型抽取一次长期记忆
        note = manager.maybe_extract()
        if note:
            print(f"（长期记忆·自动抽取）{note}")


def main() -> None:
    parser = argparse.ArgumentParser(description="牧濑红莉栖终端对话（带记忆）")
    parser.add_argument(
        "--show-injection",
        action="store_true",
        help="每轮打印注入给模型的长期记忆，方便核对检索是否准确",
    )
    parser.add_argument(
        "--memory-list",
        action="store_true",
        help="只打印长期记忆列表然后退出，不进对话",
    )
    args = parser.parse_args()

    if args.memory_list:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
        print(MemoryManager(MemoryStore(DB_PATH)).render_memory_list())
        return

    chat_loop(show_injection=args.show_injection)


if __name__ == "__main__":
    main()

