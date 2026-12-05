# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Marín Carreño

"""Settings from the environment, shared by the server and its modules."""

from __future__ import annotations

import os

from fastmcp.server.dependencies import get_access_token


def env(name: str, default: str | None = None, *, required: bool = False) -> str:
    value = os.environ.get(name, default)
    if required and not value:
        raise SystemExit(f"Missing required environment variable: {name}")
    return value or ""


def env_list(name: str, default: list[str] | None = None) -> list[str]:
    raw = os.environ.get(name)
    if raw is None:
        return list(default or [])
    return [item.strip() for item in raw.split(",") if item.strip()]


def env_bool(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def caller() -> str:
    """Email of the account making the current MCP request (for the logs)."""
    token = get_access_token()
    return (token.claims.get("email") if token else None) or "<unknown>"
