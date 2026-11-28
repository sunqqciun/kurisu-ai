#!/usr/bin/env python3
"""图片处理：把用户上传的图转成适合发给视觉模型的 data URL。

为什么必须处理而不能直接转发原图：
  * **延迟**：实测一张 1.5MB 的 PNG 要 3.0 秒，压到 JPEG 后快得多
  * **格式**：统一转成 JPEG 更稳——我们实测发现 MIME 声明和实际内容不一致时，
    API 会**静默返回空正文**（不报错）。统一格式能避免这类坑
  * **隐私**：EXIF 里的 GPS、设备信息不该顺手发出去，重新编码会丢掉它们

图片 token 消耗实测**稳定在 1002**（不随尺寸线性增长），
所以压缩的收益主要在延迟和带宽，不在 token。
"""

from __future__ import annotations

import base64
import io
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, UnidentifiedImageError

# 转成 JPEG 后的最长边。再大对识别质量没有帮助，只是更慢。
MAX_SIDE = 1600

# base64 字符串的上限（约 3MB 二进制）。超过就继续压。
MAX_BASE64_CHARS = 4_000_000

# 原图允许的大小上限
MAX_SOURCE_BYTES = 25 * 1024 * 1024

JPEG_QUALITIES = (88, 80, 70, 60)


@dataclass
class PreparedImage:
    ok: bool
    data_url: str = ""
    width: int = 0
    height: int = 0
    bytes_out: int = 0
    error: str = ""


def _encode_jpeg(image: Image.Image, quality: int) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=quality, optimize=True)
    return buffer.getvalue()


def prepare(source: bytes | str | Path, max_side: int = MAX_SIDE) -> PreparedImage:
    """把一张图处理成 data URL。

    source 可以是原始字节、文件路径、或已经是 data URL 的字符串。
    """
    try:
        raw = _read_source(source)
    except (OSError, ValueError) as exc:
        return PreparedImage(ok=False, error=str(exc))

    if len(raw) > MAX_SOURCE_BYTES:
        return PreparedImage(
            ok=False,
            error=f"图片过大（{len(raw) / 1024 / 1024:.1f} MB，上限 "
                  f"{MAX_SOURCE_BYTES // 1024 // 1024} MB）",
        )

    try:
        # 先解码，顺便让 PIL 丢掉 EXIF 里可能带的位置信息
        image = Image.open(io.BytesIO(raw))
        image.load()
    except (UnidentifiedImageError, OSError) as exc:
        return PreparedImage(ok=False, error=f"无法识别的图片格式：{exc}")

    # 统一转 RGB（RGBA/P/灰度都兼容；透明背景铺白）
    if image.mode in ("RGBA", "LA", "P"):
        image = image.convert("RGBA")
        background = Image.new("RGB", image.size, (255, 255, 255))
        background.paste(image, mask=image.split()[-1])
        image = background
    elif image.mode != "RGB":
        image = image.convert("RGB")

    # 缩放
    width, height = image.size
    longest = max(width, height)
    if longest > max_side:
        scale = max_side / longest
        image = image.resize(
            (max(1, int(width * scale)), max(1, int(height * scale))),
            Image.LANCZOS,
        )

    # 逐级降质量，直到 base64 不超过上限
    payload = b""
    for quality in JPEG_QUALITIES:
        payload = _encode_jpeg(image, quality)
        if len(payload) * 4 / 3 <= MAX_BASE64_CHARS:
            break
    else:
        # 还是太大就再缩小一半重试一次
        small = image.resize(
            (max(1, image.width // 2), max(1, image.height // 2)), Image.LANCZOS
        )
        payload = _encode_jpeg(small, 70)
        image = small
        if len(payload) * 4 / 3 > MAX_BASE64_CHARS:
            return PreparedImage(
                ok=False,
                error=f"图片压缩后仍然过大（{len(payload) / 1024:.0f} KB）",
            )

    encoded = base64.b64encode(payload).decode("ascii")
    return PreparedImage(
        ok=True,
        data_url=f"data:image/jpeg;base64,{encoded}",
        width=image.width,
        height=image.height,
        bytes_out=len(payload),
    )


def _read_source(source: bytes | str | Path) -> bytes:
    if isinstance(source, (bytes, bytearray)):
        return bytes(source)

    text = str(source).strip()
    if not text:
        raise ValueError("图片来源为空")

    # 已经是 data URL：取出其中的 base64 部分
    if text.startswith("data:"):
        if "," not in text:
            raise ValueError("data URL 格式不完整")
        header, _, payload = text.partition(",")
        if ";base64" not in header:
            raise ValueError("只支持 base64 编码的 data URL")
        try:
            return base64.b64decode(payload, validate=False)
        except (ValueError, TypeError) as exc:
            raise ValueError(f"data URL 解码失败：{exc}") from exc

    path = Path(text)
    if not path.is_file():
        raise ValueError(f"文件不存在：{path}")
    return path.read_bytes()


def describe(prepared: PreparedImage) -> str:
    if not prepared.ok:
        return f"图片不可用：{prepared.error}"
    return (f"{prepared.width}x{prepared.height}，"
            f"{prepared.bytes_out / 1024:.0f} KB（已转 JPEG）")
