# solver-cf · app/external.py · Python 3.14
"""Paid solver fallbacks: CapSolver and 2Captcha Turnstile.

Used when the local browser fails (data-center IP burned, sitekey with
interactive-only widgets, etc.). Set CAPSOLVER_KEY / TWOCAPTCHA_KEY.
"""

from __future__ import annotations

import asyncio
import time

import httpx

from .config import settings

CAPSOLVER_BASE = "https://api.capsolver.com"
TWOCAPTCHA_BASE = "https://2captcha.com"


class ExternalError(RuntimeError):
    pass


def available() -> list[str]:
    providers = []
    if settings.capsolver_key:
        providers.append("capsolver")
    if settings.twocaptcha_key:
        providers.append("2captcha")
    return providers


async def solve_turnstile(url: str, sitekey: str, action: str | None, proxy: str | None,
                          timeout_s: int) -> dict:
    errors: list[str] = []
    for provider in available():
        try:
            started = time.perf_counter()
            if provider == "capsolver":
                token = await _capsolver(url, sitekey, action, proxy, timeout_s)
            else:
                token = await _twocaptcha(url, sitekey, action, proxy, timeout_s)
            return {
                "ok": True,
                "token": token,
                "method": f"external:{provider}",
                "elapsed_ms": int((time.perf_counter() - started) * 1000),
                "cookies": [],
            }
        except Exception as exc:
            errors.append(f"{provider}: {exc}")
    raise ExternalError("; ".join(errors) or "no external provider configured")


def _proxy_parts(proxy: str | None) -> dict:
    if not proxy:
        return {}
    from urllib.parse import urlparse

    u = urlparse(proxy)
    out = {"proxyType": u.scheme or "http", "proxyAddress": u.hostname, "proxyPort": int(u.port or 0)}
    if u.username:
        out["proxyLogin"] = u.username
        out["proxyPassword"] = u.password or ""
    return out


async def _capsolver(url: str, sitekey: str, action: str | None, proxy: str | None,
                     timeout_s: int) -> str:
    task: dict = {"type": "AntiTurnstileTaskProxyLess" if not proxy else "AntiTurnstileTask",
                  "websiteURL": url, "websiteKey": sitekey}
    if action:
        task["pageAction"] = action
    task.update(_proxy_parts(proxy))

    async with httpx.AsyncClient(timeout=30) as client:
        created = (await client.post(f"{CAPSOLVER_BASE}/createTask", json={
            "clientKey": settings.capsolver_key, "task": task,
        })).json()
        if created.get("errorId"):
            raise ExternalError(created.get("errorDescription") or created.get("errorCode"))
        task_id = created.get("taskId")
        deadline = time.time() + timeout_s
        payload = {"clientKey": settings.capsolver_key, "taskId": task_id}
        while time.time() < deadline:
            await asyncio.sleep(2)
            res = (await client.post(f"{CAPSOLVER_BASE}/getTaskResult", json=payload)).json()
            if res.get("errorId"):
                raise ExternalError(res.get("errorDescription") or res.get("errorCode"))
            if res.get("status") == "ready":
                solution = res.get("solution") or {}
                token = solution.get("token") or solution.get("gRecaptchaResponse")
                if not token:
                    raise ExternalError(f"empty solution: {solution}")
                return token
    raise ExternalError("capsolver timeout")


async def _twocaptcha(url: str, sitekey: str, action: str | None, proxy: str | None,
                      timeout_s: int) -> str:
    params = {
        "key": settings.twocaptcha_key,
        "method": "turnstile",
        "sitekey": sitekey,
        "pageurl": url,
        "json": 1,
    }
    if action:
        params["action"] = action
    if proxy:
        from urllib.parse import urlparse

        u = urlparse(proxy)
        params.update({
            "proxy": f"{u.hostname}:{u.port}",
            "proxytype": (u.scheme or "http").upper(),
        })
        if u.username:
            params["proxy_user"] = u.username
            params["proxy_pass"] = u.password or ""

    async with httpx.AsyncClient(timeout=40) as client:
        created = (await client.post(f"{TWOCAPTCHA_BASE}/in.php", data=params)).json()
        if created.get("status") != 1:
            raise ExternalError(created.get("request") or "create failed")
        task_id = created["request"]
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            await asyncio.sleep(3)
            res = (await client.get(f"{TWOCAPTCHA_BASE}/res.php", params={
                "key": settings.twocaptcha_key, "action": "get", "id": task_id, "json": 1,
            })).json()
            if res.get("status") == 1:
                return res["request"]
            if res.get("request") not in {"CAPCHA_NOT_READY"}:
                raise ExternalError(res.get("request") or "unknown error")
    raise ExternalError("2captcha timeout")
