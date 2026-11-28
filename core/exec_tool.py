#!/usr/bin/env python3
"""程序执行工具。

安全设计：
  * **绝不用 shell=True**。命令以 argv 列表传给 subprocess，从根上避免
    分号、管道、反引号、$() 之类的注入。
  * 白名单内的程序允许直接跑；不在白名单的必须经过 permissions 闸门审批。
  * 提权/持久化/破坏性操作在 permissions 里硬性拒绝，这里不重复判断。
  * 输出有上限，超时强制杀掉，避免挂死。

白名单只放「参数受限且没有内置任意执行能力」的程序。
python / node / bash / cmd 这类**故意不放**——它们能执行任意代码，
等于绕过白名单。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from config import EXEC_MAX_OUTPUT, EXEC_TIMEOUT, WORKSPACE

# 能被白名单放行的程序。key 是程序名（小写、不含扩展名）。
# 注意这些程序本身的参数仍然会过一遍硬性拒绝规则。
WHITELIST: dict[str, dict] = {
    "git": {"desc": "版本控制", "allow": ["status", "log", "diff", "show", "branch", "remote", "ls-files", "rev-parse", "config"]},
    "ls": {"desc": "列目录", "allow": []},
    "dir": {"desc": "列目录", "allow": []},
    "find": {"desc": "查找文件", "allow": []},
    "grep": {"desc": "搜索文本", "allow": []},
    "rg": {"desc": "ripgrep 搜索", "allow": []},
    "head": {"desc": "看文件开头", "allow": []},
    "tail": {"desc": "看文件结尾", "allow": []},
    "wc": {"desc": "统计行数", "allow": []},
    "echo": {"desc": "输出", "allow": []},
    "cat": {"desc": "看文件内容", "allow": []},
    "type": {"desc": "看文件内容", "allow": []},
    "whoami": {"desc": "当前用户", "allow": []},
    "hostname": {"desc": "主机名", "allow": []},
    "date": {"desc": "日期", "allow": []},
    "where": {"desc": "查找程序", "allow": []},
    "which": {"desc": "查找程序", "allow": []},
    "tree": {"desc": "目录树", "allow": []},
    "du": {"desc": "目录大小", "allow": []},
    "df": {"desc": "磁盘空间", "allow": []},
    "ping": {"desc": "连通性测试", "allow": []},
    "curl": {"desc": "HTTP 请求", "allow": []},
    "nslookup": {"desc": "DNS 查询", "allow": []},
    "ipconfig": {"desc": "网络配置", "allow": []},
    "ffmpeg": {"desc": "媒体转码", "allow": []},
    "ffprobe": {"desc": "媒体信息", "allow": []},
    "magick": {"desc": "ImageMagick", "allow": []},
    "pdftotext": {"desc": "PDF 转文本", "allow": []},
    "sqlite3": {"desc": "SQLite CLI", "allow": []},
}

# 明确永远不放白名单的程序：它们能执行任意代码或改系统状态，
# 放了就等于白名单失效。
NEVER_WHITELIST = {
    "cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe",
    "bash", "sh", "zsh", "csh", "wsl",
    # 代码解释器：参数就是代码，等于任意执行
    "python", "python.exe", "python3", "pythonw", "py",
    "node", "node.exe", "deno", "bun", "ruby", "perl", "php", "java", "javac",
    "reg", "regedit", "net", "netsh", "sc", "schtasks", "wmic",
    "diskpart", "format", "fdisk", "mkfs", "mount",
    "taskkill", "shutdown", "bcdedit", "vssadmin", "takeown", "icacls",
    "attrib", "cacls", "runas", "psexec",
}

# Windows 上不存在、但模型很容易误用的 Unix 命令 → 建议改用哪个项目工具。
#
# 踩过：用户让读桌面文件夹，agent 调 run_program(ls) 拿到「找不到程序 'ls'」，
# 又去试 python3（永久黑名单），最后直接说做不到。根因是白名单是按 Unix 写的，
# 而 Windows 上 ls/cat/grep/head/tail 这些都没有对应 .exe。
# 这里把「不存在」翻译成「该用什么」，模型就不会白跑一趟。
_UNIX_FALLBACK = {
    "ls": "list_dir 工具", "dir": "list_dir 工具", "tree": "list_dir 工具",
    "cat": "read_file 工具", "type": "read_file 工具",
    "head": "read_file 工具", "tail": "read_file 工具",
    "more": "read_file 工具", "less": "read_file 工具",
    "grep": "grep_files 工具", "rg": "grep_files 工具",
    "find": "search_files 工具（注意 Windows 的 find.exe 是查文本，不是找文件）",
    "echo": "write_file 工具", "touch": "write_file 工具",
    "which": "where", "whereis": "where",
    "wc": "read_file 工具看行数", "date": "无对应工具",
    "du": "无对应工具", "df": "无对应工具",
    "ffmpeg": "未安装", "ffprobe": "未安装", "magick": "未安装", "sqlite3": "未安装",
}

# 参数里出现这些就要求审批（即使程序在白名单里）
RISKY_ARGS = ["-c", "-e", "--eval", "--exec", "/c", "-Command", "-EncodedCommand"]


@dataclass
class ExecResult:
    ok: bool
    returncode: int | None = None
    stdout: str = ""
    stderr: str = ""
    error: str = ""
    duration: float = 0.0
    command: list[str] = field(default_factory=list)

    def render(self) -> str:
        if self.error:
            return f"[执行失败] {self.error}"
        parts = [f"$ {' '.join(self.command)}", f"退出码 {self.returncode}（耗时 {self.duration:.2f}s）"]
        if self.stdout:
            parts.append("stdout:\n" + self.stdout.strip())
        if self.stderr:
            parts.append("stderr:\n" + self.stderr.strip())
        if not self.stdout and not self.stderr:
            parts.append("（没有输出）")
        return "\n".join(parts)


# 微软商店的 python/python3 是「空壳」：文件存在、能被 which 找到，
# 但一执行就返回 9009、没有任何输出。比「找不到」更误导
# （模型会以为程序在跑、只是没输出）。这里直接判为不可用。
_MS_STORE_STUB = "windowsapps"


def _is_ms_store_stub(path: str) -> bool:
    return _MS_STORE_STUB in (path or "").lower()


def resolve_program(program: str) -> str | None:
    """把程序名或绝对路径解析成真实可执行路径。

    裸程序名走 PATH 查找（`git`、`ipconfig`）。
    绝对路径也允许，但要**存在且是文件**——这样用户可以用完整路径指定
    某个具体的解释器（例如项目 venv 里的 python.exe），
    而不会误命中 PATH 上那个 Windows 商店占位符。

    安全上这不构成绕过：是否放行由 permissions 决定，
    这里的职责只是「找到要执行的对象」。
    """
    if not program or not program.strip():
        return None
    name = program.strip()

    if os.path.isabs(name) or (len(name) > 2 and name[1] == ":"):
        candidate = Path(name)
        if candidate.is_file():
            return None if _is_ms_store_stub(str(candidate)) else str(candidate)
        return None

    # 相对路径形式（./x、sub/x）不接受，避免不小心执行当前目录里的东西
    if "/" in name or "\\" in name:
        return None
    found = shutil.which(name)
    if found and _is_ms_store_stub(found):
        return None          # 微软商店空壳，当作不存在
    return found


def is_whitelisted(program: str, args: list[str]) -> bool:
    """程序是否在白名单内、且参数不触发降级审批。

    注意：带路径的调用**永远不算白名单**。用户指定具体可执行文件时
    必须逐次批准——这既让「用某个特定解释器」成为可能，
    又不给白名单开后门。
    """
    name = Path(program.strip()).stem.lower()
    if name in NEVER_WHITELIST:
        return False
    # 带路径的真身一律需要审批
    if os.path.isabs(program.strip()) or "\\" in program or "/" in program:
        return False
    entry = WHITELIST.get(name)
    if not entry:
        return False
    # 参数里带 eval 类开关 -> 降级为需审批
    for arg in args:
        if any(str(arg).lower() == risky.lower() for risky in RISKY_ARGS):
            return False
        if str(arg).lower().startswith(("--eval", "--exec", "-command")):
            return False
    allowed = entry.get("allow") or []
    if allowed:
        # 有子命令白名单的程序（如 git），第一个非选项参数必须在列
        for arg in args:
            if not str(arg).startswith("-"):
                return str(arg).lower() in [a.lower() for a in allowed]
    return True


def run(program: str, args: list[str] | None = None, cwd: str | None = None,
        timeout: int = EXEC_TIMEOUT) -> ExecResult:
    """执行程序。**调用方必须先通过 permissions 闸门。**

    这里不做审批，只负责安全地执行。
    """
    args = [str(a) for a in (args or [])]
    resolved = resolve_program(program)
    if not resolved:
        # 报错要能指导下一步：告诉模型「这个命令在 Windows 上不存在，改用 XX 工具」，
        # 否则它只会反复换写法或直接放弃。
        name = Path(program.strip()).stem.lower()
        hint = _UNIX_FALLBACK.get(name)
        if name in NEVER_WHITELIST:
            if name in ("python", "python3", "pythonw", "py"):
                error = (f"{program!r} 不能通过 run_program 调用（代码解释器等于任意执行）。"
                         f"另外 PATH 上的 {name} 是微软商店的空壳（退出码 9009）。"
                         f"读文件请直接用 read_file / list_dir 工具，不要绕道跑脚本；"
                         f"确实要跑脚本时用项目解释器的完整路径，且需要逐次批准。")
            else:
                error = (f"{program!r} 属于永久禁止的程序（代码解释器/系统命令），"
                         f"不能通过 run_program 调用")
        elif hint:
            error = (f"找不到程序 {program!r}：Windows 上没有 {name}。"
                     f"请改用 {hint}")
        else:
            error = f"找不到程序 {program!r}，或者不允许用路径方式调用它"
        return ExecResult(ok=False, command=[program, *args], error=error)

    workdir = Path(cwd).expanduser() if cwd else WORKSPACE
    if not workdir.is_dir():
        return ExecResult(
            ok=False, command=[program, *args],
            error=f"工作目录不存在：{workdir}",
        )

    started = time.time()
    try:
        proc = subprocess.run(
            [resolved, *args],
            capture_output=True,
            timeout=timeout,
            cwd=str(workdir),
            shell=False,                     # 关键：绝不启用 shell
            env=os.environ.copy(),
        )
    except subprocess.TimeoutExpired:
        return ExecResult(
            ok=False, command=[program, *args],
            duration=time.time() - started,
            error=f"执行超时（>{timeout}s），已终止",
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return ExecResult(
            ok=False, command=[program, *args],
            duration=time.time() - started,
            error=f"无法执行：{exc}",
        )

    def clip(data: bytes) -> str:
        text = data.decode("utf-8", errors="replace")
        if len(text) > EXEC_MAX_OUTPUT:
            return text[:EXEC_MAX_OUTPUT] + f"\n…（输出被截断，共 {len(text)} 字符）"
        return text

    return ExecResult(
        ok=proc.returncode == 0,
        returncode=proc.returncode,
        stdout=clip(proc.stdout or b""),
        stderr=clip(proc.stderr or b""),
        duration=time.time() - started,
        command=[program, *args],
    )


def whitelist_text() -> str:
    """给模型看的白名单说明。**只列本机真实存在的程序**，不存在的标明替代工具。

    踩过：原来把 29 个程序全列上，其中 18 个在 Windows 上根本不存在
    （ls/cat/grep/head/tail/dir/date…），模型照着调只会拿到「找不到程序」。
    """
    available = [n for n in sorted(WHITELIST) if shutil.which(n)]
    missing = [n for n in sorted(WHITELIST) if not shutil.which(n)]

    lines = ["可用白名单程序（本机真实存在；其余程序需要你逐次批准）："]
    for name in available:
        lines.append(f"  {name:12} {WHITELIST[name]['desc']}")
    if missing:
        lines.append("")
        lines.append("以下命令在本机不存在，**不要调用**，改用对应工具：")
        for name in missing:
            hint = _UNIX_FALLBACK.get(name, "不可用")
            lines.append(f"  {name:10} → {hint}")
    lines.append("\n明确不放行的（能执行任意代码或改系统）：")
    lines.append("  " + "、".join(sorted(NEVER_WHITELIST)))
    return "\n".join(lines)
