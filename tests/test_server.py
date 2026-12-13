"""Server core: login checks and module assembly."""

from __future__ import annotations

import pytest
from fastmcp import Client
from fastmcp.server.auth.auth import AccessToken
from fastmcp.server.auth.providers.google import GoogleTokenVerifier

from google_extras_mcp.server import AllowlistGoogleTokenVerifier, build_auth, build_server


def token(email, verified=True):
    return AccessToken(token="t", client_id="c", scopes=[], claims={"email": email, "email_verified": verified})


@pytest.fixture
def verifier(monkeypatch):
    def make(result):
        async def fake(self, _token):
            return result
        monkeypatch.setattr(GoogleTokenVerifier, "verify_token", fake)
        return AllowlistGoogleTokenVerifier(allowed_emails={"me@example.com"}, audience="cid")
    return make


async def test_allowed_account(verifier):
    assert await verifier(token("Me@Example.com")).verify_token("t") is not None


async def test_other_account(verifier):
    assert await verifier(token("other@example.com")).verify_token("t") is None


async def test_unverified_email(verifier):
    assert await verifier(token("me@example.com", verified=False)).verify_token("t") is None


async def test_invalid_google_token(verifier):
    assert await verifier(None).verify_token("t") is None


def test_allowlist_is_required(monkeypatch):
    monkeypatch.delenv("ALLOWED_EMAILS", raising=False)
    with pytest.raises(SystemExit, match="ALLOWED_EMAILS"):
        build_auth()


# --------------------------------------------------------------------------
# Modules
# --------------------------------------------------------------------------


def ping_module(mcp):
    @mcp.tool
    def ping() -> str:
        """Test tool."""
        return "pong"

    return "Answers pings."


def hello_module(mcp):
    @mcp.tool
    def hello() -> str:
        """Test tool."""
        return "hi"

    return "Says hello."


def disabled_module(mcp):
    return None


async def test_enabled_modules_add_tools_and_instructions():
    mcp = build_server(None, {"ping": ping_module, "off": disabled_module, "hello": hello_module})
    async with Client(mcp) as c:
        assert {t.name for t in await c.list_tools()} == {"ping", "hello"}
    assert "Answers pings." in mcp.instructions and "Says hello." in mcp.instructions


def test_no_enabled_module_is_an_error():
    with pytest.raises(SystemExit, match="No module"):
        build_server(None, {"off": disabled_module})


def test_real_modules_are_disabled_without_credentials(monkeypatch):
    for name in ("GOOGLE_EMAIL", "GOOGLE_MASTER_TOKEN", "GOOGLE_CONTACTS_REFRESH_TOKEN",
                 "GOOGLE_SEARCH_CONSOLE_REFRESH_TOKEN", "GOOGLE_ANALYTICS_REFRESH_TOKEN",
                 "GOOGLE_PAGESPEED_API_KEY", "GOOGLE_PLAY_REFRESH_TOKEN",
                 "GOOGLE_ADSENSE_REFRESH_TOKEN", "GOOGLE_ADMOB_REFRESH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    from google_extras_mcp.server import MODULES

    with pytest.raises(SystemExit, match="No module"):
        build_server(None, MODULES)


def test_module_names():
    from google_extras_mcp.server import MODULES

    assert list(MODULES) == ["play", "keep", "contacts", "search-console", "analytics", "pagespeed",
                            "adsense", "admob"]


async def test_disabled_modules_are_skipped_even_if_configured(monkeypatch):
    monkeypatch.setenv("DISABLED_MODULES", "ping, Hello")
    called = []

    def spy(mcp):
        called.append(1)
        return ping_module(mcp)

    mcp = build_server(None, {"ping": spy, "hello": hello_module, "other": lambda m: "Other."})
    assert called == []
    async with Client(mcp) as c:
        assert await c.list_tools() == []
    assert mcp.instructions == "Other."


def test_unknown_disabled_module_is_an_error(monkeypatch):
    monkeypatch.setenv("DISABLED_MODULES", "analitycs")
    with pytest.raises(SystemExit, match="analitycs"):
        build_server(None, {"analytics": hello_module})
