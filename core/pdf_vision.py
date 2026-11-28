#!/usr/bin/env python3
"""扫描版 PDF 的视觉识别：渲染指定页 → 交给视觉模型 → 返回文字。

## 为什么需要它

`pdf_tool.read_pdf` 只用 pypdf 抽**文字层**。扫描版 PDF（整页是一张图）
抽不到任何文字，会明确报「可能是扫描版，需要 OCR」。

本模块补上那条路：用 **pymupdf** 把页面渲染成图，再交给**支持视觉的模型**
识别成文字。这样扫描版教材也能读，而且能认出公式、星号标记。

## 性能（本机实测，150 DPI）

| 环节 | 耗时 |
|---|---|
| 渲染 | 约 52ms/页（6 页 0.39s） |
| 视觉识别 | 6 张图一次调用约 2.9s → 折合 ~0.55s/页 |
| 命中缓存 | 0（不重复调用） |

模型选型实测：
* `deepseek-chat`   —— 支持视觉，6 图约 2.9s（**默认**）
* `deepseek-flash`  —— 支持视觉，稍慢
* `deepseek-v4-pro` —— **不支持视觉**（会答「我无法查看这张图片」）

## 设计要点

* **按页范围读**，不整本读；单次上限 `MAX_PAGES_PER_CALL` 页（控制耗时与成本）
* **一次调用带多张图**（`BATCH_SIZE`），实测多图几乎不增加耗时
* **逐页缓存**：同一页重复读不再花钱
* 模型输出解析不出页标记时，整批文本归到第一页，不丢内容
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import time
from pathlib import Path

import config

# 单次最多读多少页（防止一次调用跑太久/花太多）
MAX_PAGES_PER_CALL = 8
# 一次视觉调用最多带几张图（实测 6 张稳定；再多输出容易截断）
BATCH_SIZE = 6
# 渲染 DPI：150 对正文足够；再高只是拖慢上传
DEFAULT_DPI = 150
# 视觉模型：实测 deepseek-chat 支持视觉且最快
DEFAULT_VISION_MODEL = "deepseek-chat"

_PAGE_MARK_RE = re.compile(r"【第\s*(\d+)\s*页】")

_VISION_PROMPT = (
    "这是一本教材连续几页的扫描图。请逐页**忠实转录**页面上的全部文字。\n"
    "要求：\n"
    "1. 每页开头写【第N页】，N 用我给你的页码（不是书里印的页码）；\n"
    "2. 数学公式写成 LaTeX；\n"
    "3. 保留题号、小节编号、星号标记（★ 或 ＊）；\n"
    "4. 如果这页是目录，按原样列出章节标题和页码；\n"
    "5. 看不清的字写「（？）」，**不要猜测、不要补全**。"
)


def _make_client():
    """惰性创建 DeepSeek 客户端。没配 key 返回 None。"""
    api_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if not api_key:
        return None
    from openai import OpenAI  # noqa: PLC0415

    return OpenAI(api_key=api_key, base_url="https://api.deepseek.com")


def cache_root() -> Path:
    return Path(config.DATA_DIR) / "pdf_cache"


def _cache_key(pdf_path: Path) -> str:
    """缓存 key：路径 + 修改时间 + 大小。文件一变，缓存自动失效。"""
    st = pdf_path.stat()
    raw = f"{pdf_path.resolve()}|{int(st.st_mtime)}|{st.st_size}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _page_cache_file(pdf_path: Path, page_no: int, dpi: int) -> Path:
    return cache_root() / _cache_key(pdf_path) / f"p{page_no:04d}_{dpi}.txt"


def _read_cache(pdf_path: Path, page_no: int, dpi: int) -> str | None:
    f = _page_cache_file(pdf_path, page_no, dpi)
    if f.is_file():
        try:
            return f.read_text(encoding="utf-8")
        except OSError:
            return None
    return None


def _write_cache(pdf_path: Path, page_no: int, dpi: int, text: str) -> None:
    f = _page_cache_file(pdf_path, page_no, dpi)
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
    except OSError:
        pass


def _parse_pages(text: str, start: int, end: int) -> dict[int, str]:
    """把模型输出按【第N页】拆成 {页码: 文本}。解析失败就整批归第一页。"""
    parts = _PAGE_MARK_RE.split(text or "")
    if len(parts) < 3:
        return {start: (text or "").strip()}
    out: dict[int, str] = {}
    # split 后是 [前言, 页码, 正文, 页码, 正文, ...]
    for i in range(1, len(parts) - 1, 2):
        try:
            page_no = int(parts[i])
        except (TypeError, ValueError):
            continue
        body = parts[i + 1].strip()
        if start <= page_no <= end:
            out[page_no] = body
    return out or {start: (text or "").strip()}


def read_pages(pdf_path: str, start: int, end: int,
               dpi: int = DEFAULT_DPI,
               max_pages: int = MAX_PAGES_PER_CALL,
               model: str = DEFAULT_VISION_MODEL,
               client=None) -> dict:
    """读扫描版 PDF 的第 start~end 页（1 起、闭区间），返回逐页文字。

    返回 {ok, pages:[{page,text,cached}], error, pages_total, elapsed, ...}
    """
    started = time.time()
    try:
        path = Path(pdf_path).expanduser()
        if not path.is_file():
            return {"ok": False, "error": f"文件不存在：{pdf_path}", "pages": []}
        real = path.resolve()
    except OSError as exc:
        return {"ok": False, "error": f"路径无效：{exc}", "pages": []}

    try:
        import pymupdf  # noqa: PLC0415
    except ImportError:
        return {"ok": False, "pages": [],
                "error": "没有 pymupdf，无法渲染扫描版 PDF（pip install pymupdf）"}

    try:
        doc = pymupdf.open(str(real))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "pages": [], "error": f"打不开 PDF：{exc}"}

    try:
        total = len(doc)
        start = max(1, int(start))
        end = min(int(end), total)
        if end < start:
            return {"ok": False, "pages": [], "error": f"页码范围无效（共 {total} 页）"}
        if end - start + 1 > max_pages:
            end = start + max_pages - 1
            note = f"本次只读前 {max_pages} 页（{start}~{end}），共 {total} 页"
        else:
            note = ""

        # 1) 先看缓存
        pages: list[dict] = []
        todo: list[int] = []
        for page_no in range(start, end + 1):
            cached = _read_cache(real, page_no, dpi)
            if cached is not None:
                pages.append({"page": page_no, "text": cached, "cached": True})
            else:
                todo.append(page_no)

        # 2) 渲染 + 视觉识别（分批）
        client = client or _make_client()
        if todo and client is None:
            return {"ok": False, "pages": pages,
                    "error": "没有 DEEPSEEK_API_KEY，无法做视觉识别", "pages_total": total}

        rendered = 0
        for i in range(0, len(todo), BATCH_SIZE):
            batch = todo[i:i + BATCH_SIZE]
            urls: list[str] = []
            for page_no in batch:
                pix = doc[page_no - 1].get_pixmap(dpi=dpi)
                jpg = pix.tobytes("jpeg")
                rendered += 1
                urls.append("data:image/jpeg;base64," + base64.b64encode(jpg).decode())

            head = (f"这是第 {batch[0]}~{batch[-1]} 页（共 {len(batch)} 页）。"
                    f"请按【第N页】格式逐页转录，页码用 {batch[0]}..{batch[-1]}。")
            try:
                resp = client.chat.completions.create(
                    model=model, temperature=0.1, max_tokens=3000,
                    messages=[{"role": "user", "content":
                               [{"type": "text", "text": _VISION_PROMPT + "\n\n" + head}] +
                               [{"type": "image_url", "image_url": {"url": u}}
                                for u in urls]}],
                )
                raw = (resp.choices[0].message.content or "").strip()
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "pages": pages,
                        "error": f"视觉识别失败：{type(exc).__name__}: {exc}",
                        "pages_total": total, "cached": len(pages)}

            parsed = _parse_pages(raw, batch[0], batch[-1])
            for page_no, text in sorted(parsed.items()):
                _write_cache(real, page_no, dpi, text)
                pages.append({"page": page_no, "text": text, "cached": False})

        pages.sort(key=lambda x: x["page"])
        return {
            "ok": True,
            "pages": pages,
            "pages_total": total,
            "cached": sum(1 for p in pages if p.get("cached")),
            "rendered": rendered,
            "note": note,
            "elapsed": round(time.time() - started, 2),
            "model": model,
        }
    finally:
        try:
            doc.close()
        except Exception:  # noqa: BLE001
            pass
