# solver-cf · app/worker_client.py · Python 3.14 · Termux
"""Supervises the Node/playwright-core worker process and talks to it over loopback.

One worker = one Chromium. Throughput scales by raising MAX_CONCURRENCY? No:
raising it only queues more jobs onto the same browser. Scale by running more
worker processes (WORKER_POOL=n) — the semaphore here stays per-worker.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
from pathlib import Path

import httpx

from .config import settings

WORKER_BOOT_TIMEOUT_S = 40.0


class WorkerError(RuntimeError):
    pass


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class BrowserWorker:
    def __init__(self, script: Path, node_bin: str, headless: bool, chrome_path: str | None) -> None:
        self._script = script
        self._node = node_bin
        self._headless = headless
        self._chrome = chrome_path
        self._proc: asyncio.subprocess.Process | None = None
        self._port: int | None = None
        self._lock = asyncio.Lock()
        self._call_lock = asyncio.Lock()   # one page at a time per Chromium
        self._stderr_tail: list[str] = []

    # -- lifecycle ---------------------------------------------------------
    async def ensure(self) -> int:
        async with self._lock:
            if self._proc and self._proc.returncode is None and self._port:
                if await self._ping():
                    return self._port
                await self._kill()
            return await self._spawn()

    async def _spawn(self) -> int:
        if not self._script.is_file():
            raise WorkerError(f"worker script missing: {self._script}")
        port = _free_port()
        env = dict(os.environ)
        env.update(
            {
                "WORKER_PORT": str(port),
                "WORKER_HEADLESS": "1" if self._headless else "0",
                "PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD": "1",
            }
        )
        if self._chrome:
            env["CHROME_PATH"] = self._chrome

        self._proc = await asyncio.create_subprocess_exec(
            self._node, str(self._script),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            cwd=str(self._script.parent),
        )
        self._port = port
        self._stderr_tail.clear()
        asyncio.create_task(self._drain(self._proc.stderr))

        deadline = asyncio.get_running_loop().time() + WORKER_BOOT_TIMEOUT_S
        while asyncio.get_running_loop().time() < deadline:
            if self._proc.returncode is not None:
                raise WorkerError("worker exited on boot: " + " | ".join(self._stderr_tail[-4:]))
            if await self._ping():
                return port
            await asyncio.sleep(0.25)
        await self._kill()
        raise WorkerError("worker boot timeout: " + " | ".join(self._stderr_tail[-4:]))

    async def _drain(self, stream: asyncio.StreamReader | None) -> None:
        if stream is None:
            return
        try:
            async for line in stream:
                text = line.decode("utf-8", "replace").rstrip()
                if text:
                    self._stderr_tail.append(text)
                    del self._stderr_tail[:-20]
                    print(f"[worker] {text}", file=sys.stderr)
        except Exception:
            pass

    async def _ping(self) -> bool:
        if not self._port:
            return False
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                resp = await client.get(f"http://127.0.0.1:{self._port}/health")
                return resp.status_code == 200 and resp.json().get("ok") is True
        except Exception:
            return False

    async def health(self) -> dict:
        port = await self.ensure()
        async with httpx.AsyncClient(timeout=5.0) as client:
            return (await client.get(f"http://127.0.0.1:{port}/health")).json()

    async def _kill(self) -> None:
        proc = self._proc
        self._proc = None
        self._port = None
        if not proc or proc.returncode is not None:
            return
        try:
            proc.terminate()
            await asyncio.wait_for(proc.wait(), timeout=8)
        except (asyncio.TimeoutError, ProcessLookupError):
            try:
                proc.kill()
            except ProcessLookupError:
                pass

    async def shutdown(self) -> None:
        await self._kill()

    # -- calls -------------------------------------------------------------
    async def call(self, route: str, payload: dict, timeout_s: float,
                   allow_fail: bool = False) -> dict:
        """POST to the worker. timeout_s is the solve budget the worker honours;
        the HTTP client gets a fixed 90s of slack on top (page teardown, cookie
        dump, Chromium close) so a slow-but-finished solve is never lost."""
        async with self._call_lock:
            return await self._call_locked(route, payload, timeout_s, allow_fail)

    async def _call_locked(self, route: str, payload: dict, timeout_s: float,
                           allow_fail: bool) -> dict:
        port = await self.ensure()
        url = f"http://127.0.0.1:{port}/{route}"
        try:
            async with httpx.AsyncClient(timeout=timeout_s + 90.0) as client:
                resp = await client.post(url, json=payload)
        except (httpx.ConnectError, httpx.ReadError, httpx.RemoteProtocolError) as exc:
            await self._kill()
            raise WorkerError(f"worker died during {route}: {exc}") from exc
        except httpx.TimeoutException as exc:
            await self._kill()
            raise WorkerError(f"worker timeout during {route}: {exc}") from exc
        if resp.status_code != 200:
            raise WorkerError(f"worker {route} -> HTTP {resp.status_code}: {resp.text[:200]}")
        data = resp.json()
        if not data.get("ok") and not allow_fail:
            raise WorkerError(data.get("error") or f"worker {route} failed")
        return data


worker = BrowserWorker(
    script=settings.worker_script,
    node_bin=settings.node_bin,
    headless=settings.worker_headless,
    chrome_path=settings.chrome_path,
)


def pretty(data: dict) -> str:
    return json.dumps(data, indent=2)
