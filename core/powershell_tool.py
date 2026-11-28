#!/usr/bin/env python3
"""PowerShell 执行工具。

让助手能像人一样用 PowerShell 一次搞定批量文件操作、查系统信息、
跑现成脚本 —— 而不是绕道 Python 写一堆 os.walk。

## 为什么单独做一个工具，而不是走 run_program

`run_program` 对**任何**非白名单程序都要审批。
PowerShell 是代码解释器（能力约等于无限制），现在每次都要弹窗，
用户明确要求免审批。

做成独立工具，就能**只给 PowerShell 开这个口子**，
其它程序（ffmpeg、curl…）的审批不变 —— 比全局放行精确得多。

## 踩过的坑（都是实测出来的）

  * 脚本走 stdin 传 → PowerShell 5.1 按 ANSI 解，**中文全坏**。不可用。
  * `-EncodedCommand` 中文没问题，但错误流会被序列化成 CLIXML，
    输出里混一堆 XML。能用但要额外清洗。
  * `-Command "长脚本"` 引号嵌套是噩梦。
  * **临时 .ps1 文件（UTF-8 **带 BOM**）+ `-File`** —— 中文正常、无 CLIXML、
    无引号问题、退出码正常传递。这是最终选用的方案。

**BOM 是关键**：PowerShell 5.1 读没有 BOM 的 .ps1 会按 ANSI（中文系统=GBK）解，
脚本里写中文就坏了。加 `\xef\xbb\xbf` 才认 UTF-8。

本机只有 Windows PowerShell 5.1（没有 pwsh 7）。
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent.parent

# 脚本大小上限（防呆：别把一个巨型脚本塞进来）
MAX_SCRIPT_BYTES = 128 * 1024
# 输出上限
MAX_OUTPUT = 20000

# 默认超时。PowerShell 启动本身要 0.5~1 秒，脚本再慢也得给够
DEFAULT_TIMEOUT = 120
MAX_TIMEOUT = 600

# 候选解释器。优先 PowerShell 7（pwsh），没有就退回 5.1
CANDIDATES = (
    r"C:\Program Files\PowerShell\7\pwsh.exe",
    r"C:\Program Files\PowerShell\7-preview\pwsh.exe",
    r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
)


@dataclass
class PsResult:
    ok: bool
    script: str = ""
    stdout: str = ""
    stderr: str = ""
    exit_code: int | None = None
    duration: float = 0.0
    error: str = ""
    lines: list[str] = field(default_factory=list)

    def render(self) -> str:
        parts = []
        if self.error:
            parts.append(f"[执行失败] {self.error}")
        if self.stdout.strip():
            parts.append(self.stdout.rstrip())
        if self.stderr.strip():
            parts.append("--- 错误输出 ---")
            parts.append(self.stderr.rstrip())
        parts.append(f"（退出码 {self.exit_code}，耗时 {self.duration:.1f}s）")
        return "\n".join(parts)


def find_powershell() -> str | None:
    """找一个能用的 PowerShell。"""
    for path in CANDIDATES:
        if Path(path).is_file():
            return path
    # 环境变量兜底
    for name in ("pwsh", "pwsh.exe", "powershell", "powershell.exe"):
        found = _which(name)
        if found:
            return found
    return None


def _which(name: str) -> str | None:
    for d in (os.environ.get("PATH") or "").split(os.pathsep):
        if not d:
            continue
        cand = Path(d) / name
        if cand.is_file():
            return str(cand)
    return None


def strip_clixml(text: str) -> str:
    """把 PowerShell 序列化的错误流还原成人话。

    只在用 -EncodedCommand 时会遇到；-File 一般没有。
    留着是兜底：万一某台机器上行为不同。
    """
    if "#< CLIXML" not in text:
        return text
    head, _, tail = text.partition("#< CLIXML")
    msgs = re.findall(r'<S S="[^"]*">(.*?)</S>', tail, re.S)
    if not msgs:
        return head
    cleaned = []
    for m in msgs:
        m = (m.replace("_x000D__x000A_", "\n").replace("_x000D_", "")
              .replace("_x000A_", "\n")
              .replace("&lt;", "<").replace("&gt;", ">")
              .replace("&amp;", "&").replace("&quot;", '"'))
        cleaned.append(m.strip())
    return head.rstrip() + "\n" + "\n".join(cleaned)


def run(script: str, cwd: str | None = None,
        timeout: int = DEFAULT_TIMEOUT) -> PsResult:
    """跑一段 PowerShell 脚本。

    **审批由调用方负责** —— 这里只管安全地跑。

    做法：把脚本写进一个临时 .ps1（UTF-8 带 BOM），用 -File 执行。
    """
    script = str(script or "")
    if not script.strip():
        return PsResult(ok=False, error="脚本是空的")

    if len(script.encode("utf-8")) > MAX_SCRIPT_BYTES:
        return PsResult(ok=False,
                        error=f"脚本太大（超过 {MAX_SCRIPT_BYTES // 1024} KB）")

    exe = find_powershell()
    if not exe:
        return PsResult(
            ok=False,
            error="这台机器上找不到 PowerShell。"
                  "如实告诉用户，不要改用其它方式硬凑。")

    try:
        timeout = max(5, min(int(timeout or DEFAULT_TIMEOUT), MAX_TIMEOUT))
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT

    workdir = Path(cwd).expanduser() if cwd else WORKSPACE
    if not workdir.is_dir():
        return PsResult(ok=False, error=f"工作目录不存在：{workdir}")

    # 前缀：让中文输出别走 OEM 代码页，并让错误不中断脚本
    prefix = (
        "$ErrorActionPreference = 'Continue'\n"
        "$ProgressPreference = 'SilentlyContinue'\n"
        "try { [Console]::OutputEncoding = "
        "[System.Text.Encoding]::UTF8 } catch { }\n"
    )

    fd, path = tempfile.mkstemp(prefix="kurisu_ps_", suffix=".ps1")
    os.close(fd)
    try:
        # UTF-8 **带 BOM** —— 没有 BOM 的话 5.1 会按 ANSI 读，中文脚本就坏了
        Path(path).write_bytes(b"\xef\xbb\xbf" + (prefix + script).encode("utf-8"))

        started = time.time()
        try:
            proc = subprocess.run(
                [exe, "-NoProfile", "-NonInteractive",
                 "-ExecutionPolicy", "Bypass", "-File", path],
                capture_output=True, timeout=timeout, cwd=str(workdir),
                shell=False,
            )
        except subprocess.TimeoutExpired:
            return PsResult(
                ok=False, script=script,
                duration=time.time() - started,
                error=f"执行超时（>{timeout}s），已终止。"
                      "可以把任务拆小，或者显式传更长的 timeout。")
        except (OSError, subprocess.SubprocessError) as exc:
            return PsResult(ok=False, script=script,
                            error=f"无法执行：{exc}")

        out = _decode(proc.stdout)
        err = _decode(proc.stderr)
        out = strip_clixml(out)
        err = strip_clixml(err)

        return PsResult(
            ok=(proc.returncode == 0),
            script=script,
            stdout=_clip(out),
            stderr=_clip(err),
            exit_code=proc.returncode,
            duration=time.time() - started,
            lines=[l for l in out.splitlines() if l.strip()],
        )
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def _decode(data: bytes) -> str:
    """按 UTF-8 解，坏了再退回 GBK。

    实测走 -File 时输出是 UTF-8，但别的机器/别的代码页可能不同，
    留个兜底比直接变问号强。
    """
    if not data:
        return ""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        for enc in ("gbk", "cp936", "mbcs"):
            try:
                return data.decode(enc)
            except (UnicodeDecodeError, LookupError):
                continue
        return data.decode("utf-8", errors="replace")


def _clip(text: str) -> str:
    if len(text) > MAX_OUTPUT:
        return text[:MAX_OUTPUT] + f"\n…（输出被截断，共 {len(text)} 字符）"
    return text


def available() -> bool:
    return find_powershell() is not None


def version() -> str:
    exe = find_powershell()
    if not exe:
        return "（没找到）"
    try:
        p = subprocess.run(
            [exe, "-NoProfile", "-NonInteractive", "-Command",
             "$PSVersionTable.PSVersion.ToString()"],
            capture_output=True, timeout=30)
        return _decode(p.stdout).strip() or "（读不到版本）"
    except Exception:  # noqa: BLE001
        return "（读不到版本）"
