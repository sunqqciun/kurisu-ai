#!/usr/bin/env python3
"""上网工具：搜索 + 抓页。

**网络环境实测结果（本机）**：
  * 可达：example.com、baidu、bing.com、cn.bing.com、sogou、so360、
          api.github.com、pypi、zhihu、bilibili、api.deepseek.com
  * 超时：duckduckgo.com、html.duckduckgo.com、google.com、
          zh.wikipedia.org、raw.githubusercontent.com、stackoverflow(403)

所以搜索 provider 默认按「bing -> baidu -> sogou」顺序尝试，
并且支持在 .env 里填商业搜索 API（预留了 SEARCH_API_KEY / SEARCH_API_URL）。

抓页用纯 HTTP + 正文提取。所有抓下来的内容都要经过 trust.wrap 包装，
因为网页是典型的注入载体。
"""

from __future__ import annotations

import html
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

import permissions
from config import (
    AUTO_DETECT_PROXY,
    PROXY,
    SEARCH_API_KEY,
    SEARCH_API_URL,
    SEARCH_PROVIDER,
    WEB_MAX_BYTES,
    WEB_TIMEOUT,
)
from permissions import AccessRequest
from trust import Wrapped, wrap_web

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


@dataclass
class SearchHit:
    title: str
    url: str
    snippet: str = ""


@dataclass
class SearchResult:
    ok: bool
    provider: str = ""
    hits: list[SearchHit] = field(default_factory=list)
    error: str = ""

    def render(self) -> str:
        if not self.ok:
            return f"[搜索失败] {self.error}"
        if not self.hits:
            return f"（{self.provider}）没有找到结果"
        lines = [f"（来源：{self.provider}，共 {len(self.hits)} 条）"]
        for i, hit in enumerate(self.hits, 1):
            lines.append(f"{i}. {hit.title}")
            lines.append(f"   {hit.url}")
            if hit.snippet:
                lines.append(f"   {hit.snippet[:200]}")
        return "\n".join(lines)


@dataclass
class FetchResult:
    ok: bool
    url: str = ""
    title: str = ""
    text: str = ""
    status: int = 0
    error: str = ""
    truncated: bool = False
    wrapped: Wrapped | None = None

    def render(self) -> str:
        if not self.ok:
            return f"[抓取失败] {self.error}"
        head = f"（HTTP {self.status}）{self.title}\n{self.url}"
        return head + "\n\n" + self.text


# ---------------------------------------------------------------- 代理


def _system_proxy() -> str | None:
    """读 Windows 系统代理设置（Clash 之类通常写在这里）。"""
    if not AUTO_DETECT_PROXY:
        return None
    try:
        import winreg
    except ImportError:
        return None
    try:
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
        )
        enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
        server, _ = winreg.QueryValueEx(key, "ProxyServer")
        winreg.CloseKey(key)
        if enabled and server:
            return server if "://" in server else f"http://{server}"
    except (OSError, FileNotFoundError):
        return None
    return None


def _opener() -> urllib.request.OpenerDirector:
    handlers: list = []
    proxy = PROXY or _system_proxy()
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener(*handlers)


def _http_get(url: str, timeout: int = WEB_TIMEOUT,
              extra_headers: dict | None = None) -> tuple[int, str, str]:
    """返回 (status, body_text, final_url)。"""
    headers = {
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    if extra_headers:
        headers.update(extra_headers)
    request = urllib.request.Request(url, headers=headers)
    opener = _opener()
    with opener.open(request, timeout=timeout) as response:
        raw = response.read(WEB_MAX_BYTES)
        charset = response.headers.get_content_charset() or "utf-8"
        try:
            text = raw.decode(charset, errors="replace")
        except (LookupError, UnicodeDecodeError):
            text = raw.decode("utf-8", errors="replace")
        return response.status, text, response.geturl()


# ---------------------------------------------------------------- 搜索


def _parse_bing(body: str) -> list[SearchHit]:
    hits: list[SearchHit] = []
    for match in re.finditer(r'<li class="b_algo".*?</li>', body, re.S):
        block = match.group(0)
        link = re.search(
            r'<h2[^>]*>\s*<a[^>]+href="(https?://[^"]+)"[^>]*>(.*?)</a>', block, re.S
        )
        if not link:
            continue
        url = link.group(1)
        title = html.unescape(re.sub(r"<[^>]+>", "", link.group(2))).strip()
        snippet_match = re.search(r"<p[^>]*>(.*?)</p>", block, re.S)
        snippet = ""
        if snippet_match:
            snippet = html.unescape(re.sub(r"<[^>]+>", "", snippet_match.group(1))).strip()
        if title and url:
            hits.append(SearchHit(title=title, url=url, snippet=snippet))
    return hits


def _parse_baidu(body: str) -> list[SearchHit]:
    hits: list[SearchHit] = []
    blocks = re.findall(
        r'<div[^>]+class="result[^"]*"[^>]*>.*?(?=<div[^>]+class="result|</body>)',
        body, re.S,
    )
    for block in blocks:
        link = re.search(r'<h3[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
        if not link:
            continue
        url = html.unescape(link.group(1))
        title = html.unescape(re.sub(r"<[^>]+>", "", link.group(2))).strip()
        snippet_match = re.search(r'class="[^"]*c-abstract[^"]*"[^>]*>(.*?)</', block, re.S)
        snippet = ""
        if snippet_match:
            snippet = html.unescape(re.sub(r"<[^>]+>", "", snippet_match.group(1))).strip()
        if title and url.startswith("http"):
            hits.append(SearchHit(title=title, url=url, snippet=snippet))
    return hits


def _parse_sogou(body: str) -> list[SearchHit]:
    hits: list[SearchHit] = []
    for link in re.finditer(r'<h3[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', body, re.S):
        url = html.unescape(link.group(1))
        title = html.unescape(re.sub(r"<[^>]+>", "", link.group(2))).strip()
        if url.startswith("/link"):
            url = "https://www.sogou.com" + url
        if title:
            hits.append(SearchHit(title=title, url=url, snippet=""))
    return hits


_PROVIDERS = {
    "bing": ("https://cn.bing.com/search?q={q}&setlang=zh-CN", _parse_bing),
    "baidu": ("https://www.baidu.com/s?wd={q}", _parse_baidu),
    "sogou": ("https://www.sogou.com/web?query={q}", _parse_sogou),
}


def _search_api(query: str, count: int) -> SearchResult:
    """预留的商业搜索 API 通道。"""
    if not (SEARCH_API_URL and SEARCH_API_KEY):
        return SearchResult(ok=False, provider="api",
                            error="未配置 SEARCH_API_URL / SEARCH_API_KEY")
    try:
        payload = json.dumps({"q": query, "count": count}).encode()
        request = urllib.request.Request(
            SEARCH_API_URL,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {SEARCH_API_KEY}",
                "User-Agent": UA,
            },
        )
        with _opener().open(request, timeout=WEB_TIMEOUT) as response:
            data = json.loads(response.read(WEB_MAX_BYTES).decode("utf-8", "replace"))
    except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
        return SearchResult(ok=False, provider="api", error=f"搜索 API 调用失败：{exc}")

    hits: list[SearchHit] = []
    for item in (data.get("results") or data.get("data") or [])[:count]:
        if not isinstance(item, dict):
            continue
        hits.append(SearchHit(
            title=str(item.get("title", "")),
            url=str(item.get("url") or item.get("link") or ""),
            snippet=str(item.get("snippet") or item.get("description") or ""),
        ))
    return SearchResult(ok=True, provider="api", hits=[h for h in hits if h.url])


def search_web(query: str, count: int = 6, reason: str = "",
               interactive: bool = True) -> SearchResult:
    """搜索网页。会先过权限闸门。"""
    if not (query or "").strip():
        return SearchResult(ok=False, error="搜索词为空")

    request = AccessRequest(
        action="search", target=f"搜索：{query}", reason=reason,
        detail={"provider": SEARCH_PROVIDER},
    )
    decision = permissions.GATE.request(request, interactive=interactive)
    if not decision.granted:
        return SearchResult(ok=False, error=f"未获授权：{decision.note}")

    order = [SEARCH_PROVIDER] if SEARCH_PROVIDER != "auto" else ["bing", "baidu", "sogou"]
    if SEARCH_PROVIDER == "api" or (
        SEARCH_API_KEY and SEARCH_API_URL and SEARCH_PROVIDER == "auto"
    ):
        api_result = _search_api(query, count)
        if api_result.ok:
            return api_result
        if SEARCH_PROVIDER == "api":
            return api_result

    errors: list[str] = []
    for name in order:
        if name not in _PROVIDERS:
            continue
        template, parser = _PROVIDERS[name]
        url = template.format(q=urllib.parse.quote(query))
        try:
            status, body, _ = _http_get(url)
        except urllib.error.HTTPError as exc:
            errors.append(f"{name}: HTTP {exc.code}")
            continue
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            errors.append(f"{name}: {type(exc).__name__}")
            continue
        hits = parser(body)
        if hits:
            return SearchResult(ok=True, provider=name, hits=hits[:count])
        errors.append(f"{name}: 解析出 0 条")

    return SearchResult(
        ok=False,
        error=(
            "所有搜索源都不通或没解析出结果 -> " + "；".join(errors)
            + "\n（本机位于受限网络，DuckDuckGo/Google 不可达。"
            "如配置了代理，可在 .env 设 KURISU_PROXY=http://127.0.0.1:7890；"
            "或配置 KURISU_SEARCH_API_KEY / KURISU_SEARCH_API_URL 使用商业搜索 API。）"
        ),
    )


# ---------------------------------------------------------------- 抓页


def _extract_text(body: str) -> tuple[str, str]:
    """抽取标题和正文。返回 (title, text)。"""
    title_match = re.search(r"<title[^>]*>(.*?)</title>", body, re.S | re.I)
    title = ""
    if title_match:
        title = html.unescape(re.sub(r"<[^>]+>", "", title_match.group(1))).strip()

    text = body
    for pattern in (
        r"<script[^>]*>.*?</script>",
        r"<style[^>]*>.*?</style>",
        r"<noscript[^>]*>.*?</noscript>",
        r"<svg[^>]*>.*?</svg>",
        r"<!--.*?-->",
        r"<nav[^>]*>.*?</nav>",
        r"<footer[^>]*>.*?</footer>",
        r"<header[^>]*>.*?</header>",
        r"<aside[^>]*>.*?</aside>",
    ):
        text = re.sub(pattern, " ", text, flags=re.S | re.I)

    main = re.search(r"<(main|article)[^>]*>(.*?)</\1>", text, re.S | re.I)
    if main and len(main.group(2)) > 400:
        text = main.group(2)

    text = re.sub(r"<(br|/p|/div|/li|/h[1-6])[^>]*>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"[ \t\u00a0]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text)
    lines = [line.strip() for line in text.splitlines()]
    text = "\n".join(line for line in lines if line)
    return title, text.strip()


def fetch_url(url: str, reason: str = "", max_chars: int = 12000,
              interactive: bool = True) -> FetchResult:
    """抓取网页并抽取正文。内容会被 trust 层包装。"""
    if not url or not url.strip():
        return FetchResult(ok=False, error="URL 为空")

    request = AccessRequest(action="fetch", target=url.strip(), reason=reason)
    decision = permissions.GATE.request(request, interactive=interactive)
    if not decision.granted:
        return FetchResult(ok=False, url=url, error=f"未获授权：{decision.note}")

    try:
        status, body, final_url = _http_get(url.strip())
    except urllib.error.HTTPError as exc:
        return FetchResult(ok=False, url=url, error=f"HTTP {exc.code} {exc.reason}")
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        return FetchResult(
            ok=False, url=url,
            error=(
                f"{type(exc).__name__}: {exc}\n"
                "（本机网络受限；如需访问境外站点，请配置 KURISU_PROXY）"
            ),
        )

    if "html" not in body[:2000].lower() and "<" not in body[:500]:
        text, truncated = body[:max_chars], len(body) > max_chars
        wrapped = wrap_web(final_url, text)
        return FetchResult(
            ok=True, url=final_url, title="(纯文本)", text=wrapped.text,
            status=status, truncated=truncated, wrapped=wrapped,
        )

    title, text = _extract_text(body)
    truncated = len(text) > max_chars
    text = text[:max_chars]
    wrapped = wrap_web(final_url, text)

    return FetchResult(
        ok=True, url=final_url, title=title, text=wrapped.text,
        status=status, truncated=truncated, wrapped=wrapped,
    )


def network_status() -> str:
    """快速报告网络与代理状态，方便排查。"""
    proxy = PROXY or _system_proxy()
    lines = [
        f"代理：{proxy or '（未配置，直连）'}",
        f"搜索 provider：{SEARCH_PROVIDER}",
        f"商业搜索 API：{'已配置' if SEARCH_API_KEY and SEARCH_API_URL else '未配置'}",
    ]
    probes = [("cn.bing.com", "https://cn.bing.com"), ("baidu", "https://www.baidu.com")]
    for name, url in probes:
        try:
            _http_get(url, timeout=10)
            lines.append(f"  {name}: 可达")
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            lines.append(f"  {name}: 不可达（{type(exc).__name__}）")
    return "\n".join(lines)
