# solver-cf · app/store.py · Python 3.14
"""In-memory task table with a TTL sweeper and a solve semaphore."""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from .config import settings


@dataclass
class Task:
    task_id: str
    kind: str
    status: str = "queued"
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    elapsed_ms: int | None = None
    result: dict[str, Any] | None = None
    error: str | None = None

    def view(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "type": self.kind,
            "status": self.status,
            "created_at": self.created_at,
            "elapsed_ms": self.elapsed_ms,
            "result": self.result,
            "error": self.error,
        }


class TaskStore:
    def __init__(self, ttl_s: int, concurrency: int) -> None:
        self._ttl = ttl_s
        self._tasks: dict[str, Task] = {}
        self._lock = asyncio.Lock()
        self.semaphore = asyncio.Semaphore(concurrency)
        self._sweeper: asyncio.Task | None = None

    def start(self) -> None:
        if self._sweeper is None or self._sweeper.done():
            self._sweeper = asyncio.create_task(self._sweep_loop())

    async def stop(self) -> None:
        if self._sweeper:
            self._sweeper.cancel()
            try:
                await self._sweeper
            except (asyncio.CancelledError, Exception):
                pass
            self._sweeper = None

    def new(self, kind: str) -> Task:
        task = Task(task_id=uuid.uuid4().hex[:16], kind=kind)
        self._tasks[task.task_id] = task

        if len(self._tasks) > 500:
            cutoff = time.time() - self._ttl
            for key in [k for k, t in self._tasks.items() if t.created_at < cutoff]:
                self._tasks.pop(key, None)
        return task

    def get(self, task_id: str) -> Task | None:
        return self._tasks.get(task_id)

    async def run(self, task: Task, coro_factory) -> None:
        async with self.semaphore:
            task.status = "working"
            started = time.perf_counter()
            try:
                task.result = await coro_factory()
                task.status = "ready"
            except Exception as exc:
                task.error = f"{type(exc).__name__}: {exc}"
                task.status = "error"
            finally:
                task.started_at = started
                task.elapsed_ms = int((time.perf_counter() - started) * 1000)

    async def _sweep_loop(self) -> None:
        while True:
            await asyncio.sleep(30)
            cutoff = time.time() - self._ttl
            for key in [k for k, t in self._tasks.items() if t.created_at < cutoff]:
                self._tasks.pop(key, None)


store = TaskStore(settings.task_ttl_s, settings.max_concurrency)
