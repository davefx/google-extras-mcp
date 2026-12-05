"""The contacts token helper must not assume anyone's redirect URI."""

from __future__ import annotations

import sys
import urllib.parse

import pytest

from google_extras_mcp.contacts import get_token as get_contacts_token


@pytest.fixture
def env_file(tmp_path):
    path = tmp_path / "contacts-mcp.env"
    path.write_text("GOOGLE_OAUTH_CLIENT_ID=cid\nGOOGLE_OAUTH_CLIENT_SECRET=secret\n")
    return path


def run(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["google-extras-contacts-token", *args])
    get_contacts_token.main()


def redirect_of(url: str) -> str:
    return urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["redirect_uri"][0]


def test_redirect_is_required(monkeypatch, env_file):
    monkeypatch.delenv("CONTACTS_REDIRECT_URI", raising=False)
    with pytest.raises(SystemExit, match="redirect"):
        run(monkeypatch, "authurl", "--env", str(env_file))


def test_redirect_from_argument(monkeypatch, env_file, capsys):
    monkeypatch.delenv("CONTACTS_REDIRECT_URI", raising=False)
    run(monkeypatch, "authurl", "--env", str(env_file), "--redirect", "https://example.com/cb")
    assert redirect_of(capsys.readouterr().out.strip()) == "https://example.com/cb"


def test_redirect_from_environment(monkeypatch, env_file, capsys):
    monkeypatch.setenv("CONTACTS_REDIRECT_URI", "https://example.org/back")
    run(monkeypatch, "authurl", "--env", str(env_file))
    assert redirect_of(capsys.readouterr().out.strip()) == "https://example.org/back"
