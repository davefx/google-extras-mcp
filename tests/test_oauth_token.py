"""The OAuth token helper: one refresh token per module, stored in the env file."""

from __future__ import annotations

import io
import json
import sys
import urllib.parse

import pytest

from google_extras_mcp import oauth_token


@pytest.fixture
def env_file(tmp_path):
    path = tmp_path / "server.env"
    path.write_text("GOOGLE_OAUTH_CLIENT_ID=cid\nGOOGLE_OAUTH_CLIENT_SECRET=secret\n"
                    "GOOGLE_CONTACTS_REFRESH_TOKEN=old-contacts\n")
    return path


def run(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["google-extras-oauth-token", *args])
    oauth_token.main()


def query_of(url: str) -> dict:
    return {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(url).query).items()}


def test_module_is_required(monkeypatch, env_file):
    with pytest.raises(SystemExit):
        run(monkeypatch, "authurl", "--env", str(env_file), "--redirect", "https://e.com/")


def test_search_console_scope(monkeypatch, env_file, capsys):
    run(monkeypatch, "authurl", "search-console", "--env", str(env_file), "--redirect", "https://e.com/")
    q = query_of(capsys.readouterr().out.strip())
    assert q["scope"] == "https://www.googleapis.com/auth/webmasters"
    assert q["access_type"] == "offline" and q["prompt"] == "consent"
    assert q["client_id"] == "cid" and q["redirect_uri"] == "https://e.com/"


def test_contacts_scope(monkeypatch, env_file, capsys):
    run(monkeypatch, "authurl", "contacts", "--env", str(env_file), "--redirect", "https://e.com/")
    assert query_of(capsys.readouterr().out.strip())["scope"] == "https://www.googleapis.com/auth/contacts"


def test_redirect_from_generic_environment_variable(monkeypatch, env_file, capsys):
    monkeypatch.delenv("CONTACTS_REDIRECT_URI", raising=False)
    monkeypatch.setenv("OAUTH_REDIRECT_URI", "https://example.net/cb")
    run(monkeypatch, "authurl", "search-console", "--env", str(env_file))
    assert query_of(capsys.readouterr().out.strip())["redirect_uri"] == "https://example.net/cb"


def test_exchange_stores_the_module_token_and_keeps_the_others(monkeypatch, env_file, capsys):
    sent = {}

    def fake_urlopen(url, data=None, timeout=None):
        sent.update(urllib.parse.parse_qs(data.decode()))
        return io.BytesIO(json.dumps({"access_token": "a", "refresh_token": "new-sc"}).encode())

    monkeypatch.setattr(oauth_token.urllib.request, "urlopen", fake_urlopen)
    run(monkeypatch, "exchange", "search-console", "the-code", "--env", str(env_file),
        "--redirect", "https://e.com/")
    assert sent["code"] == ["the-code"] and sent["grant_type"] == ["authorization_code"]
    text = env_file.read_text()
    assert "GOOGLE_SEARCH_CONSOLE_REFRESH_TOKEN=new-sc" in text
    assert "GOOGLE_CONTACTS_REFRESH_TOKEN=old-contacts" in text
    assert "new-sc" not in capsys.readouterr().out


def test_analytics_scope(monkeypatch, env_file, capsys):
    run(monkeypatch, "authurl", "analytics", "--env", str(env_file), "--redirect", "https://e.com/")
    assert query_of(capsys.readouterr().out.strip())["scope"] == \
        "https://www.googleapis.com/auth/analytics.readonly"
