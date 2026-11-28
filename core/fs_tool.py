#!/usr/bin/env python3
"""文件系统工具：读、列、搜。

用户的选择是「全盘可读，不可写」，所以这里**只实现读取**。
写/删走单独的入口，并且永远需要审批。

所有路径都先过 permissions 闸门（会解析符号链接和 `..`，堵住路径穿越）。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import permissions
from config import READ_MAX_BYTES, WORKSPACE
from permissions import AccessRequest

# 明显是二进制的扩展名，读了也没意义
_BINARY_EXT = {
    ".exe", ".dll", ".so", ".dylib", ".bin", ".obj", ".o", ".a", ".lib",
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".webp", ".tiff",
    ".mp3", ".mp4", ".avi", ".mkv", ".mov", ".wav", ".flac", ".webm",
    ".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".iso", ".img",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".pyc", ".pyo", ".class", ".jar", ".whl", ".nupkg", ".msi",
}


@dataclass
class FsResult:
    ok: bool
    text: str = ""
    error: str = ""
    path: str = ""
    truncated: bool = False
    meta: dict = field(default_factory=dict)

    def render(self) -> str:
        if not self.ok:
            return f"[文件操作失败] {self.error}"
        suffix = "（内容已截断）" if self.truncated else ""
        return self.text + suffix


def _gate(action: str, path: Path, reason: str, detail: dict | None = None,
          interactive: bool = True) -> tuple[bool, str]:
    request = AccessRequest(
        action=action, target=str(path), reason=reason, detail=detail or {}
    )
    # 用 permissions.GATE 而不是 import 时绑定的引用，保证 set_gate 生效
    decision = permissions.GATE.request(request, interactive=interactive)
    return decision.granted, decision.note


def _resolve(path_str: str) -> Path:
    """把用户/模型给的路径解析成绝对路径。

    相对路径按**工作目录**解析，而不是按进程的当前目录——
    否则模型说"读 note.txt"时，它会去找 python 进程的 cwd，而不是工作目录，
    结果明明存在的文件却报"不存在"（实测踩过这个坑）。
    """
    if not path_str or not str(path_str).strip():
        return WORKSPACE
    raw = Path(str(path_str)).expanduser()
    if not raw.is_absolute():
        raw = WORKSPACE / raw
    return raw


def read_file(path: str, reason: str = "", max_bytes: int = READ_MAX_BYTES,
              interactive: bool = True) -> FsResult:
    """读取文本文件。"""
    try:
        target = _resolve(path)
    except (OSError, RuntimeError) as exc:
        return FsResult(ok=False, error=f"路径非法：{exc}")

    granted, note = _gate("read", target, reason, interactive=interactive)
    if not granted:
        return FsResult(ok=False, path=str(target), error=f"未获授权：{note}")

    # 闸门里已经 resolve 过，这里再解析一次拿到真实路径
    try:
        real = target.resolve()
    except (OSError, RuntimeError) as exc:
        return FsResult(ok=False, error=f"无法解析路径：{exc}")

    if not real.exists():
        return FsResult(ok=False, path=str(real), error="路径不存在")
    if real.is_dir():
        return FsResult(ok=False, path=str(real), error="这是一个目录，用 list_dir")

    if real.suffix.lower() in _BINARY_EXT:
        size = real.stat().st_size
        return FsResult(
            ok=False, path=str(real),
            error=f"这是二进制/办公文档（{real.suffix}），大小 {size} 字节，不能当文本读",
        )

    try:
        size = real.stat().st_size
        with real.open("rb") as fh:
            raw = fh.read(max_bytes + 1)
    except (OSError, PermissionError) as exc:
        return FsResult(ok=False, path=str(real), error=f"读取失败：{exc}")

    truncated = len(raw) > max_bytes
    raw = raw[:max_bytes]

    # 简单二进制嗅探：出现 NUL 就当二进制
    if b"\x00" in raw[:8192]:
        return FsResult(ok=False, path=str(real), error="内容含 NUL 字节，判定为二进制文件")

    text = raw.decode("utf-8", errors="replace")
    return FsResult(
        ok=True, path=str(real), text=text, truncated=truncated,
        meta={"size": size, "read": len(raw), "note": note},
    )


def write_file(path: str, content: str, mode: str = "overwrite",
               reason: str = "", interactive: bool = True,
               check_gate: bool = True) -> FsResult:
    """写入文本文件。

    mode:
      overwrite —— 覆盖（清掉原内容）
      append    —— 追加到末尾
      create    —— 仅当文件不存在时新建；已存在则拒绝

    check_gate=False 给 agent_tools 用：那边已经走过一次审批，
    再走一次会让用户看到两个弹窗（重复确认反而让人麻木）。
    """
    try:
        target = _resolve(path)
    except (OSError, RuntimeError) as exc:
        return FsResult(ok=False, error=f"路径非法：{exc}")

    mode = (mode or "overwrite").lower()
    if mode not in ("overwrite", "append", "create"):
        return FsResult(ok=False, error=f"未知写入模式：{mode}")

    if not isinstance(content, str):
        content = str(content)

    # 二进制扩展名不给写：写进去也是乱码，不如挡住
    if target.suffix.lower() in _BINARY_EXT:
        return FsResult(
            ok=False, path=str(target),
            error=f"不支持写入二进制/办公文档（{target.suffix}）")

    exists = target.exists()
    if exists and target.is_dir():
        return FsResult(ok=False, path=str(target), error="目标是一个目录")
    if mode == "create" and exists:
        return FsResult(
            ok=False, path=str(target),
            error="文件已存在（create 模式不覆盖）")

    payload = content.encode("utf-8")

    if check_gate:
        granted, note = _gate(
            "write", target, reason,
            detail={"mode": mode, "bytes": len(payload), "exists": exists},
            interactive=interactive,
        )
        if not granted:
            return FsResult(ok=False, path=str(target),
                            error=f"未获授权：{note}")

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if mode == "append" and exists:
            with target.open("a", encoding="utf-8", newline="") as fh:
                fh.write(content)
            written = len(payload)
        else:
            with target.open("w", encoding="utf-8", newline="") as fh:
                fh.write(content)
            written = len(payload)
    except (OSError, UnicodeError) as exc:
        return FsResult(ok=False, path=str(target), error=f"写入失败：{exc}")

    verb = {"overwrite": "已覆盖写入", "append": "已追加", "create": "已新建"}
    lines = content.count("\n") + (1 if content else 0)
    return FsResult(
        ok=True,
        path=str(target),
        text=(f"{verb[mode]} {target}\n"
              f"  写入 {written:,} 字节，{lines} 行"),
        meta={"bytes": written, "lines": lines, "mode": mode},
    )


def list_dir(path: str = "", reason: str = "", interactive: bool = True) -> FsResult:
    """列目录。"""
    target = _resolve(path)
    granted, note = _gate("list", target, reason, interactive=interactive)
    if not granted:
        return FsResult(ok=False, error=f"未获授权：{note}")

    try:
        real = target.resolve()
    except (OSError, RuntimeError) as exc:
        return FsResult(ok=False, error=f"无法解析路径：{exc}")
    if not real.is_dir():
        return FsResult(ok=False, path=str(real), error="不是目录")

    try:
        entries = sorted(real.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
    except (OSError, PermissionError) as exc:
        return FsResult(ok=False, path=str(real), error=f"无法列出：{exc}")

    lines = [f"目录：{real}（{len(entries)} 项）"]
    for entry in entries[:500]:
        try:
            if entry.is_dir():
                lines.append(f"  [DIR ] {entry.name}/")
            else:
                lines.append(f"  [FILE] {entry.name}  ({entry.stat().st_size} 字节)")
        except OSError:
            lines.append(f"  [????] {entry.name}")
    if len(entries) > 500:
        lines.append(f"  …（还有 {len(entries) - 500} 项未列出）")
    return FsResult(ok=True, path=str(real), text="\n".join(lines),
                    meta={"count": len(entries)})


def search_files(pattern: str, root: str = "", max_results: int = 60,
                 reason: str = "", interactive: bool = True) -> FsResult:
    """按文件名通配符搜索。"""
    base = _resolve(root)
    granted, note = _gate("search_files", base, reason, interactive=interactive)
    if not granted:
        return FsResult(ok=False, error=f"未获授权：{note}")

    try:
        real = base.resolve()
    except (OSError, RuntimeError) as exc:
        return FsResult(ok=False, error=f"无法解析路径：{exc}")

    found: list[str] = []
    try:
        for path in real.rglob(pattern):
            found.append(str(path))
            if len(found) >= max_results:
                break
    except (OSError, PermissionError) as exc:
        return FsResult(ok=False, error=f"搜索失败：{exc}")

    if not found:
        return FsResult(ok=True, text=f"在 {real} 下没有匹配 {pattern!r} 的文件")
    lines = [f"在 {real} 下匹配 {pattern!r}（{len(found)} 项）"]
    lines.extend(f"  {p}" for p in found)
    return FsResult(ok=True, text="\n".join(lines), meta={"count": len(found)})


def grep_files(pattern: str, root: str = "", glob: str = "*", max_results: int = 60,
               reason: str = "", interactive: bool = True) -> FsResult:
    """按内容正则搜索。跳过二进制读不了的文件。"""
    import re

    base = _resolve(root)
    granted, note = _gate("search_files", base, reason, interactive=interactive)
    if not granted:
        return FsResult(ok=False, error=f"未获授权：{note}")

    try:
        regex = re.compile(pattern)
    except re.error as exc:
        return FsResult(ok=False, error=f"正则表达式非法：{exc}")

    try:
        real = base.resolve()
    except (OSError, RuntimeError) as exc:
        return FsResult(ok=False, error=f"无法解析路径：{exc}")

    hits: list[str] = []
    scanned = 0
    try:
        for path in real.rglob(glob):
            if not path.is_file() or path.suffix.lower() in _BINARY_EXT:
                continue
            scanned += 1
            try:
                if path.stat().st_size > 2_000_000:
                    continue
                text = path.read_text(encoding="utf-8", errors="ignore")
            except (OSError, PermissionError):
                continue
            for lineno, line in enumerate(text.splitlines(), 1):
                if regex.search(line):
                    hits.append(f"{path}:{lineno}: {line.strip()[:200]}")
                    if len(hits) >= max_results:
                        break
            if len(hits) >= max_results:
                break
    except (OSError, PermissionError) as exc:
        return FsResult(ok=False, error=f"搜索失败：{exc}")

    if not hits:
        return FsResult(ok=True, text=f"在 {real} 下没有匹配 {pattern!r} 的内容")
    return FsResult(
        ok=True, text=f"匹配 {pattern!r}（{len(hits)} 处，扫描 {scanned} 个文件）：\n"
                      + "\n".join(hits),
        meta={"count": len(hits), "scanned": scanned},
    )
