# solver-cf · app/replay.py · Python 3.14
"""Cookie replay and egress checks with curl_cffi.

cf_clearance is bound to (client IP, User-Agent). Replay therefore needs the
same UA the browser reported and the same egress IP — a proxy solve must be
replayed through that proxy.
"""

from __future__ import annotations

import json
import re
from typing import Any

from curl_cffi import requests as cffi

from .config import settings
from .worker_client import worker

# Ordered by descending realism; the first one that imports wins.
IMPERSONATIONS = [
    "chrome136", "chrome133a", "chrome131", "chrome124", "chrome120",
    "chrome116", "chrome110", "safari18_0", "safari17_0", "firefox135",
]


def _impersonate() -> str:
    return settings.impersonate if getattr(settings, "impersonate", None) else "chrome136"


def cookie_header_from(value: str | list[dict[str, Any]]) -> str:
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("# Netscape") or "\t" in text:
            pairs = []
            for line in text.splitlines():
                if not line or line.startswith("#"):
                    continue
                parts = line.split("\t")
                if len(parts) >= 7:
                    pairs.append(f"{parts[5]}={parts[6]}")
            return "; ".join(pairs)
        return text
    return "; ".join(f"{c['name']}={c['value']}" for c in value if "name" in c)


def replay(url: str, cookies: str | list[dict], user_agent: str | None, proxy: str | None, timeout_s: int) -> dict:
    header = cookie_header_from(cookies)
    headers = {
        "Cookie": header,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Upgrade-Insecure-Requests": "1",
    }
    if user_agent:
        headers["User-Agent"] = user_agent
    proxies = {"http": proxy, "https": proxy} if proxy else None

    with cffi.Session(impersonate=_impersonate()) as session:
        resp = session.get(
            url,
            headers=headers,
            proxies=proxies,
            timeout=timeout_s,
            allow_redirects=True,
        )
        body = resp.text or ""
        mitigated = resp.headers.get("cf-mitigated", "")
        return {
            "ok": resp.status_code < 400 and mitigated != "challenge",
            "status": resp.status_code,
            "cf_mitigated": mitigated or None,
            "cf_ray": resp.headers.get("cf-ray"),
            "final_url": str(resp.url),
            "bytes": len(body),
            "challenged": mitigated == "challenge" or "Just a moment" in body[:4000],
            "title": _title(body),
            "impersonate": _impersonate(),
        }


def _title(html: str) -> str:
    start = html.find("<title")
    if start < 0:
        return ""
    end = html.find("</title>", start)
    raw = html[start:end if end > 0 else start + 200]
    if ">" in raw:
        raw = raw.split(">", 1)[1]
    return raw.strip()[:120]


async def egress() -> dict:
    """Where the box actually exits, per Cloudflare's own trace endpoint."""
    try:
        with cffi.Session(impersonate=_impersonate()) as session:
            resp = session.get("https://www.cloudflare.com/cdn-cgi/trace", timeout=20)
            pairs = dict(
                line.split("=", 1) for line in resp.text.splitlines() if "=" in line
            )
            return {
                "ok": True,
                "ip": pairs.get("ip"),
                "loc": pairs.get("loc"),
                "warp": pairs.get("warp"),
                "uag": pairs.get("uag"),
                "http": pairs.get("http"),
            }
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


async def proxy_check(proxy: str | None, timeout_s: int) -> dict:
    if not proxy:
        return {"ok": True, "direct": True, **(await egress())}
    try:
        with cffi.Session(impersonate=_impersonate()) as session:
            resp = session.get(
                "https://www.cloudflare.com/cdn-cgi/trace",
                proxies={"http": proxy, "https": proxy},
                timeout=timeout_s,
            )
            pairs = dict(line.split("=", 1) for line in resp.text.splitlines() if "=" in line)
            return {
                "ok": True,
                "proxy": proxy.split("@")[-1],
                "ip": pairs.get("ip"),
                "loc": pairs.get("loc"),
                "warp": pairs.get("warp"),
                "http": pairs.get("http"),
            }
    except Exception as exc:
        return {"ok": False, "proxy": proxy.split("@")[-1], "error": f"{type(exc).__name__}: {exc}"}


# Turnstile sitekeys are 0x4 + a run of A + a random tail. The A-run is what
# separates a real key from minified hex constants such as 0x40000000, which
# would otherwise match any generic 0x4 prefix. Two A's is the floor: keys with
# a short A-run exist, and a longer prefix only costs a false negative.
SITEKEY_RE = re.compile(r"0x4A{2,}[A-Za-z0-9_-]{14,}")
# The attribute is the strongest signal on a page — markup, inline script, or a
# JS string, and sites quote it three different ways.
DATA_ATTR_RE = re.compile(
    r"""data-sitekey\s*=\s*(?:"|'|&quot;|&#39;)?(0x4[A-Za-z0-9_-]{14,})""", re.I)
# Test keys look nothing like real ones; they only appear on demo pages.
TESTKEY_RE = re.compile(r"1x0{10,}[A-Za-z0-9]{2}")
MAX_BUNDLES = 8
BUNDLE_BYTES = 3_000_000


def _scan_text(text: str, source: str, add) -> int:
    """Grep one blob for sitekeys. Returns how many were added."""
    before = 0
    for m in SITEKEY_RE.finditer(text or ""):
        add(m.group(0), source)
        before += 1
    return before


async def _fetch_bundles(scripts: list[str], base_url: str, cookie_header: str,
                         timeout_s: int, add) -> list[dict]:
    """Pull the page's own JS and grep it — SPAs hardcode the key in a chunk."""
    import httpx

    report: list[dict] = []
    headers = {"accept": "*/*", "referer": base_url}
    if cookie_header:
        headers["cookie"] = cookie_header
    async with httpx.AsyncClient(timeout=min(timeout_s, 25), follow_redirects=True) as client:
        for src in scripts[:MAX_BUNDLES]:
            try:
                resp = await client.get(src, headers=headers)
                text = resp.text[:BUNDLE_BYTES]
            except Exception as exc:
                report.append({"url": src[-80:], "ok": False, "error": type(exc).__name__})
                continue
            hits = sorted(set(SITEKEY_RE.findall(text)))
            for key in hits:
                add(key, "js-bundle")
            report.append({
                "url": src[-80:], "ok": resp.status_code < 400,
                "status": resp.status_code, "bytes": len(text), "hits": hits,
            })
    return report


DOC_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
          "Chrome/137.0.0.0 Safari/537.36")


async def _fetch_document(url: str, cookie_header: str, timeout_s: int, add) -> dict:
    """Raw HTTP copy of the document, grepped for data-sitekey.

    The served markup routinely carries a data-sitekey that the hydrated DOM no
    longer has: frameworks re-render the node, and the widget replaces its own
    placeholder. Scanning only page.content() therefore loses keys that are
    plainly visible in view-source.
    """
    import httpx

    headers = {
        "user-agent": DOC_UA,
        "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "accept-language": "en-US,en;q=0.9",
    }
    if cookie_header:
        headers["cookie"] = cookie_header
    try:
        async with httpx.AsyncClient(timeout=min(timeout_s, 25), follow_redirects=True) as client:
            resp = await client.get(url, headers=headers)
            text = resp.text[:2_000_000]
    except Exception as exc:
        return {"phase": "raw", "ok": False, "error": type(exc).__name__}

    hits = sorted(set(DATA_ATTR_RE.findall(text)))
    for key in hits:
        add(key, "data-sitekey")
    loose = sorted(set(SITEKEY_RE.findall(text)))
    for key in loose:
        add(key, "raw-html")
    return {"phase": "raw", "ok": resp.status_code < 400, "status": resp.status_code,
            "bytes": len(text), "hits": hits, "loose_hits": loose[:8]}


async def discover_sitekey(url: str, timeout_s: int = 30, submit: bool | None = None,
                           trigger: str | None = None, sample: str | None = None) -> dict:
    """Extract the page, then find the sitekey — every key starts with 0x4.

    Pass 1: fetch the document, its JS bundles and any widget iframe.
    Pass 2 (only if pass 1 found nothing): drive the form the way a user would,
            which mounts widgets that are rendered lazily on submit.
    """
    found: list[dict] = []
    seen: set[str] = set()

    def add(key: str | None, source: str, action: str | None = None) -> None:
        if key and key not in seen:
            seen.add(key)
            found.append({"sitekey": key, "source": source, "action": action})

    def harvest(data: dict, phase: str) -> None:
        html = data.get("html") or ""
        for site in data.get("render_sites") or []:
            add(site.get("sitekey"), "render-hook", site.get("action"))
        for site in data.get("widget_sitekeys") or []:
            add(site.get("sitekey"), site.get("source") or "widget-frame")
        for frame_url in data.get("widget_frames") or []:
            m = re.search(r"/(0x4A{4,}[A-Za-z0-9_-]{6,})/", frame_url)
            if m:
                add(m.group(1), "widget-frame")
        for m in DATA_ATTR_RE.finditer(html):
            add(m.group(1), "data-sitekey")
        for m in re.finditer(r'sitekey\s*["\']?\s*[:=]\s*["\']([0-9A-Za-z_-]{10,})["\']', html):
            add(m.group(1), "html-sitekey-attr")
        for m in re.finditer(r'challenges\.cloudflare\.com/turnstile[^"\'<>]*?sitekey=([0-9A-Za-z_-]+)', html):
            add(m.group(1), "iframe-src")
        _scan_text(html, "html", add)

    payload = {"url": url, "timeout_ms": timeout_s * 1000, "settle_ms": 1200,
               "widget_wait_ms": 12000}
    data = await worker.call("navigate", payload, timeout_s)
    harvest(data, "static")
    documents = [await _fetch_document(data.get("final_url") or url,
                                       data.get("cookie_header") or "", timeout_s, add)]

    bundles: list[dict] = []
    real = [c for c in found if not TESTKEY_RE.match(c["sitekey"])]
    if not real:
        bundles = await _fetch_bundles(
            data.get("scripts") or [], data.get("final_url") or url,
            data.get("cookie_header") or "", timeout_s, add)

    # Lazy widgets: only the form submit mounts them. submit=True forces the
    # pass even when pass 1 already resolved a key (useful for auditing the
    # lazy path); submit=None means "only if pass 1 came up empty".
    submitted = False
    drive = True if submit is True else (not found if submit is None else False)
    if drive:
        payload2 = dict(payload, submit=True, widget_wait_ms=15000, post_submit_ms=2500)
        if trigger:
            payload2["trigger"] = trigger
        if sample:
            payload2["sample"] = sample
        try:
            data2 = await worker.call("navigate", payload2, timeout_s + 25)
            harvest(data2, "submit")
            submitted = True
            if not found and data2.get("scripts"):
                bundles += await _fetch_bundles(
                    data2.get("scripts") or [], data2.get("final_url") or url,
                    data2.get("cookie_header") or "", timeout_s, add)
            data = data2
        except Exception as exc:  # submit pass is best-effort, never fatal
            bundles.append({"phase": "submit", "error": f"{type(exc).__name__}: {exc}"})

    html = data.get("html") or ""
    return {
        "ok": bool(found),
        "url": url,
        "sitekey": found[0]["sitekey"] if found else None,
        "status": data.get("status"),
        "title": data.get("title"),
        "challenged": bool(re.search(r"Just a moment|cf-challenge|Performing security verification", html[:20000])),
        "candidates": found,
        "scripts": (data.get("scripts") or [])[:MAX_BUNDLES],
        "bundles": bundles,
        "documents": documents,
        "submitted": submitted,
        "render_sites": data.get("render_sites") or [],
        "frames_seen": data.get("frames_seen") or [],
        "log": data.get("log") or [],
        "user_agent": data.get("user_agent"),
    }
