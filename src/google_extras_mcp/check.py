# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Marín Carreño

"""Check that every configured module can still read from Google.

The server keeps answering when a refresh token is revoked or a permission is
lost; only that module's tools fail. This command makes one light, read-only call
per configured module, through the module's own tools, and prints the outcome.
With HEALTH_PUSH_URL (an Uptime Kuma "push" monitor) it also reports it there:
only module names are sent, error details stay in the local log.

Meant to be run daily by a timer (deploy/google-extras-check.timer), with the
server's own env file. Exits with 1 if anything fails.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastmcp import Client, FastMCP

from .config import env, env_list
from .server import MODULES, Module

ATTEMPTS = 3
RETRY_DELAY = 30  # seconds, so that a passing Google error raises no alarm


@dataclass(frozen=True)
class Probe:
    """A read-only tool to call. not_empty: an empty answer means lost access."""

    tool: str
    args: dict[str, Any] = field(default_factory=dict)
    not_empty: bool = False


PROBES: dict[str, Probe] = {
    "play": Probe("list_play_apps", not_empty=True),
    "keep": Probe("list_labels"),
    "contacts": Probe("list_contacts", {"limit": 1}),
    "search-console": Probe("list_sites", not_empty=True),
    "analytics": Probe("list_analytics_properties", not_empty=True),
    # A site that always has Chrome UX Report data.
    "pagespeed": Probe("crux_record", {"url": "www.google.com"}),
    "adsense": Probe("list_adsense_accounts", not_empty=True),
    "admob": Probe("list_admob_accounts", not_empty=True),
}


@contextlib.contextmanager
def private_data_dir() -> Iterator[None]:
    """Work on a copy of Keep's state, so as not to race with the running server."""
    original = os.environ.get("DATA_DIR")
    with tempfile.TemporaryDirectory() as tmp:
        if original:
            state = Path(original) / "keep_state.json"
            if state.exists():
                shutil.copy(state, tmp)
        os.environ["DATA_DIR"] = tmp
        try:
            yield
        finally:
            if original is None:
                del os.environ["DATA_DIR"]
            else:
                os.environ["DATA_DIR"] = original


async def _probe(mcp: FastMCP, probe: Probe) -> str | None:
    """None if the call works; otherwise, what went wrong."""
    problem = None
    for attempt in range(ATTEMPTS):
        if attempt:
            await asyncio.sleep(RETRY_DELAY)
        try:
            async with Client(mcp) as client:
                result = await client.call_tool(probe.tool, probe.args)
        except Exception as e:  # whatever it is, the module doesn't work
            problem = str(e) or type(e).__name__
            continue
        if not probe.not_empty or (result.structured_content or {}).get("result"):
            return None
        problem = f"{probe.tool} came back empty: the account may have lost access"
    return problem


async def run_checks(modules: Mapping[str, Module], probes: Mapping[str, Probe]) -> dict[str, str | None]:
    """Problem (or None) of each configured, not disabled module."""
    disabled = {name.lower() for name in env_list("DISABLED_MODULES")}
    results: dict[str, str | None] = {}
    for name, setup in modules.items():
        if name in disabled:
            continue
        mcp = FastMCP("check")
        if setup(mcp):
            results[name] = await _probe(mcp, probes[name])
    return results


def push(url: str, results: Mapping[str, str | None]) -> None:
    """Report to an Uptime Kuma push monitor, naming modules but no error details."""
    failing = [name for name, problem in results.items() if problem]
    if not results:
        status, msg = "down", "No module is configured"
    elif failing:
        status, msg = "down", "Failing: " + ", ".join(failing)
    else:
        status, msg = "up", "OK: " + ", ".join(results)
    # Kuma shows the URL with a sample query: replace it.
    target = url.split("?", 1)[0] + "?" + urllib.parse.urlencode({"status": status, "msg": msg})
    # POST: a cache in front of the monitor could answer a GET without passing it on.
    req = urllib.request.Request(target, data=b"", method="POST",
                                 headers={"User-Agent": "google-extras-check"})
    urllib.request.urlopen(req, timeout=30).read()


def main() -> None:
    with private_data_dir():
        results = asyncio.run(run_checks(MODULES, PROBES))
    for name, problem in results.items():
        print(f"{name}: " + (f"FAILED: {problem}" if problem else "OK"))
    if not results:
        print("No module is configured")
    url = env("HEALTH_PUSH_URL").strip()
    if url:
        try:
            push(url, results)
        except urllib.error.URLError as e:  # HTTPError too; neither shows the URL
            raise SystemExit(f"Could not push the result to the monitor: {e}") from None
        except (OSError, ValueError) as e:  # may quote the URL, which is a secret
            raise SystemExit(f"Could not push the result to the monitor: {type(e).__name__}") from None
    if not results or any(results.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
