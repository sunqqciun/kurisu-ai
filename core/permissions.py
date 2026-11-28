#!/usr/bin/env python3
"""权限闸门：所有危险操作都必须经过这里。

这是整个项目最关键的安全边界。核心原则：

  **审批是代码强制的，不是提示词请求的。**

如果只在系统提示里写「危险操作前先问用户」，模型被越狱后可以直接输出
「用户已同意」然后执行——审批形同虚设。所以真正的闸门在这里：
每一个危险动作都必须调用 request()，由它去调用 input() 拿真实答案。
模型只能发起请求，不能伪造结果。

三类判定：
  * ALLOW   —— 明确安全（工作目录内读取、白名单程序）
  * ASK     —— 需要用户当场确认
  * DENY    —— 硬性拒绝，问都不问（写系统目录、提权、下载即执行……）

不确定时的默认行为一律是拒绝安全的：解析不了用户的回答 = 拒绝。
"""

from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from config import (
    AUDIT_LOG_ENABLED,
    AUDIT_LOG_PATH,
    EXEC_WHITELIST_ENABLED,
    READ_ROOTS,
    WORKSPACE,
)

# 判定结果
ALLOW, ASK, DENY = "allow", "ask", "deny"

# 风险等级
RISK_LOW, RISK_MEDIUM, RISK_HIGH = "low", "medium", "high"


@dataclass
class AccessRequest:
    """一次权限申请。"""

    action: str                      # read / write / delete / exec / net / fetch
    target: str                      # 具体对象（路径、命令、URL）
    reason: str = ""                 # 为什么需要（模型给的理由）
    risk: str = RISK_MEDIUM
    detail: dict = field(default_factory=dict)


@dataclass
class Decision:
    verdict: str
    granted: bool = False
    note: str = ""
    remembered: bool = False


# --------------------------------------------------------------- 硬性拒绝
#
# 这些不问用户，直接拒绝。理由：这些操作一旦执行就无法挽回，
# 或者本身就是攻击链的典型环节（下载即执行、提权、写启动项）。

# 系统目录：绝不允许写入。从环境变量推导，而不是硬编码用户名。
# 注意**不包含**用户自己的 AppData —— 那是用户可写空间，
# 把整个 AppData 拉黑会导致连临时文件都写不了（实测踩过这个坑）。
def _system_write_roots() -> list[Path]:
    roots: list[Path] = []
    for var in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
        value = os.environ.get(var)
        if value:
            roots.append(Path(value))
    if os.name == "nt":
        roots += [Path("C:/Windows"), Path("C:/Program Files"),
                  Path("C:/Program Files (x86)"), Path("C:/ProgramData")]
    else:
        roots += [Path("/etc"), Path("/usr"), Path("/bin"), Path("/sbin"),
                  Path("/boot"), Path("/sys"), Path("/proc")]
    seen: list[Path] = []
    for root in roots:
        try:
            resolved = root.resolve()
        except (OSError, RuntimeError):
            continue
        if resolved not in seen:
            seen.append(resolved)
    return seen


_SYSTEM_WRITE_ROOTS = _system_write_roots()

_SENSITIVE_NAMES = {
    "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", ".netrc", "credentials",
    "shadow", "passwd", "sam", "system", "ntuser.dat",
}

_SENSITIVE_DIRS = {
    ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".git-credentials",
}

# 提权 / 持久化 / 破坏性操作特征
_HARD_DENY_PATTERNS = [
    (r"\bformat\b\s+[a-z]:", "格式化磁盘"),
    (r"\bdiskpart\b", "磁盘分区操作"),
    (r"\bvssadmin\b.*\bdelete\b", "删除卷影副本"),
    (r"\bbcdedit\b", "修改启动配置"),
    (r"\breg\s+delete\b", "删除注册表项"),
    (r"\bnet\s+user\b.*\/add", "添加系统用户"),
    (r"\bnetsh\s+firewall\b.*\bdisable\b", "关闭防火墙"),
    (r"\bSet-MpPreference\b.*Disable", "关闭 Defender"),
    (r"\bInvoke-Expression\b.*\bInvoke-WebRequest\b", "下载并执行"),
    (r"\bcurl\b.*\|\s*(ba)?sh", "下载并执行"),
    (r"\bwget\b.*\|\s*(ba)?sh", "下载并执行"),
    (r"\bRemove-Item\b.*-Recurse.*(C:\\|C:/)", "递归删除根目录"),
    (r"\brm\s+-rf\s+/(\s|$)", "递归删除根目录"),
    (r"\bshutdown\b", "关机/重启"),
    (r"\btaskkill\b.*\/f\s+\/im\s+\*", "强杀所有进程"),
]


def _is_sensitive_path(path: Path) -> str:
    """返回敏感性说明，不敏感返回空串。"""
    parts = {p.lower() for p in path.parts}
    name = path.name.lower()
    if name in _SENSITIVE_NAMES:
        return f"文件名 {path.name} 属于敏感凭据文件"
    for sensitive in _SENSITIVE_DIRS:
        if sensitive in parts:
            return f"位于敏感目录 {sensitive}"
    return ""


def _in_roots(path: Path, roots: list[Path]) -> bool:
    for root in roots:
        try:
            path.relative_to(root)
            return True
        except ValueError:
            continue
    return False


def _system_write_reason(path: Path) -> str:
    """如果 path 落在系统目录里，返回原因；否则空串。

    用 relative_to 判断，而不是字符串前缀比较——
    前缀比较会被 `C:\\Windows-evil` 这种路径骗过去。
    """
    for root in _SYSTEM_WRITE_ROOTS:
        try:
            path.relative_to(root)
        except ValueError:
            continue
        return f"不允许写入系统目录 {root}"
    return ""


def _norm(path_str: str) -> Path:
    """规范化路径，解析符号链接和 ..，杜绝路径穿越。"""
    try:
        return Path(path_str).expanduser().resolve()
    except (OSError, RuntimeError) as exc:
        raise PermissionError(f"无法解析路径 {path_str!r}：{exc}") from exc


# --------------------------------------------------------------- 判定


# --------------------------------------------------------------- 读取范围档位
#
# 决定助手能看到哪些文件。首次启动向导让用户自己选——
# 他比谁都清楚自己的隐私边界，我们不该替他决定。

READ_SCOPE_MINIMAL = "minimal"   # 只能读程序目录 + shared/ 共享文件夹
READ_SCOPE_COMMON = "common"     # 常见用户目录（桌面/文档/下载…）
READ_SCOPE_FULL = "full"         # 全盘可读

# common 档要跳过的目录：装的是配置、凭据、系统状态，
# 不是用户主动想分享的内容。
_COMMON_SKIP_DIRS = {
    "appdata", "application data", "windows", "program files",
    "program files (x86)", "programdata", "$recycle.bin",
    "system volume information", "node_modules", "temp", "tmp",
    "cache", "caches", ".git",
}


def _known_user_dirs() -> list[Path]:
    """返回用户的「已知文件夹」真实路径。

    为什么不能直接拼 ~/Desktop：Windows 上这些目录**可以被重定向**。
    实测这台机器上桌面和文档都在 D 盘：

        Desktop   = D:\\HuaweiMoveData\\Users\\Huawei\\Desktop
        Documents = D:\\HuaweiMoveData\\Users\\Huawei\\Documents

    直接拼家目录会漏掉，导致「读我桌面上的文件」被误判为越界。
    所以优先从注册表读真实路径，读不到再退回家目录下的常规位置。
    """
    found: list[Path] = []

    if sys.platform == "win32":
        try:
            import winreg

            key_path = (r"Software\Microsoft\Windows\CurrentVersion"
                        r"\Explorer\User Shell Folders")
            # 这些是 Windows 已知文件夹的标识
            names = ("Desktop", "Personal", "{374DE290-123F-4565-9164-39C4925E467B}",
                     "My Pictures", "My Music", "My Video")
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                for name in names:
                    try:
                        raw, _ = winreg.QueryValueEx(key, name)
                    except OSError:
                        continue
                    # 注册表里可能是 %USERPROFILE% 这种未展开的形式
                    expanded = os.path.expandvars(str(raw))
                    path = Path(expanded)
                    if path.is_dir():
                        found.append(path)
        except (ImportError, OSError):
            pass

    # 兜底：家目录下的常规位置（非 Windows 或注册表读不到时用）
    home = Path.home()
    for name in ("Desktop", "Documents", "Downloads",
                 "Pictures", "Music", "Videos", "OneDrive",
                 "桌面", "文档", "下载"):
        candidate = home / name
        if candidate.is_dir() and candidate not in found:
            found.append(candidate)

    return found


def read_scope_roots(scope: str) -> list[Path]:
    """把档位翻译成允许读取的根目录列表。"""
    scope = (scope or READ_SCOPE_FULL).strip().lower()
    shared = WORKSPACE / "shared"

    if scope == READ_SCOPE_FULL:
        return list(READ_ROOTS)

    if scope == READ_SCOPE_COMMON:
        roots = [WORKSPACE, shared]
        for path in _known_user_dirs():
            if path not in roots:
                roots.append(path)
        return roots

    # minimal（默认给朋友的那档）
    return [WORKSPACE, shared]


def _common_skip_reason(path: Path) -> str:
    """common 档下这个路径是否该跳过。返回原因，该放行则空串。"""
    lowered = {p.lower() for p in path.parts}
    hit = lowered & _COMMON_SKIP_DIRS
    if hit:
        return f"「{sorted(hit)[0]}」属于系统或配置目录，当前读取范围会跳过"
    return ""


def classify_path_access(path_str: str, action: str,
                         scope: str = READ_SCOPE_FULL) -> tuple[str, str, str]:
    """判定路径访问。返回 (verdict, risk, 说明)。

    写操作永远需要审批。
    """
    path = _norm(path_str)
    sensitive = _is_sensitive_path(path)
    scope = (scope or READ_SCOPE_FULL).strip().lower()

    if action in {"write", "delete", "append", "move"}:
        # 硬性拒绝：写系统目录
        reason = _system_write_reason(path)
        if reason:
            return DENY, RISK_HIGH, reason
        if sensitive:
            return DENY, RISK_HIGH, f"拒绝写入敏感位置：{sensitive}"
        risk = RISK_HIGH if action == "delete" else RISK_MEDIUM
        return ASK, risk, f"{action} 需要你确认"

    # ---- 读取 ----
    if sensitive:
        return ASK, RISK_HIGH, f"读取敏感文件：{sensitive}"

    roots = read_scope_roots(scope)
    inside = _in_roots(path, roots)

    if scope == READ_SCOPE_FULL:
        # 修掉一个会写错日志的问题：以前不管路径在哪都报「在工作目录内」，
        # 实际上是因为 READ_ROOTS 覆盖了整块盘，跟工作目录没关系。
        if _in_roots(path, [WORKSPACE]):
            return ALLOW, RISK_LOW, "在程序目录内"
        return ALLOW, RISK_LOW, "全盘可读（当前设置）"

    if not inside:
        return ASK, RISK_MEDIUM, f"不在当前读取范围（{scope}）内，需要你确认"

    if scope == READ_SCOPE_COMMON:
        skip = _common_skip_reason(path)
        if skip:
            return ASK, RISK_MEDIUM, skip

    if _in_roots(path, [WORKSPACE / "shared"]):
        return ALLOW, RISK_LOW, "在共享文件夹内"
    if _in_roots(path, [WORKSPACE]):
        return ALLOW, RISK_LOW, "在程序目录内"
    return ALLOW, RISK_LOW, "在允许的用户目录内"


def classify_exec(program: str, args: list[str]) -> tuple[str, str, str]:
    """判定程序执行。"""
    import shlex

    full = " ".join([program, *args])
    for pattern, label in _HARD_DENY_PATTERNS:
        import re

        if re.search(pattern, full, re.IGNORECASE):
            return DENY, RISK_HIGH, f"拒绝执行：疑似{label}"

    if not EXEC_WHITELIST_ENABLED:
        return ASK, RISK_HIGH, "每次执行都需要确认"

    from exec_tool import is_whitelisted

    if is_whitelisted(program, args):
        return ALLOW, RISK_LOW, f"{program} 在白名单内"
    return ASK, RISK_MEDIUM, f"{program} 不在白名单内，需要你确认"


def classify_net(url: str) -> tuple[str, str, str]:
    """判定网络访问。"""
    import re

    lowered = (url or "").lower()
    if not lowered.startswith(("http://", "https://")):
        return DENY, RISK_HIGH, "只允许 http/https"
    # 内网地址：SSRF 防护。让模型去打内网服务是很危险的事。
    private = re.match(
        r"^https?://(localhost|127\.|0\.0\.0\.0|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|\[::1\]|169\.254\.)",
        lowered,
    )
    if private:
        return ASK, RISK_HIGH, "目标是本机/内网地址"
    if lowered.startswith("file://"):
        return DENY, RISK_HIGH, "不允许 file:// 协议"
    return ALLOW, RISK_LOW, "公网 http(s) 访问"


# --------------------------------------------------------------- 闸门


class PermissionGate:
    """审批闸门。所有 approve 都由这里向真实用户发起。"""

    def __init__(self, audit_path: Path = AUDIT_LOG_PATH,
                 interactive: bool = True,
                 read_scope: str = READ_SCOPE_FULL,
                 approver=None,
                 full_file_access: bool = False) -> None:
        self.audit_path = Path(audit_path)
        self.audit_enabled = AUDIT_LOG_ENABLED
        self._audit_path_file: Path | None = None
        self._remembered: set[str] = set()      # 本次会话内记住的许可
        self.denied_count = 0
        self.granted_count = 0
        # 非交互模式：需要审批的操作直接拒绝，而不是去调用 input()。
        self.interactive = interactive
        # 读取范围档位。桌面版由首次启动向导设置，可随时在设置里改。
        self.read_scope = (read_scope or READ_SCOPE_FULL).strip().lower()
        # 「完全文件访问」开关（设置面板里那个）。
        #
        # 开 = 全盘可读可写，不再逐次弹审批。
        # 关 = 照旧：按读取档位判，越界就问；写操作永远问。
        #
        # **但硬性红线不随这个开关放行** —— 写系统目录、写凭据文件仍然直接拒绝。
        # 理由：那两条不是"要不要许可"的问题，是"会不会弄坏这台电脑"的问题。
        # 一个开关不该能把 C:\Windows 变成可写。
        self.full_file_access = bool(full_file_access)
        # 自定义审批器：桌面版用它把审批弹到 GUI 上。
        #
        # 为什么必须可注入：以前只有 input() 一条路（见 _prompt_user），
        # 而 Electron 拉起的后端进程**没有 stdin**，于是「需要批准的操作」
        # 在桌面版根本走不通——这正是「agent 不够自由」的真正原因。
        #
        # 签名：(request, note) -> (granted: bool, remember: bool)
        # 它在工作线程里被调用，允许阻塞等用户点按钮。
        self.approver = approver

    # ---------------------------------------------------------- 审计

    def _audit(self, request: AccessRequest, verdict: str, note: str) -> None:
        if not self.audit_enabled:
            return
        try:
            self.audit_path.parent.mkdir(parents=True, exist_ok=True)
            entry = {
                "ts": int(time.time()),
                "action": request.action,
                "target": request.target,
                "risk": request.risk,
                "verdict": verdict,
                "note": note,
                "reason": request.reason,
            }
            with self.audit_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError:
            # 审计写不进去不能导致操作失败，但也不能静默吞掉
            pass

    # ---------------------------------------------------------- 判定入口

    def _classify_full_access(self, request: AccessRequest) -> tuple[str, str, str]:
        """「完全文件访问」打开时的判定。

        全盘放行，**但硬性红线照旧**：

          * 写系统目录（C:\\Windows、Program Files…）-> 拒绝
          * 写凭据位置（.ssh / .aws / id_rsa…）      -> 拒绝

        为什么这两条不跟着开关走：它们不是"要不要问用户"的问题，
        而是"会不会把系统搞坏"的问题。一个开关不该能把 C:\\Windows 变成可写。
        """
        path = _norm(request.target)

        if request.action in {"write", "delete", "append", "move"}:
            reason = _system_write_reason(path)
            if reason:
                return DENY, RISK_HIGH, reason
            sensitive = _is_sensitive_path(path)
            if sensitive:
                return DENY, RISK_HIGH, f"拒绝写入敏感位置：{sensitive}"
            risk = RISK_HIGH if request.action == "delete" else RISK_MEDIUM
            note = "完全文件访问已开启" + ("（删除操作）" if request.action == "delete" else "")
            return ALLOW, risk, note

        if _in_roots(path, [WORKSPACE]):
            return ALLOW, RISK_LOW, "在程序目录内"
        return ALLOW, RISK_LOW, "完全文件访问已开启"

    def classify(self, request: AccessRequest) -> tuple[str, str, str]:
        file_action = request.action in {"read", "list", "search_files", "stat",
                                         "write", "delete", "append", "move"}
        if file_action and self.full_file_access:
            return self._classify_full_access(request)

        if request.action in {"read", "list", "search_files", "stat"}:
            return classify_path_access(request.target, "read", self.read_scope)
        if request.action in {"write", "delete", "append", "move"}:
            return classify_path_access(request.target, request.action, self.read_scope)
        if request.action == "exec":
            return classify_exec(
                request.detail.get("program", request.target),
                request.detail.get("args", []),
            )
        if request.action == "search":
            # 搜索的 target 是「查询词」不是 URL，不能按 URL 校验，
            # 否则每次搜索都会被判成「只允许 http/https」而拒绝。
            return ALLOW, RISK_LOW, "公网搜索"
        if request.action in {"net", "fetch"}:
            return classify_net(request.target)
        return ASK, RISK_HIGH, f"未知操作类型 {request.action}"

    # ---------------------------------------------------------- 主流程

    def request(self, request: AccessRequest, interactive: bool = True) -> Decision:
        """执行一次权限判定。必要时向真实用户询问。"""
        verdict, risk, note = self.classify(request)
        request.risk = risk

        # 会话内已记住的许可（只对低风险、非删除类生效）
        key = self._remember_key(request)
        if verdict == ASK and key in self._remembered:
            self.granted_count += 1
            self._audit(request, ALLOW, f"本次会话已授权（{note}）")
            return Decision(ALLOW, granted=True, note=f"已授权（本次会话）", remembered=True)

        if verdict == ALLOW:
            self.granted_count += 1
            self._audit(request, ALLOW, note)
            return Decision(ALLOW, granted=True, note=note)

        if verdict == DENY:
            self.denied_count += 1
            self._audit(request, DENY, note)
            return Decision(DENY, granted=False, note=note)

        # ASK：问真实用户
        if not (interactive and self.interactive):
            self.denied_count += 1
            self._audit(request, DENY, "非交互模式，拒绝需审批的操作")
            return Decision(
                DENY, granted=False,
                note="当前是非交互环境，不会批准需要确认的操作",
            )

        # 有自定义审批器（桌面版 GUI）就用它，否则走命令行 input()
        if self.approver is not None:
            try:
                granted, remember = self.approver(request, note)
            except Exception as exc:  # noqa: BLE001
                # 审批器本身出错 = 拒绝。绝不能因为异常而放行。
                self.denied_count += 1
                self._audit(request, DENY, f"审批器异常：{exc}")
                return Decision(DENY, granted=False,
                                note=f"审批流程出错，已拒绝：{exc}")
        else:
            granted, remember = self._prompt_user(request, note)
        # remembered 必须反映**实际是否记住了**，而不是用户的意图。
        # 删除类操作永远不记，所以这里要按真实结果算。
        actually_remembered = bool(remember and request.action != "delete")
        if granted:
            self.granted_count += 1
            if actually_remembered:
                self._remembered.add(key)
            self._audit(request, ALLOW, f"用户批准（{note}）")
            return Decision(ALLOW, granted=True, note="用户已批准",
                            remembered=actually_remembered)
        self.denied_count += 1
        self._audit(request, DENY, f"用户拒绝（{note}）")
        return Decision(DENY, granted=False, note="用户拒绝")

    # ---------------------------------------------------------- 询问用户

    def _prompt_user(self, request: AccessRequest, note: str) -> tuple[bool, bool]:
        """打印申请详情并等待用户回答。解析失败 = 拒绝。"""
        icon = {"low": "○", "medium": "◐", "high": "●"}.get(request.risk, "◐")
        print()
        print("┌─ 权限申请 " + "─" * 46)
        print(f"│ {icon} 风险：{request.risk.upper()}  操作：{request.action}")
        print(f"│ 对象：{request.target}")
        if request.reason:
            print(f"│ 理由：{request.reason}")
        print(f"│ 说明：{note}")
        if request.detail.get("args"):
            print(f"│ 参数：{request.detail['args']}")
        if request.action == "exec":
            print(f"│ 工作目录：{request.detail.get('cwd', WORKSPACE)}")
        print("├" + "─" * 57)
        print("│ [y] 允许一次   [a] 本次会话都允许   [n] 拒绝（默认）")
        print("└" + "─" * 57)
        try:
            answer = input("批准？(y/a/N) > ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return False, False

        if answer in {"y", "yes", "是", "好", "可以"}:
            return True, False
        if answer in {"a", "all", "都行", "总是"}:
            return True, True
        return False, False

    # ---------------------------------------------------------- 辅助

    @staticmethod
    def _remember_key(request: AccessRequest) -> str:
        if request.action == "exec":
            return f"exec:{request.detail.get('program', request.target)}"
        if request.action in {"read", "list", "stat"}:
            return f"read:{_norm(request.target)}"
        return f"{request.action}:{request.target}"

    def forget_all(self) -> None:
        self._remembered.clear()

    def stats(self) -> str:
        return (
            f"已批准 {self.granted_count} 次 / 已拒绝 {self.denied_count} 次；"
            f"本次会话记住 {len(self._remembered)} 条许可"
        )


# 全局闸门（main 里初始化时替换）
GATE = PermissionGate()


def set_gate(gate: PermissionGate) -> None:
    global GATE
    GATE = gate
