#!/usr/bin/env python3
"""read_document 工具：解析 Word(.docx) / PowerPoint(.pptx) 的文字内容。

## 为什么单独一个工具

`read_file` 只读纯文本。`.docx` / `.pptx` 是二进制 zip 包，直接当文本读会得到乱码。
这里用 `python-docx` / `python-pptx` 直接解析出文字，数学题里的公式符号以文本形式
尽力保留（复杂公式/图片里的公式不在文本层，仍需看原图）。

## 支持

* `.docx` —— 段落 + 表格文字
* `.pptx` —— 每页的形状文字
* 其它扩展名 —— 明确报错，不猜
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

MAX_TEXT = 60_000   # 单次返回字符上限，防止超大文档撑爆上下文


@dataclass
class DocumentResult:
    ok: bool
    path: str = ""
    text: str = ""
    error: str = ""

    def render(self) -> str:
        if not self.ok:
            return f"[读取文档失败] {self.error}"
        return self.text


def _read_docx(path: Path) -> str:
    import docx  # noqa: PLC0415  惰性导入，只有真的读 docx 才加载

    doc = docx.Document(str(path))
    parts: list[str] = []
    for para in doc.paragraphs:
        if para.text.strip():
            parts.append(para.text)
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells]
            parts.append(" | ".join(cells))
    return "\n".join(parts)


def _read_pptx(path: Path) -> str:
    from pptx import Presentation  # noqa: PLC0415

    prs = Presentation(str(path))
    parts: list[str] = []
    for i, slide in enumerate(prs.slides, 1):
        parts.append(f"--- 第 {i} 页 ---")
        for shape in slide.shapes:
            if not shape.has_text_frame:
                continue
            for para in shape.text_frame.paragraphs:
                text = "".join(run.text for run in para.runs)
                if text.strip():
                    parts.append(text)
    return "\n".join(parts)


def read_document(path: str, reason: str = "") -> DocumentResult:
    """读一个 .docx 或 .pptx，返回文字内容。"""
    try:
        real = Path(path).expanduser().resolve()
    except OSError as exc:
        return DocumentResult(ok=False, path=path, error=f"路径无效：{exc}")

    if not real.is_file():
        return DocumentResult(ok=False, path=path, error=f"文件不存在：{path}")

    suffix = real.suffix.lower()
    try:
        if suffix == ".docx":
            text = _read_docx(real)
        elif suffix == ".pptx":
            text = _read_pptx(real)
        else:
            return DocumentResult(
                ok=False, path=str(real),
                error=f"read_document 只支持 .docx / .pptx，这个文件是 {suffix}。"
                      f"纯文本请用 read_file，PDF 请用 read_pdf / read_pdf_pages。")
    except Exception as exc:  # noqa: BLE001
        return DocumentResult(ok=False, path=str(real),
                              error=f"解析失败：{type(exc).__name__}: {exc}")

    text = text.strip()
    if not text:
        return DocumentResult(
            ok=False, path=str(real),
            error="文档解析出来是空的（可能是纯图片版，没有文字层；"
                  "请截图发给我看，或复制文字贴过来）")
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT] + "\n…（内容过长已截断）"
    return DocumentResult(ok=True, path=str(real), text=text)
