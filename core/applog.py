#!/usr/bin/env python3
"""牧濑红莉栖的运行日志。

为什么要单独一个模块：
  界面上原来把「工具参数原文」「错误堆栈」「记忆命中」直接写进对话气泡里，
  看起来像调试输出。这些东西该进日志，不该进对话。

设计取舍：
  * **JSONL**：一行一条，追加写，随时可以 tail，坏了也只坏一行。
  * **写用户数据目录**：打包后 Electron 会把 KURISU_DATA_DIR 指到
    `%APPDATA%\\kurisu-desktop\\data`，所以日志天然跟着走，不用改路径逻辑。
  * **自动轮转**：单文件超过 MAX_BYTES 就改名留一份，只留一份旧的。
    不轮转的话长期挂机会把磁盘写满。
  * **内存保留最近 N 条**：界面要「最近日志」时不用反复读盘。
  * **绝不记录 API Key**：脱敏是这里做的，不指望调用方记得。

日志格式（每行）：
  {"ts": 1696500000.123, "time": "10:53:20", "level": "info",
   "kind": "chat.recv", "text": "...", "extra": {...}}
"""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from pathlib import Path

MAX_BYTES = 2 * 1024 * 1024      # 单个日志文件 2 MB
KEEP_MEMORY = 500                # 内存里保留最近 500 条
TAIL_LINES = 400                 # 界面一次最多看 400 条
MAX_TEXT = 4000                  # 单条文本上限（防止把整个文件塞进去）

_lock = threading.Lock()
_memory: deque[dict] = deque(maxlen=KEEP_MEMORY)
_enabled = True
_path: Path | None = None


def configure(path: Path | str, enabled: bool = True) -> None:
    """指定日志文件位置。打包后由 desktop_server 调用。"""
    global _path, _enabled
    _path = Path(path)
    _enabled = bool(enabled)
    try:
        _path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        _path = None


def log_path() -> Path | None:
    return _path


def _redact(text: str) -> str:
    """抹掉看起来像密钥的东西。

    放在这里而不是调用方：漏一处就等于把 key 写进磁盘了，
    这种事不能靠"记得处理"。
    """
    import re

    if not text:
        return ""
    # sk-xxxx（DeepSeek / SiliconFlow 都是这个形状）
    out = re.sub(r"(sk-[A-Za-z0-9_\-]{6})[A-Za-z0-9_\-]+", r"\1…（已脱敏）", text)
    # Authorization: Bearer xxx
    out = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9_\-\.]{8,}", r"\1…（已脱敏）", out)
    # "api_key": "xxx"
    out = re.sub(r'(?i)("?(?:api[_-]?key|token|secret)"?\s*[:=]\s*"?)([^",\s}]{8,})',
                 r"\1…（已脱敏）", out)
    return out


def log(kind: str, text: str = "", level: str = "info",
        extra: dict | None = None) -> dict:
    """写一条日志。永远不抛异常——日志失败不能影响主流程。"""
    entry = {
        "ts": time.time(),
        "time": time.strftime("%H:%M:%S"),
        "date": time.strftime("%Y-%m-%d"),
        "level": level,
        "kind": kind,
        "text": _redact(str(text or ""))[:MAX_TEXT],
    }
    if extra:
        # extra 也要脱敏（先序列化再处理，省得漏掉嵌套的值）
        try:
            raw = json.dumps(extra, ensure_ascii=False, default=str)
            entry["extra"] = json.loads(_redact(raw))
        except (TypeError, ValueError):
            entry["extra"] = {"_": _redact(str(extra))[:1000]}

    with _lock:
        _memory.append(entry)
        if not (_enabled and _path):
            return entry
        try:
            _rotate_if_needed(_path)
            with _path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError:
            pass       # 磁盘满了/没权限，也不该让对话失败
    return entry


def _rotate_if_needed(path: Path) -> None:
    try:
        if path.is_file() and path.stat().st_size > MAX_BYTES:
            backup = path.with_suffix(path.suffix + ".1")
            try:
                if backup.exists():
                    backup.unlink()
                path.rename(backup)
            except OSError:
                pass
    except OSError:
        pass


# 便捷函数：省得调用方到处写 level=
#
# 注意第二个参数叫 message 而不是 text：调用方经常要传 text=... 作为
# extra 里的键，如果这里也叫 text 就会 "got multiple values for argument"。
# 踩过一次。

def info(kind: str, message: str = "", **extra) -> None:
    log(kind, message, "info", extra or None)


def warn(kind: str, message: str = "", **extra) -> None:
    log(kind, message, "warn", extra or None)


def error(kind: str, message: str = "", **extra) -> None:
    log(kind, message, "error", extra or None)


def recent(limit: int = 200, level: str = "", kind_prefix: str = "") -> list[dict]:
    """取最近的日志（先看内存，不够再读盘）。"""
    limit = max(1, min(int(limit), TAIL_LINES))
    with _lock:
        items = list(_memory)

    if len(items) < limit and _path and _path.is_file():
        items = _read_tail(_path, limit) or items

    if level:
        items = [e for e in items if e.get("level") == level]
    if kind_prefix:
        items = [e for e in items if str(e.get("kind", "")).startswith(kind_prefix)]
    return items[-limit:]


def _read_tail(path: Path, limit: int) -> list[dict]:
    """只读文件尾部若干行。不整个读进来（日志可能很大）。"""
    try:
        with path.open("rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            block = min(size, 256 * 1024)      # 最多回读 256 KB
            fh.seek(max(0, size - block))
            raw = fh.read().decode("utf-8", "replace")
    except OSError:
        return []
    lines = [ln for ln in raw.splitlines() if ln.strip()]
    out = []
    for line in lines[-limit:]:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue           # 半行（正在写）就跳过
    return out


def as_text(entries: list[dict]) -> str:
    """把日志拼成可复制的纯文本（用户要发给别人排查时用）。"""
    lines = []
    for e in entries:
        head = f"[{e.get('date', '')} {e.get('time', '')}] " \
               f"{str(e.get('level', 'info')).upper():5} {e.get('kind', '')}"
        body = str(e.get("text", "")).replace("\n", "\n    ")
        lines.append(f"{head}\n    {body}" if body else head)
        extra = e.get("extra")
        if extra:
            pretty = json.dumps(extra, ensure_ascii=False, default=str)
            if len(pretty) > 600:
                pretty = pretty[:600] + "…"
            lines.append(f"    {pretty}")
    return "\n".join(lines)


def stats() -> dict:
    size = 0
    if _path and _path.is_file():
        try:
            size = _path.stat().st_size
        except OSError:
            size = 0
    with _lock:
        count = len(_memory)
    return {
        "path": str(_path) if _path else "",
        "enabled": _enabled,
        "size": size,
        "memory": count,
    }


def clear() -> None:
    """清空日志（文件也截断）。"""
    with _lock:
        _memory.clear()
        if _path and _path.is_file():
            try:
                _path.write_text("", encoding="utf-8")
            except OSError:
                pass
