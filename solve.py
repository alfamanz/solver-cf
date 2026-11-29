#!/data/data/com.termux/files/usr/bin/env python3
# solver-cf · solve.py · Python 3.14 — CLI that prints one JSON object on stdout.
"""
    ./solve.py turnstile --url https://site/sign-up --sitekey 0x4AAAA...
    ./solve.py clearance --url https://site/
    ./solve.py sitekey   --url https://site/
    ./solve.py replay    --url https://site/ --cookies "cf_clearance=..." --ua "Mozilla/5.0 ..."

Exit 0 when ok:true, 1 when ok:false. stdout is JSON only — errors included,
so `| jq -r .token` is safe either way.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent
BASE = os.getenv("SOLVER_URL", "http://127.0.0.1:8123")


def token() -> str | None:
    value = os.getenv("SOLVER_TOKEN")
    if value:
        return value
    for candidate in (ROOT / ".solver_token", Path.home() / ".solver_token"):
        if candidate.is_file():
            return candidate.read_text(encoding="utf-8").strip()
    return None


def post(path: str, payload: dict, timeout: float) -> dict:
    headers = {"content-type": "application/json"}
    key = token()
    if key:
        headers["authorization"] = f"Bearer {key}"
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.post(f"{BASE}{path}", json=payload, headers=headers)
    except httpx.HTTPError as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    try:
        return resp.json()
    except ValueError:
        return {"ok": False, "error": f"HTTP {resp.status_code}: {resp.text[:300]}"}


def get(path: str, params: dict, timeout: float) -> dict:
    headers = {}
    key = token()
    if key:
        headers["authorization"] = f"Bearer {key}"
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.get(f"{BASE}{path}", params=params, headers=headers)
    except httpx.HTTPError as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    try:
        return resp.json()
    except ValueError:
        return {"ok": False, "error": f"HTTP {resp.status_code}: {resp.text[:300]}"}


def main() -> int:
    ap = argparse.ArgumentParser(description="solver-cf CLI (JSON only)")
    ap.add_argument("command", choices=["turnstile", "clearance", "solve", "sitekey", "replay", "health"])
    ap.add_argument("--url")
    ap.add_argument("--sitekey")
    ap.add_argument("--action")
    ap.add_argument("--cdata")
    ap.add_argument("--proxy")
    ap.add_argument("--ua", dest="user_agent")
    ap.add_argument("--cookies")
    ap.add_argument("--timeout", type=int, default=60)
    ap.add_argument("--submit", action="store_true", help="force the form-submit pass")
    ap.add_argument("--no-submit", action="store_true", help="skip the form-submit pass")
    ap.add_argument("--trigger", help="regex for the submit button label")
    ap.add_argument("--sample", help="value used to fill the first input")
    ap.add_argument("--pretty", action="store_true")
    ap.add_argument("--compact", action="store_true", help="drop cookies/netscape/log noise")
    args = ap.parse_args()

    if args.command == "health":
        data = get("/health", {}, 60)
    elif args.command == "sitekey":
        if not args.url:
            print(json.dumps({"ok": False, "error": "--url required"}))
            return 1
        params = {"url": args.url, "timeout": args.timeout}
        if args.submit:
            params["submit"] = "true"
        if args.no_submit:
            params["submit"] = "false"
        if args.trigger:
            params["trigger"] = args.trigger
        if args.sample:
            params["sample"] = args.sample
        data = get("/sitekey", params, args.timeout + 120)
    elif args.command == "replay":
        if not (args.url and args.cookies):
            print(json.dumps({"ok": False, "error": "--url and --cookies required"}))
            return 1
        data = post("/cookie/replay", {
            "url": args.url, "cookies": args.cookies,
            "user_agent": args.user_agent, "proxy": args.proxy,
            "timeout_s": min(args.timeout, 120),
        }, args.timeout + 30)
    else:
        if not args.url:
            print(json.dumps({"ok": False, "error": "--url required"}))
            return 1
        kind = "clearance" if args.command == "clearance" else (
            "turnstile" if args.command == "turnstile" or args.sitekey else "auto")
        data = post("/solve", {
            "type": kind, "url": args.url, "sitekey": args.sitekey,
            "action": args.action, "cdata": args.cdata, "proxy": args.proxy,
            "user_agent": args.user_agent, "timeout_s": args.timeout,
        }, args.timeout + 150)

    if args.compact and isinstance(data, dict):
        data = {k: v for k, v in data.items() if k not in {"cookies", "netscape", "log", "attempts", "body_sample"}}

    print(json.dumps(data, indent=2 if args.pretty else None, ensure_ascii=False))
    return 0 if data.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
