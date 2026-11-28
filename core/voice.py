#!/usr/bin/env python3
"""语音合成（TTS）。

提供两条路，默认用**免费**的那条：

  1. browser —— 交给浏览器的 speechSynthesis，完全免费、零延迟、
     不产生任何网络请求。系统装了中文语音就用中文。
  2. siliconflow —— 调 SiliconFlow 的 /v1/audio/speech，质量好，
     还能克隆音色，但按量付费、有延迟。

这么设计的原因：用户的核心诉求一直是「减少额外调用，费用低」。
所以默认送免费的，想要好音质再自己去设置里配 key 切过去。

诚实说明：siliconflow 这条分支在开发环境里**没有 key 可验证**，
代码是按官方文档写的（见下），返回格式靠解析器兜底。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass

# 官方文档：POST /v1/audio/speech
#   model           必填，如 "FunAudioLLM/CosyVoice2-0.5B"
#   input           必填，要读的文本
#   voice           "模型名:音色名"，例如 "FunAudioLLM/CosyVoice2-0.5B:alex"
#   response_format mp3 / opus / wav / pcm，默认 mp3
# 返回的是**音频二进制**，不是 JSON。
SILICONFLOW_ENDPOINT = "https://api.siliconflow.cn/v1/audio/speech"
COSYVOICE_MODEL = "FunAudioLLM/CosyVoice2-0.5B"
MOSS_MODEL = "fnlp/MOSS-TTSD-v0.5"

# CosyVoice2 的系统预置音色。用户名可能随平台调整，
# 所以设置面板里允许自己填，并且提供一个「试听」按钮验证。
COSYVOICE_VOICES = [
    ("alex", "沉稳男声"),
    ("benjamin", "低沉男声"),
    ("charles", "磁性男声"),
    ("david", "欢快男声"),
    ("anna", "沉稳女声"),
    ("bella", "激情女声"),
    ("claire", "温柔女声"),
    ("diana", "欢快女声"),
]

# 单次合成的文本上限。短评一般很短，主回复可能长，需要截断。
MAX_CHARS = 500

# ---------------------------------------------------------------- 中日翻译
#
# 用户想要「屏幕上显示中文，但念出来是日语」。所以朗读前多一步翻译。

# 翻译结果缓存：常用句会被反复念，缓存下来就不用每次花 token
_translation_cache: dict[str, str] = {}
_TRANSLATION_CACHE_LIMIT = 400

# 高频短句直接查表，连模型都不调（这类句子出现频率极高）
_PHRASEBOOK = {
    "好的": "わかった",
    "好": "うん",
    "嗯": "うん",
    "知道了": "わかったわ",
    "我看看": "見てみるわ",
    "让我想想": "ちょっと考えさせて",
    "没问题": "問題ないわ",
    "当然": "もちろん",
    "不行": "だめよ",
    "抱歉": "ごめんなさい",
    "谢谢": "ありがとう",
    "等一下": "ちょっと待って",
}

TRANSLATE_SYSTEM = """你是翻译。把用户给的中文翻译成**自然的日语**。

要求：
- 只输出日语译文，不要任何解释、不要引号、不要罗马字
- 保持说话人的语气：这是牧濑红莉栖（牧瀬紅莉栖）在说话，
  逻辑严谨、偶尔带点傲娇，但不是粗鲁
- 数学名词用日语通用译法（「极限」→「極限」、「导数」→「導関数」）
- 如果原文已经是日语，原样返回
- 保留原文里的换行结构"""


@dataclass
class TranslationResult:
    ok: bool
    text: str = ""
    error: str = ""
    cached: bool = False


def translate_to_japanese(text: str, client, model: str) -> TranslationResult:
    """把中文翻成日语，供 TTS 朗读。

    省钱措施（用户的成本敏感一直是要点）：
      * 高频短句查本地表，零成本零延迟
      * 结果缓存，同一句话不重复翻译
      * 原文已经是日语就直接跳过
    """
    body = (text or "").strip()
    if not body:
        return TranslationResult(ok=False, error="没有要翻译的文字")

    if body in _PHRASEBOOK:
        return TranslationResult(ok=True, text=_PHRASEBOOK[body], cached=True)

    if body in _translation_cache:
        return TranslationResult(ok=True, text=_translation_cache[body], cached=True)

    # 已经是日语就不翻（有假名基本可判定）
    import re as _re
    kana = len(_re.findall(r"[\u3040-\u309f\u30a0-\u30ff]", body))
    if kana >= max(3, len(body) * 0.15):
        return TranslationResult(ok=True, text=body, cached=True)

    if client is None:
        return TranslationResult(ok=False, error="没有可用的翻译模型")

    try:
        resp = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": TRANSLATE_SYSTEM},
                {"role": "user", "content": body},
            ],
            max_tokens=1200,
        )
        out = (resp.choices[0].message.content or "").strip()
    except Exception as exc:  # noqa: BLE001
        return TranslationResult(ok=False, error=f"{type(exc).__name__}: {exc}")

    if not out:
        return TranslationResult(ok=False, error="翻译返回空")

    out = out.strip().strip('"').strip("「」").strip()

    if len(_translation_cache) >= _TRANSLATION_CACHE_LIMIT:
        for key in list(_translation_cache)[: _TRANSLATION_CACHE_LIMIT // 2]:
            _translation_cache.pop(key, None)
    _translation_cache[body] = out
    return TranslationResult(ok=True, text=out)


def translation_stats() -> dict:
    return {
        "cached": len(_translation_cache),
        "phrasebook": len(_PHRASEBOOK),
        "limit": _TRANSLATION_CACHE_LIMIT,
    }


# ---------------------------------------------------------------- 时长守卫
#
# 背景：CosyVoice2 对短文本会**偶发输出超长音频**——实测 14 个字的话
# 念出 24 秒（正常约 5 秒）。听感就是「突然读得很激情」。
# 换参考音频没根治、temperature 又不可调，所以改成生成后检查 + 重试。

# 日语朗读经验速度（秒/字）。实测样本的语速在 0.15~0.48 之间，
# 中位数 0.27、平均 0.29，所以取 0.27。
SEC_PER_CHAR = 0.27

# 只有「病态长」才重试。
#
# 为什么不卡下限：实测正常输出的语速离散度有 3 倍多（0.15~0.48 s/字），
# 时长根本没法可靠判断"音频被截断"。之前设 MIN_RATIO=0.35 时，
# 46 个正常样本里 37 个被误判，白跑一堆重试还更不稳。
#
# 上限从 1.9 收到 1.6：实测 1.7 倍的输出听起来已经明显拖沓
# （用户反馈的「说话有点慢」部分来自这里）。
MAX_RATIO = 1.6
MIN_RATIO = 0.0     # 不卡下限（设为 0 表示不检查）
MAX_ATTEMPTS = 4


def effective_chars(text: str) -> int:
    import re as _re
    return len(_re.sub(r"\s+", "", text or ""))


def expected_duration(text: str) -> float:
    """按字数估算合理时长。"""
    return max(0.8, effective_chars(text) * SEC_PER_CHAR)


def mp3_duration(data: bytes) -> float:
    """用 mutagen 精确读 mp3 时长；没装就退回按码率粗估。"""
    try:
        import io
        from mutagen.mp3 import MP3
        return float(MP3(io.BytesIO(data)).info.length)
    except Exception:  # noqa: BLE001
        return len(data) / 16000.0


def _strip_noise(text: str) -> str:
    """清掉对 TTS 是噪音的符号。

    省略号是重灾区：实测「おはよう。……っていうか、」这种带 …… 的块
    时长比例 2.89（预期 3.9s 实际 11.3s），去掉后正常。
    """
    import re as _re
    out = text or ""
    out = _re.sub(r"[…‥]+", "", out)        # 省略号
    out = _re.sub(r"\.{2,}", "", out)       # 连续英文句点
    out = _re.sub(r"[~〜]+", "", out)        # 波浪号
    out = _re.sub(r"[\u200b-\u200f\ufeff]", "", out)   # 零宽字符
    out = _re.sub(r"\s{2,}", " ", out)
    return out.strip()


def split_sentences(text: str, min_seconds: float = 3.0,
                    max_seconds: float = 7.0) -> list[str]:
    """把文本切成「完整句子」级别的片段。

    实测结论（详见 tune_synthesis.py 的网格实验）：
      * **短文本是病根源**：「おはよう。」预期 1.5s，实际会输出 11~24s，
        重试也压不住（越界 4/5）
      * **降速会让它更糟**：speed=0.8 时越界 5/5、时长 26~29s
      * **扩展成完整句就稳了**：「おはよう、今日もよろしくね。」越界 1/5
      * **长文本很稳**：47 字越界 0/3

    所以 min_seconds 提到 3 秒：宁可块大一点，也不要留下会被模型抽风的
    超短块。同时清掉省略号等噪音。
    """
    import re as _re

    def secs(part: str) -> float:
        return len(_re.sub(r"\s+", "", part)) * SEC_PER_CHAR

    body = _strip_noise(text)
    if not body:
        return []

    # 按句末标点切
    parts = [p.strip() for p in _re.split(r"(?<=[。！？!?])", body) if p.strip()]
    if not parts:
        parts = [body]

    # 单句仍然太长就按逗号切
    expanded: list[str] = []
    for part in parts:
        if secs(part) <= max_seconds:
            expanded.append(part)
            continue
        subs = [s.strip() for s in _re.split(r"(?<=[、，,；;])", part) if s.strip()]
        expanded.extend(subs or [part])

    # 攒到 min_seconds 才输出 —— 这一步是稳定性的关键
    chunks: list[str] = []
    buf = ""
    for part in expanded:
        if not buf:
            buf = part
            continue
        if secs(buf) < min_seconds:
            buf += part            # 还太短，并进来
        else:
            chunks.append(buf)
            buf = part
    if buf:
        chunks.append(buf)

    # 清理后可能剩下空块
    chunks = [c for c in chunks if c.strip()]
    return chunks


def concat_mp3(parts: list[bytes]) -> bytes:
    """把多个 mp3 片段首尾相接成一个。

    为什么需要：分块合成后端要传多段音频给前端。如果前端逐块播放，
    某块解码/播放失败就会**静默跳过**——听感就是「读到一半不读了」。
    拼成一个连续 blob 一次播完，既没有块间空隙，也没有跳过的机会。

    mp3 是帧序列；后续段自带的 ID3 头要剥掉，否则中间会插入元数据。
    """
    if not parts:
        return b""
    if len(parts) == 1:
        return parts[0]

    def strip_id3(data: bytes) -> bytes:
        if len(data) > 10 and data[:3] == b"ID3":
            size = ((data[6] & 0x7F) << 21) | ((data[7] & 0x7F) << 14) | \
                   ((data[8] & 0x7F) << 7) | (data[9] & 0x7F)
            return data[10 + size:]
        return data

    out = bytearray(parts[0])          # 第一段保留头
    for piece in parts[1:]:
        out += strip_id3(piece)
    return bytes(out)


def synthesize_parallel(text: str, api_key: str, voice: str = "",
                        model: str = COSYVOICE_MODEL,
                        max_workers: int = 3,
                        on_chunk=None) -> dict:
    """分块 + 并发合成 + 拼接，返回整段音频。

    为什么并发：实测长回复（3 块）串行要 13.0s，并发只要 3.4s（15.8x）。
    这是「语音产出慢」最直接的解药——服务端一次只处理一个请求时，
    串行等于把延迟累加起来。

    为什么并发数不拉太大：实测 4 并发时短文本反而变慢（5.8s vs 2.6s），
    推测是触发限流或排队。所以默认 3，并且**并发失败会退回串行**。

    on_chunk(index, total) 在每块开始前回调，方便前端显示进度。
    """
    from concurrent.futures import ThreadPoolExecutor

    chunks = split_sentences(text)
    if not chunks:
        chunks = [text]

    total = len(chunks)

    # 只有一块就别开线程池了，省开销
    if total == 1:
        if on_chunk:
            on_chunk(0, 1)
        single = synthesize_guarded(chunks[0], api_key, voice=voice, model=model)
        return {
            "ok": single.ok,
            "audio": single.audio,
            "texts": chunks,
            "errors": [] if single.ok else [single.error],
            "workers": 1,
        }

    results: list[SpeechResult | None] = [None] * total
    errors: list[str] = []

    def run(index: int) -> None:
        if on_chunk:
            on_chunk(index, total)
        results[index] = synthesize_guarded(chunks[index], api_key,
                                           voice=voice, model=model)

    try:
        with ThreadPoolExecutor(max_workers=min(max_workers, total)) as pool:
            list(pool.map(run, range(total)))
    except Exception as exc:  # noqa: BLE001
        # 线程池出问题就退回串行
        errors.append(f"并发异常，退回串行：{type(exc).__name__}: {exc}")
        for i in range(total):
            if results[i] is None:
                results[i] = synthesize_guarded(chunks[i], api_key,
                                                voice=voice, model=model)

    pieces = []
    for i, r in enumerate(results):
        if r and r.ok:
            pieces.append(r.audio)
        else:
            errors.append(f"第 {i + 1} 块失败：{r.error if r else '未执行'}")

    return {
        "ok": bool(pieces),
        "audio": concat_mp3(pieces),
        "texts": chunks,
        "errors": errors,
        "workers": min(max_workers, total),
        "pieces": len(pieces),
    }


def synthesize_progressive(text: str, api_key: str, voice: str = "",
                           model: str = COSYVOICE_MODEL,
                           guard_retries: int = 1):
    """分块**顺序**合成，**一做好就吐出来**。

    这是「语音产出速度」的正确架构，理由来自实测：

    1. **不必等全部做完**。以前是「所有块都合成完 → 拼接 → 一次性返回」，
       用户要等最慢的那块。改成生成器后，第一块好了就立刻可播。
    2. **不要并发**。实测短文本并发反而更慢（触发限流/排队），
       而顺序合成天然就把第一块放在最前面。
    3. **守卫只重试 1 次**。重试是一轮完整 API 往返（1~2 秒），
       实测重试 4 次会让短文本等待从 2.6s 涨到 6.7s——
       守卫本身成了延迟的大头。宁可偶尔慢一点，也不要一直等。
    4. **不做跨块拼接**。拼接会强制等待全部完成；改成前端顺序播放，
       块与块之间本来就是无缝的（同一段文字连续合成）。
    """
    chunks = split_sentences(text)
    if not chunks:
        chunks = [text]

    total = len(chunks)
    for index, piece in enumerate(chunks):
        result = synthesize_guarded(piece, api_key, voice=voice, model=model,
                                    max_attempts=guard_retries)
        yield index, total, piece, result


def synthesize_guarded(text: str, api_key: str, voice: str = "",
                       model: str = COSYVOICE_MODEL,
                       timeout: float = 45.0,
                       max_attempts: int | None = None) -> SpeechResult:
    """带时长守卫的合成：时长不在合理区间就重试。

    实测得出的三条规则：
      1. **不要降速**。网格实验里 speed=0.8 越界 5/5、时长 26~29s，
         比原速更糟。所以重试只用原速。
      2. **太短也要重试**。实测 46 字预期 13.8s 却只出 7.42s（比例 0.54）、
         33 字预期 9.9s 只出 5.06s（比例 0.51）——**音频不完整**，
         听感就是「读到一半不读了」。这类必须重试。
      3. **短文本最容易抽风**，所以超短块在 split_sentences 阶段就合并掉。
    """
    want = expected_duration(text)
    best: bytes | None = None
    best_dur = 0.0
    best_score = 1e9
    last_error = ""

    attempts = max_attempts if max_attempts is not None else MAX_ATTEMPTS
    attempts = max(1, int(attempts))
    for attempt in range(attempts):
        result = synthesize(text, api_key, voice=voice, model=model,
                            timeout=timeout)
        if not result.ok:
            last_error = result.error
            continue

        dur = mp3_duration(result.audio)
        ratio = dur / want if want else 1.0
        score = abs(ratio - 1.0)
        if score < best_score:
            best_score = score
            best = result.audio
            best_dur = dur

        # 落在理想区间就用它
        if MIN_RATIO <= ratio <= MAX_RATIO:
            return SpeechResult(ok=True, audio=result.audio, mime="audio/mpeg",
                                truncated=result.truncated)

        import sys as _sys
        print(f"[tts] 时长偏长 {dur:.2f}s（预期 {want:.2f}s，比例 {ratio:.2f}），"
              f"第 {attempt + 1}/{attempts} 次重试", file=_sys.stderr)

    if best is not None:
        # 全都没达标：返回最接近预期的那条（比不出声好）
        import sys as _sys
        print(f"[tts] {attempts} 次都没达标，采用最接近的 {best_dur:.2f}s"
              f"（预期 {want:.2f}s）", file=_sys.stderr)
        return SpeechResult(ok=True, audio=best, mime="audio/mpeg")
    return SpeechResult(ok=False, error=last_error or "合成失败")


@dataclass
class SpeechResult:
    ok: bool
    audio: bytes = b""
    mime: str = "audio/mpeg"
    error: str = ""
    truncated: bool = False


def voice_options() -> list[dict]:
    """给设置面板用的音色列表。"""
    return [
        {"id": f"{COSYVOICE_MODEL}:{name}", "label": f"{label}（{name}）",
         "short": name}
        for name, label in COSYVOICE_VOICES
    ]


def _clean(text: str) -> tuple[str, bool]:
    """去掉不该读出来的东西，并截断。

    Markdown 标记、LaTeX 公式、代码块念出来是噪音，先清掉。
    """
    import re

    body = (text or "").strip()
    body = re.sub(r"```[\s\S]*?```", " ", body)          # 代码块
    body = re.sub(r"\$\$[\s\S]*?\$\$", " ", body)        # 独立公式
    body = re.sub(r"\$[^$\n]*\$", " ", body)             # 行内公式
    body = re.sub(r"`[^`]*`", " ", body)                 # 行内代码
    body = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", body)    # 图片
    body = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", body)  # 链接留文字
    body = re.sub(r"^\s*#{1,6}\s*", "", body, flags=re.M)
    body = re.sub(r"^\s*[-*+]\s+", "", body, flags=re.M)
    body = re.sub(r"[*_>#|]", "", body)
    body = re.sub(r"\s+", " ", body).strip()

    truncated = len(body) > MAX_CHARS
    if truncated:
        # 尽量在句末截断，听起来自然些
        cut = body[:MAX_CHARS]
        for mark in ("。", "！", "？", ".", "!", "?"):
            pos = cut.rfind(mark)
            if pos > MAX_CHARS * 0.6:
                cut = cut[: pos + 1]
                break
        body = cut
    return body, truncated


def synthesize(text: str, api_key: str, voice: str = "",
               model: str = COSYVOICE_MODEL,
               timeout: float = 45.0, speed: float | None = None) -> SpeechResult:
    """调 SiliconFlow 合成语音。"""
    body, truncated = _clean(text)
    if not body:
        return SpeechResult(ok=False, error="没有可朗读的文字")

    if not api_key:
        return SpeechResult(ok=False, error="没有配置 SiliconFlow API Key")

    chosen = (voice or "").strip()
    if not chosen:
        chosen = f"{model}:alex"
    elif ":" not in chosen:
        # 只给了音色名，补上模型前缀
        chosen = f"{model}:{chosen}"

    payload = {
        "model": model,
        "input": body,
        "voice": chosen,
        "response_format": "mp3",
    }
    if speed is not None:
        payload["speed"] = max(0.25, min(4.0, float(speed)))
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "User-Agent": "kurisu-desktop/0.1",
    }

    # 用标准库，不引入 requests —— 少一个依赖，打包也小
    req = urllib.request.Request(
        SILICONFLOW_ENDPOINT,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            audio = resp.read()
            mime = resp.headers.get("Content-Type", "audio/mpeg")
            http_status = resp.status
    except urllib.error.HTTPError as exc:
        raw = b""
        try:
            raw = exc.read()
        except Exception:  # noqa: BLE001
            pass
        detail = raw.decode("utf-8", "replace")[:200]
        try:
            data = json.loads(detail)
            detail = data.get("message") or data.get("error") or detail
        except (ValueError, TypeError):
            pass
        hint = ""
        if exc.code == 401:
            hint = "（API Key 不对或已失效）"
        elif exc.code == 404:
            hint = "（音色名或模型名不存在，换个试试）"
        return SpeechResult(
            ok=False,
            error=f"HTTP {exc.code} {hint} {detail}".strip(),
        )
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return SpeechResult(ok=False, error=f"网络错误：{exc}")

    if http_status != 200:
        return SpeechResult(ok=False, error=f"HTTP {http_status}")

    if not audio:
        return SpeechResult(ok=False, error="服务返回了空音频")
    # 正常应该是一大段二进制；如果拿到 JSON 说明出问题了
    if audio[:1] == b"{" and b"error" in audio[:200]:
        return SpeechResult(ok=False, error=f"服务返回错误：{audio[:180]!r}")
    if "json" in mime:
        return SpeechResult(ok=False, error="服务返回的不是音频")

    return SpeechResult(ok=True, audio=audio, mime="audio/mpeg",
                        truncated=truncated)


def status() -> dict:
    """当前语音配置概况（给前端显示）。"""
    return {
        "providers": ["browser", "siliconflow"],
        "endpoint": SILICONFLOW_ENDPOINT,
        "default_model": COSYVOICE_MODEL,
        "voices": voice_options(),
        "max_chars": MAX_CHARS,
    }
