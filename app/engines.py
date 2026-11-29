# solver-cf · app/engines.py · Python 3.14
"""Routing: pick the engine for a request, normalise the response.

Order (first success wins):
  1. upstream solver       — trusted browser + clean IP behind an identical API
  2. external token vendor — CapSolver / 2Captcha (turnstile only)
  3. local Chromium        — this device; works on soft challenges, stalls on hard ones

cf_clearance can only come from a browser that actually cleared the challenge,
so the local engine is the only fallback for type=clearance.
"""

from __future__ import annotations

import time

from . import external, upstream
from .config import settings
from .models import SolveRequest
from .worker_client import WorkerError, worker


async def solve(req: SolveRequest) -> dict:
    started = time.perf_counter()
    kind = req.type
    if kind == "auto":
        kind = "turnstile" if req.sitekey else "clearance"

    timeout_ms = req.timeout_s * 1000
    attempts: list[dict] = []

    if kind == "navigate":
        result = await worker.call("navigate", {
            "url": req.url, "timeout_ms": timeout_ms,
            "proxy": req.proxy, "wait_until": req.wait_until,
        }, req.timeout_s)
        result.pop("html", None)
        return _wrap(result, req, kind, started, attempts)

    if upstream.configured() and settings.upstream_first:
        try:
            return await upstream.solve(req)
        except Exception as exc:
            attempts.append({"engine": "upstream", "error": str(exc)})

    if kind == "turnstile":
        if not req.sitekey:
            raise ValueError("sitekey required for type=turnstile")

        if external.available() and settings.external_first:
            try:
                result = await external.solve_turnstile(
                    req.url, req.sitekey, req.action, req.proxy, req.timeout_s)
                return _wrap(result, req, kind, started, attempts)
            except Exception as exc:
                attempts.append({"engine": "external", "error": str(exc)})

        try:
            result = await worker.call("turnstile", {
                "url": req.url,
                "sitekey": req.sitekey,
                "action": req.action,
                "cdata": req.cdata,
                "proxy": req.proxy,
                "timeout_ms": timeout_ms,
                "user_agent": req.user_agent,
            }, req.timeout_s)
            return _wrap(result, req, kind, started, attempts)
        except WorkerError as exc:
            attempts.append({"engine": "browser", "error": str(exc)})
            if external.available():
                try:
                    result = await external.solve_turnstile(
                        req.url, req.sitekey, req.action, req.proxy, req.timeout_s)
                    return _wrap(result, req, kind, started, attempts)
                except Exception as exc2:
                    attempts.append({"engine": "external", "error": str(exc2)})
            raise RuntimeError(
                "turnstile failed: " + "; ".join(a["error"][:160] for a in attempts)) from exc

    if upstream.configured():
        try:
            return await upstream.solve(req)
        except Exception as exc:
            attempts.append({"engine": "upstream", "error": str(exc)})

    try:
        result = await worker.call("clearance", {
            "url": req.url,
            "timeout_ms": timeout_ms,
            "proxy": req.proxy,
            "user_agent": req.user_agent,
            "wait_until": req.wait_until,
        }, req.timeout_s, allow_fail=True)
        return _wrap(result, req, kind, started, attempts)
    except WorkerError as exc:
        attempts.append({"engine": "browser", "error": str(exc)})
        raise RuntimeError(f"clearance failed: {exc}") from exc


def _wrap(result: dict, req: SolveRequest, kind: str, started: float,
          attempts: list[dict]) -> dict:
    cookies = result.get("cookies") or []
    return {
        "ok": bool(result.get("ok")),
        "type": kind,
        "url": req.url,
        "sitekey": req.sitekey,
        "token": result.get("token"),
        "clearance": result.get("clearance"),
        "method": result.get("method"),
        "elapsed_ms": result.get("elapsed_ms") or int((time.perf_counter() - started) * 1000),
        "status": result.get("status"),
        "doc_status": result.get("doc_status"),
        "cf_mitigated": result.get("cf_mitigated"),
        "final_url": result.get("final_url"),
        "title": result.get("title"),
        "user_agent": result.get("user_agent"),
        "cookie_header": result.get("cookie_header"),
        "netscape": result.get("netscape"),
        "cookies": cookies,
        "proxy": req.proxy,
        "attempts": attempts,
        "log": result.get("log"),
        "error": result.get("error"),
    }
