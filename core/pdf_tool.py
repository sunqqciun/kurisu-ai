#!/usr/bin/env python3
"""PDF 读取：把 PDF 的文字层抽出来，交给模型看。

## 为什么单独一个工具

`read_file` 读的是纯文本；PDF 是二进制，硬读会得到乱码。
但作业题/讲义经常是 PDF，所以单独做一个「抽文字」的入口。

## 边界（必须如实告诉用户）

- **只支持文字型 PDF**。扫描件/拍照转的 PDF 没有文字层，这里会明确报
  「可能是扫描版」，**不会假装读到了内容**。
- 不渲染图片、不做 OCR；需要 OCR 得另装工具。
- 页数/字符数有上限，超了标记 truncated。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import fs_tool

MAX_PAGES = 60
MAX_CHARS = 120_000
MAX_BYTES = 80 * 1024 * 1024


@dataclass
class PdfResult:
    ok: bool
    text: str = ""
    error: str = ""
    path: str = ""
    pages: int = 0
    truncated: bool = False

    def render(self) -> str:
        if not self.ok:
            return f"[PDF 读取失败] {self.error}"
        note = "（内容已截断）" if self.truncated else ""
        return self.text + note


def read_pdf(path: str, reason: str = "",
             max_pages: int = MAX_PAGES,
             max_chars: int = MAX_CHARS) -> PdfResult:
    """抽取 PDF 文字层。权限走和 read_file 同一道闸门。"""
    try:
        target = fs_tool._resolve(path)
    except (OSError, RuntimeError) as exc:
        return PdfResult(ok=False, error=f"路径非法：{exc}")

    granted, note = fs_tool._gate("read", target, reason)
    if not granted:
        return PdfResult(ok=False, path=str(target), error=f"未获授权：{note}")

    try:
        real = target.resolve()
    except (OSError, RuntimeError) as exc:
        return PdfResult(ok=False, error=f"无法解析路径：{exc}")

    if not real.exists():
        return PdfResult(ok=False, path=str(real), error="路径不存在")
    if real.is_dir():
        return PdfResult(ok=False, path=str(real), error="这是一个目录，用 list_dir")
    if real.suffix.lower() != ".pdf":
        return PdfResult(ok=False, path=str(real),
                         error=f"不是 PDF 文件（{real.suffix or '无扩展名'}）")
    if real.stat().st_size > MAX_BYTES:
        return PdfResult(ok=False, path=str(real),
                         error=f"文件太大（{real.stat().st_size / 1024 / 1024:.0f} MB）")

    try:
        from pypdf import PdfReader
    except ImportError:
        return PdfResult(ok=False, path=str(real),
                         error="缺少 pypdf（pip install pypdf）")

    try:
        reader = PdfReader(str(real))
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception:  # noqa: BLE001
                return PdfResult(ok=False, path=str(real),
                                 error="PDF 有密码，读不了")
        total = len(reader.pages)
        parts: list[str] = []
        used = 0
        truncated = False
        for index, page in enumerate(reader.pages[:max_pages], 1):
            try:
                page_text = page.extract_text() or ""
            except Exception:  # noqa: BLE001
                page_text = ""
            if not page_text.strip():
                continue
            block = f"\n--- 第 {index} 页 ---\n{page_text.strip()}\n"
            if used + len(block) > max_chars:
                parts.append(block[: max(0, max_chars - used)])
                truncated = True
                break
            parts.append(block)
            used += len(block)
        if total > max_pages:
            truncated = True
    except Exception as exc:  # noqa: BLE001
        return PdfResult(ok=False, path=str(real),
                         error=f"PDF 解析失败：{type(exc).__name__}: {exc}")

    text = "".join(parts).strip()
    if not text:
        return PdfResult(
            ok=False, path=str(real), pages=total,
            error="这个 PDF 没有可抽取的文字层（扫描版/图片型）。"
                  "请改用 read_pdf_pages 工具，指定页范围读取"
                  "（它会把页面渲染成图再交给视觉模型识别）。",
        )
    return PdfResult(ok=True, text=text, path=str(real), pages=total,
                     truncated=truncated)
