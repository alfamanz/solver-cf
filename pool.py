#!/data/data/com.termux/files/usr/bin/env python3
# solver-cf · pool.py · Python 3.14 — proxy pool: health check, rotation, clearance hunt.
"""cf_clearance is bound to (exit IP, User-Agent), so a challenge that stalls on
this carrier IP may pass on a clean exit. This owns the "try N exits until one
actually serves the page" loop instead of doing it by hand.

    ./pool.py check                      # probe every proxy, cache to JSON
    ./pool.py list --dead               # show the pool state
    ./pool.py clear --url https://site/ --attempts 6
    ./pool.py clear --url ... --loc DE --attempts 3
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import sys
import time
from pathlib import Path

import httpx

DEFAULT_SOURCE = "/sdcard/Download/proxyscrape_premium_http_proxies.txt"
CACHE = Path(os.getenv("POOL_CACHE", str(Path.home() / ".solver-cf" / "pool.json")))
BASE = os.getenv("SOLVER_URL", "http://127.0.0.1:8123")
TOKEN_FILE = Path(__file__).resolve().parent / ".solver_token"
TRACE = "https://www.cloudflare.com/cdn-cgi/trace"


def load(source: str | None = None) -> list[str]:
    """Read a proxy list. The ProxyScrape export is CRLF — an unstripped \r
    makes curl and httpx both reject the port as non-numeric."""
    path = Path(source or os.getenv("PROXY_FILE") or DEFAULT_SOURCE)
    out: list[str] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip().replace("\r", "")
        if not line or line.startswith("#"):
            continue
        if "://" not in line:
            line = "http://" + line
        out.append(line)
    return out


def auth(p: str) -> str:
    """Printable form with credentials stripped."""
    return p.split("@")[-1] if "@" in p else p


def token() -> str | None:
    value = os.getenv("SOLVER_TOKEN")
    if value:
        return value
    if TOKEN_FILE.is_file():
        return TOKEN_FILE.read_text(encoding="utf-8").strip()
    return None


# ------------------------------------------------------------------ check
async def _probe(proxy: str, sem: asyncio.Semaphore) -> dict:
    # httpx 0.28 dropped per-request proxy=; the proxy is a client property.
    async with sem:
        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(proxy=proxy, verify=False, timeout=15,
                                         follow_redirects=True) as client:
                resp = await client.get(TRACE)
            kv = dict(x.split("=", 1) for x in resp.text.splitlines() if "=" in x)
            return {
                "proxy": proxy, "ok": True, "ip": kv.get("ip"), "loc": kv.get("loc"),
                "colo": kv.get("colo"), "ms": int((time.perf_counter() - started) * 1000),
            }
        except Exception as exc:
            return {"proxy": proxy, "ok": False, "err": type(exc).__name__,
                    "ms": int((time.perf_counter() - started) * 1000)}


async def check(proxies: list[str], concurrency: int, save: bool) -> list[dict]:
    sem = asyncio.Semaphore(concurrency)
    results = await asyncio.gather(*[_probe(p, sem) for p in proxies])
    if save:
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(json.dumps({
            "checked_at": int(time.time()),
            "entries": sorted(results, key=lambda r: (not r["ok"], r.get("loc") or "zz")),
        }, indent=1), encoding="utf-8")
    return list(results)


def cached() -> list[dict]:
    if not CACHE.is_file():
        return []
    try:
        return json.loads(CACHE.read_text(encoding="utf-8")).get("entries") or []
    except ValueError:
        return []


def alive(loc: str | None = None) -> list[dict]:
    entries = [e for e in cached() if e.get("ok")]
    if loc:
        entries = [e for e in entries if (e.get("loc") or "").upper() == loc.upper()]
    return entries


# ------------------------------------------------------------------ solve
def _api(path: str, payload: dict, timeout: float) -> dict:
    headers = {"content-type": "application/json"}
    key = token()
    if key:
        headers["authorization"] = f"Bearer {key}"
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.post(f"{BASE}{path}", json=payload, headers=headers)
        return resp.json()
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def hunt(url: str, attempts: int, loc: str | None, timeout_s: int,
         model: str) -> dict:
    """Try exits until one gets a page that is actually served, then verify the
    cookie with the same exit and UA — an unverified clearance is worthless."""
    pool = alive(loc)
    if not pool:
        return {"ok": False, "error": "pool empty — run ./pool.py check first"}
    random.shuffle(pool)

    tries: list[dict] = []
    for i, entry in enumerate(pool[:attempts], 1):
        proxy = entry["proxy"]
        print(f"[{i}/{min(attempts, len(pool))}] {entry.get('loc')} {auth(proxy)}", file=sys.stderr)
        res = _api("/solve", {
            "type": "clearance", "url": url, "proxy": proxy,
            "timeout_s": timeout_s, "user_agent": model or None,
        }, timeout_s + 180)
        row = {
            "proxy": auth(proxy), "loc": entry.get("loc"), "ok": bool(res.get("ok")),
            "status": res.get("status"), "doc_status": res.get("doc_status"),
            "cf_mitigated": res.get("cf_mitigated"), "title": res.get("title"),
            "clearance": (res.get("clearance") or "")[:24] or None,
            "elapsed_ms": res.get("elapsed_ms"), "error": res.get("error"),
        }
        if not res.get("ok"):
            tries.append(row)
            print(f"    fail: {row['error'][:90] if row['error'] else row['title']}", file=sys.stderr)
            continue

        replay = _api("/cookie/replay", {
            "url": url, "cookies": res.get("cookie_header"),
            "user_agent": res.get("user_agent"), "proxy": proxy, "timeout_s": 40,
        }, 180)
        row["replay"] = {k: replay.get(k) for k in ("ok", "status", "cf_mitigated", "title")}
        tries.append(row)
        if replay.get("ok"):
            print(f"    CLEARED + verified: {row['status']} {row['clearance']}", file=sys.stderr)
            return {
                "ok": True, "url": url, "proxy": auth(proxy), "loc": entry.get("loc"),
                "clearance": res.get("clearance"), "user_agent": res.get("user_agent"),
                "cookie_header": res.get("cookie_header"), "netscape": res.get("netscape"),
                "cookies": res.get("cookies"), "status": res.get("status"),
                "elapsed_ms": res.get("elapsed_ms"), "attempts": tries,
            }
        print(f"    cookie rejected on replay: {row['replay']}", file=sys.stderr)

    return {"ok": False, "url": url, "attempts": tries,
            "error": f"no exit cleared within {attempts} attempts"}


# ------------------------------------------------------------------ cli
def main() -> int:
    ap = argparse.ArgumentParser(description="proxy pool for solver-cf")
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("check", help="probe every proxy and cache results")
    c.add_argument("--source")
    c.add_argument("--concurrency", type=int, default=25)

    l = sub.add_parser("list", help="show cached pool")
    l.add_argument("--dead", action="store_true")
    l.add_argument("--loc")

    h = sub.add_parser("clear", help="hunt a verified cf_clearance across exits")
    h.add_argument("--url", required=True)
    h.add_argument("--attempts", type=int, default=6)
    h.add_argument("--loc", help="restrict to a country code, e.g. DE")
    h.add_argument("--timeout", type=int, default=110)
    h.add_argument("--ua", default="", help="unused placeholder kept for symmetry")
    h.add_argument("--compact", action="store_true")

    args = ap.parse_args()

    if args.cmd == "check":
        proxies = load(args.source)
        print(f"probing {len(proxies)} proxies…", file=sys.stderr)
        results = asyncio.run(check(proxies, args.concurrency, save=True))
        good = [r for r in results if r["ok"]]
        by_loc: dict[str, int] = {}
        for r in good:
            by_loc[r.get("loc") or "?"] = by_loc.get(r.get("loc") or "?", 0) + 1
        print(json.dumps({
            "ok": True, "total": len(results), "alive": len(good),
            "unique_exit_ips": len({r.get("ip") for r in good}),
            "by_loc": by_loc, "cache": str(CACHE),
        }, indent=1))
        return 0

    if args.cmd == "list":
        entries = cached()
        if args.dead:
            entries = [e for e in entries if not e.get("ok")]
        if args.loc:
            entries = [e for e in entries if (e.get("loc") or "").upper() == args.loc.upper()]
        print(json.dumps({
            "count": len(entries),
            "entries": [{"proxy": auth(e["proxy"]), "loc": e.get("loc"),
                         "colo": e.get("colo"), "ms": e.get("ms"), "ok": e.get("ok")}
                        for e in entries[:50]],
        }, indent=1))
        return 0

    result = hunt(args.url, args.attempts, args.loc, args.timeout, args.ua)
    if args.compact and isinstance(result, dict):
        result = {k: v for k, v in result.items()
                  if k not in {"cookies", "netscape", "cookie_header", "attempts"}}
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
