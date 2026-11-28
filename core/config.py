#!/usr/bin/env python3
"""记忆系统的可调参数。

设计约定（来自需求方的准确度清单）：
1. 只有用户说的才算事实，助理的猜测进 pending，默认不注入。
2. 一条一事，禁止大段散文。
3. 同一 topic 冲突则覆盖，不并存。
4. 注入时写明「只许使用列出的记忆，没有就当不知道」。
5. /memory 让人能查看、删除、确认。
6. 「可能是」不许写成「就是」。
"""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # 项目根（core/ 的上一级）


def _writable_data_dir() -> Path:
    """可写的运行期数据目录。

    源码运行时是项目下的 data/。
    打包后 ROOT 指向 PyInstaller 的临时解包目录（只读、每次启动都会变），
    所以必须改用用户数据目录，否则记忆库和截图会写不进去、也留不下来。
    优先级：KURISU_DATA_DIR（Electron 会传 userData）> %APPDATA% > 项目 data/。
    """
    env = os.getenv("KURISU_DATA_DIR", "").strip()
    if env:
        return Path(env)
    try:
        import runtime_paths
        if runtime_paths.is_frozen():
            base = os.getenv("APPDATA") or os.getenv("LOCALAPPDATA")
            if base:
                return Path(base) / "kurisu-desktop"
    except ImportError:
        pass
    return ROOT / "data"


DATA_DIR = _writable_data_dir()

# ---------------------------------------------------------------- 存储

# 长期记忆库。放在 data/ 下，已加进 .gitignore。
DB_PATH = Path(os.getenv("KURISU_DB", "") or (DATA_DIR / "memory.db"))

# 主体标识。目前只有一个用户；将来要多用户/多存档，改这里即可。
SUBJECT = "user"

# ---------------------------------------------------------------- 轮次口径

# 「一轮」= 一问一答（2 条消息）。
# 短期记忆：内存里最多保留最近这么多轮发给模型。
STM_MAX_TURNS = int(os.getenv("KURISU_STM_TURNS", "20"))

# 长期记忆：每积累这么多轮，用小模型抽取一次。
LTM_EXTRACT_EVERY_TURNS = int(os.getenv("KURISU_LTM_EVERY", "10"))

# 退出时，不满一个抽取周期的尾巴是否补抽一次。
# 不补的话刚聊完的内容会丢；补的话每次退出多 1 次调用。
LTM_EXTRACT_ON_EXIT = os.getenv("KURISU_LTM_ON_EXIT", "1").strip() not in {"0", "false", "no"}

# 一次抽取最多写入多少条。防止模型把整段对话抄进来。
LTM_MAX_FACTS_PER_EXTRACT = 8

# 单条 value 的硬长度上限，超了直接截断——「一条一事」的物理保障。
LTM_MAX_VALUE_CHARS = 120

# ---------------------------------------------------------------- 检索

# 每轮注入几条长期记忆。太多了反而把上下文顶爆。
RETRIEVAL_TOP_K = int(os.getenv("KURISU_TOP_K", "6"))

# 低于这个分数的视为没命中，不注入。宁可说不知道，也别塞无关记忆。
# 注意：这个值必须 > W_CHAR，否则「只重合了一两个汉字」的记忆也会被注入。
RETRIEVAL_MIN_SCORE = float(os.getenv("KURISU_MIN_SCORE", "0.32"))

# 待确认（pending）事实的准入倍率：分数必须达到 RETRIEVAL_MIN_SCORE * 这个倍率。
# 清单第 6 条：带「可能」的内容不能像确定事实那样容易被翻出来当谈资。
PENDING_SCORE_FACTOR = 1.6

# 一次最多带几条待确认事实进上下文。
PENDING_TOP_K = 1

# 打分权重。
#   token  = jieba 词重合（主信号，最准）
#   bigram = 字符二元组（词切不出来时的补充）
#   char   = 单个汉字（弱信号，解决「叫小明」vs「我叫什么」这类词形不一致）
# 关键：char 单独命中时总分 < RETRIEVAL_MIN_SCORE，所以弱信号不会造成误召回。
W_TOKEN = 1.0
W_BIGRAM = 0.5
W_CHAR = 0.3
W_IMPORTANCE = 0.15
DECAY_HALFLIFE_TURNS = 60.0

# 关联历史消息条数（今日话题）。0 = 关闭，纯靠关键词检索。
RELATED_HISTORY_TURNS = int(os.getenv("KURISU_RELATED_TURNS", "2"))

# ---------------------------------------------------------------- 核心记忆常驻
#
# 为什么需要这个：检索是逐条关键词匹配的。用户问「我叫什么」能召回姓名，
# 但问「你还记得我吗」时关键词一条都命中不了 —— 注入块变成「没有任何相关记忆」，
# 而系统提示又写着「没列出来的一律当作不知道」，于是模型老实回答「我不记得」。
# 这不是模型说谎，是给它的信息太少。
#
# 所以重要度高的已确认事实永远注入，不参与关键词筛选。
# 代价是每轮多几十 token，换来的是「它一直认识你」的体感。
CORE_FACTS_ENABLED = os.getenv("KURISU_CORE_FACTS", "1").strip() not in {"0", "false", "no"}

# 重要度达到这个值就进核心常驻集合
CORE_FACTS_MIN_IMPORTANCE = int(os.getenv("KURISU_CORE_IMPORTANCE", "3"))

# 核心常驻最多带几条，防止库变大后把上下文顶爆
CORE_FACTS_LIMIT = int(os.getenv("KURISU_CORE_LIMIT", "8"))

# 命中「跟对方有关」的问法（记得/我们/关于我/我是谁…）时，
# 额外放宽召回条数 —— 泛问也能多想起一些
PERSONAL_QUERY_BOOST = os.getenv("KURISU_PERSONAL_BOOST", "1").strip() not in {"0", "false", "no"}
PERSONAL_QUERY_EXTRA = int(os.getenv("KURISU_PERSONAL_EXTRA", "4"))

# ---------------------------------------------------------------- 模型

CHAR_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-chat").strip() or "deepseek-chat"

# 抽取用的「小模型」。空字符串表示复用主模型。
# 想省钱可以设成更便宜的型号，例如 .env 里写 DEEPSEEK_SMALL_MODEL=deepseek-chat
SMALL_MODEL = os.getenv("DEEPSEEK_SMALL_MODEL", "").strip() or CHAR_MODEL

# 抽取温度要低，否则模型爱发挥。
EXTRACT_TEMPERATURE = 0.1
CHAT_TEMPERATURE = 0.85

# ---------------------------------------------------------------- 数学

# 证明草稿用的模型。deepseek-reasoner 会给出推理过程，适合证明。
PROOF_MODEL = os.getenv("DEEPSEEK_PROOF_MODEL", "").strip() or "deepseek-reasoner"

# 是否允许模型在对话中调用 sympy 工具（function calling）。
MATH_TOOL_ENABLED = os.getenv("KURISU_MATH_TOOL", "1").strip() not in {"0", "false", "no"}

# 一次对话里最多允许的连续工具调用轮数，防止模型来回空转烧钱。
# 数学路径（sympy + 技能 + run_program）轮数。
MATH_TOOL_MAX_ROUNDS = int(os.getenv("KURISU_MATH_TOOL_ROUNDS", "20"))

# 聊天/通用 agent 路径（全部工具）的轮数上限。长任务（读整本扫描教材等）
# 需要较多轮次，故给得比数学路径更宽。
CHAT_TOOL_MAX_ROUNDS = int(os.getenv("KURISU_CHAT_TOOL_ROUNDS", "50"))

# 同一个工具调用（同名同参数）在本轮重复多少次就判为「卡死」、强制停下。
# 这是安全阀：既放开轮数上限，又防止模型对同一个失败调用无限重试烧钱。
MAX_REPEAT_TOOL = int(os.getenv("KURISU_MAX_REPEAT_TOOL", "5"))

# 证明草稿的输出上限（reasoner 的思考过程不计入）
PROOF_MAX_TOKENS = int(os.getenv("KURISU_PROOF_MAX_TOKENS", "2048"))

# Lean 单次验证的超时（秒）。搜索爆炸时不会把进程挂死。
LEAN_TIMEOUT = int(os.getenv("KURISU_LEAN_TIMEOUT", "120"))

# ---------------------------------------------------------------- 环境访问

# 工作目录。默认只在这里面自由活动。
WORKSPACE = Path(os.getenv("KURISU_WORKSPACE", "") or ROOT)

# 读取范围。用户选择了「全盘可读」，所以默认整个盘都允许读。
# 想收紧就改这里，例如只留 [WORKSPACE]。
_default_read_roots = os.getenv("KURISU_READ_ROOTS", "")
if _default_read_roots.strip():
    READ_ROOTS = [Path(p.strip()) for p in _default_read_roots.split(";") if p.strip()]
else:
    # 所有存在的盘符根目录
    READ_ROOTS = [Path(f"{chr(c)}:\\") for c in range(ord("A"), ord("Z") + 1) if Path(f"{chr(c)}:\\").exists()]

# 写操作一律需要审批（用户明确要求「不可写」）。
WRITE_REQUIRES_APPROVAL = True

# 程序执行白名单开关。关掉则每次执行都要审批。
EXEC_WHITELIST_ENABLED = os.getenv("KURISU_EXEC_WHITELIST", "1").strip() not in {"0", "false", "no"}

# 单次程序执行的超时（秒）
EXEC_TIMEOUT = int(os.getenv("KURISU_EXEC_TIMEOUT", "60"))

# 单次执行的输出上限（字节），防止 yes 之类的命令把内存打爆
EXEC_MAX_OUTPUT = int(os.getenv("KURISU_EXEC_MAX_OUTPUT", "60000"))

# 读文件的默认上限
READ_MAX_BYTES = int(os.getenv("KURISU_READ_MAX_BYTES", "200000"))

# 网页抓取上限与超时
WEB_TIMEOUT = int(os.getenv("KURISU_WEB_TIMEOUT", "25"))
WEB_MAX_BYTES = int(os.getenv("KURISU_WEB_MAX_BYTES", "400000"))

# 搜索 provider：auto / bing / baidu / sogou / api
SEARCH_PROVIDER = os.getenv("KURISU_SEARCH_PROVIDER", "auto").strip() or "auto"
# 可选：接入商业搜索 API 时填这里（预留）
SEARCH_API_KEY = os.getenv("KURISU_SEARCH_API_KEY", "").strip()
SEARCH_API_URL = os.getenv("KURISU_SEARCH_API_URL", "").strip()

# 网络代理。中国网络环境下访问 Google/DDG/Wikipedia 可能需要。
# 留空则自动读取系统代理设置。
PROXY = os.getenv("KURISU_PROXY", "").strip()
AUTO_DETECT_PROXY = os.getenv("KURISU_AUTO_PROXY", "1").strip() not in {"0", "false", "no"}

# 审计日志：记录每一次权限判定，便于事后核对
AUDIT_LOG_ENABLED = os.getenv("KURISU_AUDIT", "1").strip() not in {"0", "false", "no"}
AUDIT_LOG_PATH = Path(os.getenv("KURISU_AUDIT_PATH", "") or (DATA_DIR / "audit.jsonl"))

# 只读模式：关掉所有工具，退回纯对话 + 数学
TOOLS_ENABLED = os.getenv("KURISU_TOOLS", "1").strip() not in {"0", "false", "no"}

# ---------------------------------------------------------------- 屏幕活动观测
#
# 目标：让助手知道你在干什么，写进短期记忆，重要的沉淀到长期记忆。
#
# 核心原则和记忆检索一致：**本地先筛，再决定要不要花 API。**
# 本地每 2 秒读一次活动窗口（ctypes，零成本、不截图），
# 窗口变了或到了心跳间隔才截图交给视觉模型。
ACTIVITY_WATCH_ENABLED = os.getenv("KURISU_WATCH", "1").strip() not in {"0", "false", "no"}

# 本地轮询周期（秒）。只读窗口标题，不截图，代价极低。
ACTIVITY_POLL_SECONDS = float(os.getenv("KURISU_WATCH_POLL", "2"))

# 同一窗口停留超过这么久也看一眼（防止一个窗口里内容变化被漏掉）
ACTIVITY_HEARTBEAT_SECONDS = float(os.getenv("KURISU_WATCH_HEARTBEAT", "300"))

# 两次截图之间的最小间隔，防止频繁切窗口导致疯狂调用
ACTIVITY_MIN_INTERVAL_SECONDS = float(os.getenv("KURISU_WATCH_MIN_INTERVAL", "20"))

# 截图缩放后的最长边。图片按 token 计费（一张最多 384 token），
# 缩小尺寸能减少上传耗时，对识别质量影响很小。
ACTIVITY_MAX_IMAGE_SIDE = int(os.getenv("KURISU_WATCH_MAX_SIDE", "1280"))

# 视觉模型。deepseek-chat 现在落到 deepseek-flash，支持图像理解。
VISION_MODEL = os.getenv("DEEPSEEK_VISION_MODEL", "").strip() or "deepseek-flash"

# 截图是否落盘 + 保留时长
ACTIVITY_KEEP_SCREENSHOTS = os.getenv("KURISU_WATCH_KEEP", "1").strip() not in {"0", "false", "no"}
ACTIVITY_SCREENSHOT_TTL_HOURS = float(os.getenv("KURISU_WATCH_TTL_HOURS", "24"))
ACTIVITY_SCREENSHOT_DIR = Path(
    os.getenv("KURISU_WATCH_DIR", "") or (DATA_DIR / "screenshots")
)

# 敏感窗口过滤。**默认关闭**（用户明确说不用拦），
# 但做成开关，想启用时把 KURISU_WATCH_PRIVATE=1 打开即可。
ACTIVITY_PRIVATE_SKIP = os.getenv("KURISU_WATCH_PRIVATE", "0").strip() not in {"0", "false", "no"}
ACTIVITY_PRIVATE_KEYWORDS = [
    w.strip() for w in os.getenv(
        "KURISU_WATCH_PRIVATE_WORDS",
        "密码,password,1password,bitwarden,lastpass,keepass,"
        "银行,网银,支付,支付宝,微信支付,银行卡,信用卡,"
        "私密,incognito,无痕,隐私模式",
    ).split(",") if w.strip()
]

# 屏幕活动在短期记忆里保留多少条
ACTIVITY_STM_LIMIT = int(os.getenv("KURISU_WATCH_STM_LIMIT", "15"))

# 屏幕洞察：攒够多少条活动批量思考一次，或距上次思考超过多少秒强制想一次。
# （具体生效值以桌面 settings.json 为准，这里只是无桌面配置时的兜底）
WATCH_THINK_EVERY = int(os.getenv("KURISU_WATCH_THINK_EVERY", "6"))
WATCH_THINK_MAX_AGE = float(os.getenv("KURISU_WATCH_THINK_MAX_AGE", "180"))

# ---------------------------------------------------------------- 未来扩展
#
# TODO(rethlas): 用户计划在条件允许时接入 "rethlas" 作为额外的证明/推理工具。
#   预留接入点（保持现有一致的调用形态，便于将来替换或并列）：
#     - router.py   : 增加一个路由分支（例如 RETHlas = "rethlas"）
#     - proof_engine.prove(): 增加 use_rethlas 分支，复用 ProofResult
#     - config.py   : 在这里加 RETHlas_* 常量（可执行路径、超时、模型）
#   新工具务必遵守和 lean_tool 相同的诚实原则：
#     没装就明确报告不可用；验证结论只能来自工具自己的输出，不能靠模型声称。
RETHlas_ENABLED = False          # 预留开关，等实现后改为环境变量
RETHlas_COMMAND = ""             # 预留：可执行文件路径
RETHlas_TIMEOUT = 120            # 预留：单次调用超时（秒）
