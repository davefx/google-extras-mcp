"""The Keep module turns itself on only with a Google account and master token."""

from __future__ import annotations

from fastmcp import Client, FastMCP

from google_extras_mcp.keep import setup


async def tools(mcp):
    async with Client(mcp) as c:
        return {t.name for t in await c.list_tools()}


async def test_enabled_with_credentials(monkeypatch, tmp_path):
    monkeypatch.setenv("GOOGLE_EMAIL", "me@example.com")
    monkeypatch.setenv("GOOGLE_MASTER_TOKEN", "aas_et/x")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    mcp = FastMCP("test")
    assert "Google Keep" in setup(mcp)
    assert {"get_note", "share_note", "move_list_item"} <= await tools(mcp)


async def test_disabled_without_master_token(monkeypatch):
    monkeypatch.setenv("GOOGLE_EMAIL", "me@example.com")
    monkeypatch.delenv("GOOGLE_MASTER_TOKEN", raising=False)
    mcp = FastMCP("test")
    assert setup(mcp) is None
    assert await tools(mcp) == set()
