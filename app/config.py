# solver-cf · app/config.py · Python 3.14 · Termux
"""Environment-driven settings. Token resolution: SOLVER_TOKEN > ~/.solver_token."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def _resolve_token() -> str | None:
    token = os.getenv("SOLVER_TOKEN", "").strip()
    if token:
        return token
    for candidate in (Path.home() / ".solver_token", ROOT / ".solver_token"):
        if candidate.is_file():
            value = candidate.read_text(encoding="utf-8").strip()
            if value:
                return value
    return None


@dataclass(frozen=True)
class Settings:
    host: str = field(default_factory=lambda: os.getenv("HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: _int("PORT", 8123))
    token: str | None = field(default_factory=_resolve_token)
    allow_unauthenticated: bool = field(default_factory=lambda: _bool("SOLVER_ALLOW_UNAUTHENTICATED"))
    allow_private_targets: bool = field(default_factory=lambda: _bool("SOLVER_ALLOW_PRIVATE"))
    max_concurrency: int = field(default_factory=lambda: _int("MAX_CONCURRENCY", 2))
    task_ttl_s: int = field(default_factory=lambda: _int("TASK_TTL_S", 600))
    default_timeout_s: int = field(default_factory=lambda: _int("DEFAULT_TIMEOUT_S", 60))
    worker_headless: bool = field(default_factory=lambda: _bool("WORKER_HEADLESS", True))
    node_bin: str = field(default_factory=lambda: os.getenv("NODE_BIN", "node"))
    worker_script: Path = field(default_factory=lambda: ROOT / "worker" / "browser_worker.js")
    chrome_path: str | None = field(default_factory=lambda: os.getenv("CHROME_PATH"))
    capsolver_key: str | None = field(default_factory=lambda: os.getenv("CAPSOLVER_KEY"))
    twocaptcha_key: str | None = field(default_factory=lambda: os.getenv("TWOCAPTCHA_KEY"))
    external_first: bool = field(default_factory=lambda: _bool("EXTERNAL_FIRST"))
    upstream_url: str | None = field(default_factory=lambda: os.getenv("UPSTREAM_URL") or None)
    upstream_token: str | None = field(default_factory=lambda: os.getenv("UPSTREAM_TOKEN") or None)
    upstream_first: bool = field(default_factory=lambda: _bool("UPSTREAM_FIRST", True))

    @property
    def auth_required(self) -> bool:
        return bool(self.token) and not self.allow_unauthenticated


settings = Settings()


def new_token() -> str:
    return "cfsk_" + secrets.token_urlsafe(32)
