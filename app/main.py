# solver-cf · app/main.py · Python 3.14 · Termux
"""FastAPI backend for Cloudflare Turnstile tokens and cf_clearance cookies.

Run:  ./run.sh          (uvicorn app.main:app)
Docs: http://127.0.0.1:8123/docs
"""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from . import engines, external, replay, upstream
from .auth import require_token
from .config import settings
from .models import ProxyCheckRequest, ReplayRequest, SolveRequest, TaskRef, TaskView
from .store import store
from .worker_client import worker

VERSION = "1.0.0"


@asynccontextmanager
async def lifespan(app: FastAPI):
    store.start()
    yield
    await store.stop()
    await worker.shutdown()


app = FastAPI(
    title="solver-cf",
    version=VERSION,
    description="Cloudflare Turnstile tokens + cf_clearance cookies over HTTP.",
    lifespan=lifespan,
)


@app.exception_handler(ValueError)
async def value_error_handler(_: Request, exc: ValueError) -> JSONResponse:
    return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


# ------------------------------------------------------------------ health
@app.get("/livez")
async def livez() -> dict:
    """Unauthenticated liveness probe: platforms (Railway, k8s) cannot send a
    bearer header, and a health check that requires one reports every deploy as
    dead. Says nothing about the browser — that is /health's job."""
    return {"ok": True, "version": VERSION}


@app.get("/health", dependencies=[Depends(require_token)])
async def health() -> dict:
    info: dict = {
        "ok": True,
        "version": VERSION,
        "auth": "bearer" if settings.auth_required else "open",
        "engines": {
            "browser": {
                "script": str(settings.worker_script),
                "headless": settings.worker_headless,
                "chrome": settings.chrome_path,
            },
            "external": external.available(),
            "upstream": await upstream.health() if upstream.configured() else {"configured": False},
        },
        "concurrency": settings.max_concurrency,
    }
    try:
        info["browser"] = await worker.health()
    except Exception as exc:
        info["ok"] = False
        info["browser"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    return info


# ------------------------------------------------------------------ solve
@app.post("/solve", dependencies=[Depends(require_token)], response_model=None)
async def solve_sync(req: SolveRequest) -> dict:
    try:
        return await engines.solve(req)
    except Exception as exc:
        return JSONResponse(
            {"ok": False, "error": f"{type(exc).__name__}: {exc}", "type": req.type, "url": req.url},
            status_code=502,
        )


@app.get("/solve", dependencies=[Depends(require_token)], response_model=None)
async def solve_query(
    url: str = Query(..., description="target page"),
    sitekey: str | None = Query(default=None),
    type: str = Query(default="auto"),
    action: str | None = Query(default=None),
    cdata: str | None = Query(default=None),
    proxy: str | None = Query(default=None),
    timeout: int = Query(default=settings.default_timeout_s, ge=5, le=300),
) -> dict:
    req = SolveRequest(type=type, url=url, sitekey=sitekey, action=action,
                       cdata=cdata, proxy=proxy, timeout_s=timeout)
    try:
        return await engines.solve(req)
    except Exception as exc:
        return JSONResponse(
            {"ok": False, "error": f"{type(exc).__name__}: {exc}", "url": url},
            status_code=502,
        )


# ------------------------------------------------------------------ tasks
@app.post("/tasks", dependencies=[Depends(require_token)], response_model=TaskRef)
async def create_task(req: SolveRequest) -> TaskRef:
    task = store.new(req.type)
    asyncio.create_task(store.run(task, lambda: engines.solve(req)))
    return TaskRef(task_id=task.task_id, status=task.status, poll=f"/tasks/{task.task_id}")


@app.get("/tasks/{task_id}", dependencies=[Depends(require_token)], response_model=TaskView)
async def get_task(task_id: str) -> TaskView:
    task = store.get(task_id)
    if task is None:
        raise HTTPException(404, "unknown task")
    return TaskView(**task.view())


@app.get("/result", dependencies=[Depends(require_token)], response_model=None)
async def get_result(id: str = Query(..., description="task id")) -> dict:
    """Compat with the {taskId, solution:{token}} polling shape used by old farm scripts."""
    task = store.get(id)
    if task is None:
        return {"errorId": 1, "errorDescription": "unknown task"}
    if task.status in {"queued", "working"}:
        return {"errorId": 0, "status": task.status, "solution": {}}
    if task.status == "error":
        return {"errorId": 2, "errorDescription": task.error, "status": task.status}
    result = task.result or {}
    return {
        "errorId": 0,
        "status": "ready",
        "solution": {
            "token": result.get("token"),
            "cf_clearance": result.get("clearance"),
            "cookies": result.get("cookies"),
            "user_agent": result.get("user_agent"),
            "cookie_header": result.get("cookie_header"),
            "netscape": result.get("netscape"),
        },
        "elapsed_ms": task.elapsed_ms,
    }


# ------------------------------------------------------------------ cookies
@app.post("/cookie/replay", dependencies=[Depends(require_token)], response_model=None)
async def cookie_replay(req: ReplayRequest) -> dict:
    try:
        return replay.replay(req.url, req.cookies, req.user_agent, req.proxy, req.timeout_s)
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status_code=502)


@app.post("/proxy/check", dependencies=[Depends(require_token)], response_model=None)
async def proxy_check(req: ProxyCheckRequest) -> dict:
    return await replay.proxy_check(req.proxy, req.timeout_s)


@app.get("/proxy-check", dependencies=[Depends(require_token)], response_model=None)
async def proxy_check_query(proxy: str | None = Query(default=None)) -> dict:
    return await replay.proxy_check(proxy, 25)


@app.get("/sitekey", dependencies=[Depends(require_token)], response_model=None)
async def sitekey(
    url: str = Query(...),
    timeout: int = Query(default=30, ge=5, le=120),
    submit: bool | None = Query(default=None, description="force/deny the form-submit pass"),
    trigger: str | None = Query(default=None, description="regex for the submit button label"),
    sample: str | None = Query(default=None, description="value used to fill the first input"),
) -> dict:
    try:
        return await replay.discover_sitekey(url, timeout, submit=submit, trigger=trigger, sample=sample)
    except Exception as exc:
        return JSONResponse({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status_code=502)


@app.get("/", include_in_schema=False)
async def root() -> dict:
    return {"service": "solver-cf", "version": VERSION, "docs": "/docs", "uptime_s": int(time.monotonic())}
