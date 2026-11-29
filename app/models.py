# solver-cf · app/models.py · Python 3.14
"""Request/response schemas. Host validation doubles as the SSRF guard."""

from __future__ import annotations

import ipaddress
import socket
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field, field_validator

from .config import settings

SolveType = Literal["auto", "turnstile", "clearance", "navigate"]


def _is_private_host(host: str) -> bool:
    host = host.strip("[]").lower()
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
        return True
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            continue
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return True
    return False


def _check_url(value: str) -> str:
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("url must be absolute http(s)")
    if not settings.allow_private_targets and _is_private_host(parsed.hostname):
        raise ValueError("target host is private; set SOLVER_ALLOW_PRIVATE=1 to allow")
    return value


class SolveRequest(BaseModel):
    type: SolveType = "auto"
    url: str
    sitekey: str | None = None
    action: str | None = None
    cdata: str | None = None
    proxy: str | None = Field(default=None, description="http://user:pass@host:port")
    timeout_s: int = Field(default=settings.default_timeout_s, ge=5, le=300)
    user_agent: str | None = None
    wait_until: Literal["domcontentloaded", "load", "networkidle"] | None = None

    @field_validator("url")
    @classmethod
    def validate_url(cls, v: str) -> str:
        return _check_url(v)


class ReplayRequest(BaseModel):
    url: str
    cookies: str | list[dict] = Field(description="Cookie header, Netscape jar, or cookie list")
    user_agent: str | None = None
    proxy: str | None = None
    timeout_s: int = Field(default=30, ge=1, le=120)

    @field_validator("url")
    @classmethod
    def validate_url(cls, v: str) -> str:
        return _check_url(v)


class ProxyCheckRequest(BaseModel):
    proxy: str | None = None
    timeout_s: int = Field(default=25, ge=5, le=120)


class TaskRef(BaseModel):
    task_id: str
    status: str
    poll: str


class TaskView(BaseModel):
    task_id: str
    type: str
    status: Literal["queued", "working", "ready", "error", "expired"]
    created_at: float
    elapsed_ms: int | None = None
    result: dict | None = None
    error: str | None = None
