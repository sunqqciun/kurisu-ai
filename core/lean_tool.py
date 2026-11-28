#!/usr/bin/env python3
"""Lean 4 形式化验证。

**重要**：Lean 是可选的外部依赖。没装的时候这个模块会明确报告「不可用」，
并给出安装指引，绝不会假装证明通过了。

判据（全部来自 Lean 自己的输出，不靠猜测）：
  * exit code == 0
  * 输出里没有 error / sorry
  * 有 .lean 文件被成功编译

`sorry` 尤其重要：Lean 允许用 sorry 占位跳过真正的证明，
如果不管它，一个「sorry 证明」会被当成验证通过——那是最坏的情况。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

# 常见安装位置，装在非 PATH 目录里也能找到
_CANDIDATE_DIRS = [
    Path(os.environ.get("ELAN_HOME", "")) / "bin" if os.environ.get("ELAN_HOME") else None,
    Path.home() / ".elan" / "bin",
    Path.home() / ".cargo" / "bin",
    Path(os.environ.get("LOCALAPPDATA", "")) / "elan" / "bin",
    Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "lean" / "bin",
    Path("C:/lean/bin"),
    Path("D:/lean/bin"),
]

INSTALL_HINT = (
    "本机没有检测到 Lean 4。安装方式（任选一种）：\n"
    "  1) 官方推荐 elan：\n"
    "     Windows: winget install --id LeanProver.elan\n"
    "     或访问 https://leanprover-community.github.io/get_started.html\n"
    "  2) 装好后执行：elan toolchain install stable\n"
    "  3) 验证：lean --version\n"
    "装好后重启本程序即可自动识别。\n"
    "在此之前，证明类问题会由 deepseek-reasoner 打草稿（非形式化，仅供推敲）。"
)

# 检测到这些就认为没有真正证明
_BAD_PATTERNS = [
    (re.compile(r"\bsorry\b"), "证明里含 sorry（占位符，等于没证明）"),
    (re.compile(r"\berror\b", re.IGNORECASE), "Lean 报了 error"),
    (re.compile(r"\bunsolved goals\b", re.IGNORECASE), "还有未完成的目标"),
    (re.compile(r"unknown (identifier|constant)", re.IGNORECASE), "引用了未知的标识符"),
    (re.compile(r"type mismatch", re.IGNORECASE), "类型不匹配"),
    (re.compile(r"^\s*declaration .* uses 'sorry'", re.IGNORECASE | re.MULTILINE), "声明使用了 sorry"),
]


@dataclass
class LeanCheck:
    available: bool
    version: str = ""
    reason: str = ""
    hint: str = INSTALL_HINT


@dataclass
class LeanResult:
    available: bool
    verified: bool = False
    output: str = ""
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    duration: float = 0.0
    code: str = ""

    def render(self) -> str:
        if not self.available:
            return (
                "[Lean 不可用] " + (self.output or "") + "\n" + INSTALL_HINT
            )
        if self.verified:
            head = "✅ Lean 验证通过（exit 0，无 error / sorry）"
        else:
            head = "❌ Lean 验证未通过"
        parts = [head, f"耗时 {self.duration:.2f}s"]
        if self.errors:
            parts.append("问题：\n  - " + "\n  - ".join(self.errors))
        if self.warnings:
            parts.append("提示：\n  - " + "\n  - ".join(self.warnings))
        if self.output.strip():
            parts.append("Lean 输出：\n" + self.output.strip()[:2000])
        return "\n".join(parts)


def _find_binary(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for directory in _CANDIDATE_DIRS:
        if not directory:
            continue
        for suffix in (".exe", ""):
            candidate = directory / f"{name}{suffix}"
            if candidate.is_file():
                return str(candidate)
    return None


def check_lean() -> LeanCheck:
    """检测 Lean 是否可用。"""
    binary = _find_binary("lean")
    if not binary:
        return LeanCheck(available=False, reason="PATH 和常见安装目录里都没有 lean 可执行文件")
    try:
        proc = subprocess.run(
            [binary, "--version"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return LeanCheck(available=False, reason=f"lean 无法执行：{exc}")
    if proc.returncode != 0:
        return LeanCheck(
            available=False,
            reason=f"lean --version 返回 {proc.returncode}：{(proc.stderr or proc.stdout).strip()[:200]}",
        )
    version = (proc.stdout or "").strip().splitlines()[0] if proc.stdout.strip() else "unknown"
    return LeanCheck(available=True, version=version, reason=binary)


def verify(code: str, timeout: int = 120) -> LeanResult:
    """把 Lean 代码交给 lean 编译验证。

    不通过时会把真实的报错原样返回，方便交给模型修正后重试。
    """
    status = check_lean()
    if not status.available:
        return LeanResult(
            available=False,
            output=f"{status.reason}",
            code=code,
        )

    started = time.time()
    with tempfile.TemporaryDirectory(prefix="kurisu_lean_") as tmp:
        path = Path(tmp) / "Proof.lean"
        path.write_text(code, encoding="utf-8")
        binary = _find_binary("lean") or "lean"
        try:
            proc = subprocess.run(
                [binary, str(path)],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=timeout, cwd=tmp,
                env={**os.environ, "LEAN_PATH": str(Path(tmp))},
            )
        except subprocess.TimeoutExpired:
            return LeanResult(
                available=True, verified=False, code=code,
                duration=time.time() - started,
                errors=[f"验证超时（>{timeout}s），可能是证明过于复杂或触发了搜索爆炸"],
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return LeanResult(
                available=True, verified=False, code=code,
                duration=time.time() - started,
                errors=[f"无法运行 lean：{exc}"],
            )

    duration = time.time() - started
    combined = f"{proc.stdout or ''}\n{proc.stderr or ''}".strip()

    errors: list[str] = []
    warnings: list[str] = []
    for pattern, message in _BAD_PATTERNS:
        if pattern.search(combined):
            errors.append(message)

    if proc.returncode != 0:
        errors.append(f"lean 退出码 {proc.returncode}")

    # 输出里带 warning 的单独归类，不算失败
    for line in combined.splitlines():
        if "warning" in line.lower() and "sorry" not in line.lower():
            warnings.append(line.strip())

    verified = proc.returncode == 0 and not errors

    return LeanResult(
        available=True,
        verified=verified,
        output=combined,
        errors=errors,
        warnings=warnings[:5],
        duration=duration,
        code=code,
    )
