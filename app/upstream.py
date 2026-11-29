# solver-cf · app/upstream.py · Python 3.14
"""Chaining to another solver instance (VPS box with a headful browser + clean IP).

The local engine is limited by Cloudflare's assessment of this device's
browser and egress IP; a trusted upstream clears challenges the local one
only stalls on. Contract is identical, so callers cannot tell the difference.
"""

from __future__ import annotations

import httpx

from .config import settings
from .models import SolveRequest


class UpstreamError(RuntimeError):
    pass


def configured() -> bool:
    return bool(settings.upstream_url)


async def solve(req: SolveRequest) -> dict:
    base = (settings.upstream_url or "").rstrip("/")
    headers = {"content-type": "application/json"}
    if settings.upstream_token:
        headers["authorization"] = f"Bearer {settings.upstream_token}"
    payload = {
        "type": req.type,
        "url": req.url,
        "sitekey": req.sitekey,
        "action": req.action,
        "cdata": req.cdata,
        "proxy": req.proxy,
        "timeout_s": req.timeout_s,
        "user_agent": req.user_agent,
    }
    try:
        async with httpx.AsyncClient(timeout=req.timeout_s + 120) as client:
            resp = await client.post(f"{base}/solve", json=payload, headers=headers)
    except httpx.HTTPError as exc:
        raise UpstreamError(f"{type(exc).__name__}: {exc}") from exc

    try:
        data = resp.json()
    except ValueError as exc:
        raise UpstreamError(f"upstream returned non-JSON (HTTP {resp.status_code})") from exc

    if resp.status_code >= 500 or not data.get("ok"):
        raise UpstreamError(str(data.get("error") or f"HTTP {resp.status_code}")[:300])

    data["method"] = data.get("method") or "upstream"
    data["upstream"] = base
    return data


async def health() -> dict:
    if not configured():
        return {"configured": False}
    base = (settings.upstream_url or "").rstrip("/")
    headers = {}
    if settings.upstream_token:
        headers["authorization"] = f"Bearer {settings.upstream_token}"
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            resp = await client.get(f"{base}/health", headers=headers)
            return {"configured": True, "ok": resp.status_code == 200, "status": resp.status_code}
    except httpx.HTTPError as exc:
        return {"configured": True, "ok": False, "error": f"{type(exc).__name__}: {exc}"}
