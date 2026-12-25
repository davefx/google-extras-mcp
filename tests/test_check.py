"""google-extras-check: one light read per module, reported to a push monitor."""

from __future__ import annotations

import urllib.error
import urllib.parse

import pytest

from google_extras_mcp import check
from google_extras_mcp.server import MODULES


def module(result=None, error=None, calls=None, configured=True):
    """A module with a 'probe' tool that returns result, or raises the errors in turn."""
    errors = list(error or [])

    def setup(mcp):
        if not configured:
            return None

        @mcp.tool
        def probe() -> list[str]:
            if calls is not None:
                calls.append(1)
            if errors:
                raise RuntimeError(errors.pop(0))
            return result if result is not None else ["x"]

        return "Probe."

    return setup


PROBE = check.Probe("probe")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ("DISABLED_MODULES", "HEALTH_PUSH_URL", "DATA_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(check, "RETRY_DELAY", 0)


def test_every_module_has_a_probe():
    assert set(check.PROBES) == set(MODULES)


async def test_probes_are_real_read_tools(monkeypatch, tmp_path):
    """Every probe names a tool its module registers, with valid arguments."""
    from fastmcp import Client, FastMCP

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    for name in ("GOOGLE_EMAIL", "GOOGLE_MASTER_TOKEN", "GOOGLE_OAUTH_CLIENT_ID", "GOOGLE_OAUTH_CLIENT_SECRET",
                 "GOOGLE_CONTACTS_REFRESH_TOKEN", "GOOGLE_SEARCH_CONSOLE_REFRESH_TOKEN",
                 "GOOGLE_ANALYTICS_REFRESH_TOKEN", "GOOGLE_PAGESPEED_API_KEY", "GOOGLE_PLAY_REFRESH_TOKEN",
                 "GOOGLE_ADSENSE_REFRESH_TOKEN", "GOOGLE_ADMOB_REFRESH_TOKEN"):
        monkeypatch.setenv(name, "x")
    for name, setup in MODULES.items():
        mcp = FastMCP("t")
        assert setup(mcp)
        async with Client(mcp) as c:
            tools = {t.name: t for t in await c.list_tools()}
        probe = check.PROBES[name]
        assert probe.tool in tools, name
        assert probe.tool.startswith(("list_", "crux_")), name
        assert set(probe.args) <= set(tools[probe.tool].input_schema.get("properties", {})), name


async def test_reports_ok_failed_and_unconfigured():
    results = await check.run_checks(
        {"a": module(), "b": module(error=["revoked"] * 9), "c": module(configured=False)},
        {"a": PROBE, "b": PROBE, "c": PROBE})
    assert results["a"] is None
    assert "revoked" in results["b"]
    assert "c" not in results


async def test_a_passing_error_is_retried():
    calls = []
    results = await check.run_checks({"a": module(error=["503"], calls=calls)}, {"a": PROBE})
    assert results == {"a": None}
    assert len(calls) == 2


async def test_empty_answer_fails_only_where_something_is_expected():
    mods = {"a": module(result=[]), "b": module(result=[])}
    results = await check.run_checks(mods, {"a": check.Probe("probe", not_empty=True), "b": PROBE})
    assert "empty" in results["a"]
    assert results["b"] is None


async def test_disabled_modules_are_not_checked(monkeypatch):
    monkeypatch.setenv("DISABLED_MODULES", "A")
    calls = []
    assert await check.run_checks({"a": module(calls=calls)}, {"a": PROBE}) == {}
    assert calls == []


def test_keep_state_is_copied_not_shared(monkeypatch, tmp_path):
    (tmp_path / "keep_state.json").write_text("{}")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    with check.private_data_dir():
        import os
        from pathlib import Path

        copy = Path(os.environ["DATA_DIR"])
        assert copy != tmp_path
        assert (copy / "keep_state.json").read_text() == "{}"
        (copy / "keep_state.json").write_text("changed")
    assert (tmp_path / "keep_state.json").read_text() == "{}"
    assert not copy.exists()
    assert os.environ["DATA_DIR"] == str(tmp_path)


# -- push ------------------------------------------------------------------


@pytest.fixture
def pushed(monkeypatch):
    urls = []

    class Answer:
        def read(self):
            return b'{"ok":true}'

    def urlopen(req, timeout=None):
        # POST, so that no cache in front of the monitor answers for it; and not
        # urllib's own User-Agent, which Cloudflare may reject.
        assert req.get_method() == "POST"
        assert req.get_header("User-agent") == "google-extras-check"
        urls.append(req.full_url)
        return Answer()

    monkeypatch.setattr(check.urllib.request, "urlopen", urlopen)
    return urls


def query(url):
    return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))


def test_push_up_drops_the_sample_query(pushed):
    check.push("https://kuma.example/api/push/abc?status=up&msg=OK&ping=", {"keep": None, "play": None})
    assert pushed[0].startswith("https://kuma.example/api/push/abc?")
    assert query(pushed[0]) == {"status": "up", "msg": "OK: keep, play"}


def test_push_down_names_modules_but_not_error_details(pushed):
    check.push("https://kuma.example/api/push/abc", {"keep": None, "play": "secret detail"})
    assert query(pushed[0]) == {"status": "down", "msg": "Failing: play"}


def run_main(monkeypatch, results):
    async def fake(*_):
        return results
    monkeypatch.setattr(check, "run_checks", fake)
    check.main()


def test_main_ok(monkeypatch, pushed):
    monkeypatch.setenv("HEALTH_PUSH_URL", "https://kuma.example/api/push/abc")
    run_main(monkeypatch, {"keep": None})
    assert query(pushed[0])["status"] == "up"


def test_main_without_push_url_only_prints(monkeypatch, pushed, capsys):
    run_main(monkeypatch, {"keep": None})
    assert pushed == []
    assert "keep: OK" in capsys.readouterr().out


def test_main_failure_exits_non_zero(monkeypatch, pushed, capsys):
    monkeypatch.setenv("HEALTH_PUSH_URL", "https://kuma.example/api/push/abc")
    with pytest.raises(SystemExit) as e:
        run_main(monkeypatch, {"keep": None, "play": "revoked"})
    assert e.value.code == 1
    assert query(pushed[0])["status"] == "down"
    assert "play: FAILED: revoked" in capsys.readouterr().out


def test_nothing_checked_is_a_failure(monkeypatch, pushed):
    monkeypatch.setenv("HEALTH_PUSH_URL", "https://kuma.example/api/push/abc")
    with pytest.raises(SystemExit):
        run_main(monkeypatch, {})
    assert query(pushed[0]) == {"status": "down", "msg": "No module is configured"}


def test_push_error_hides_the_url(monkeypatch):
    def urlopen(url, timeout=None):
        raise urllib.error.URLError("no route")
    monkeypatch.setattr(check.urllib.request, "urlopen", urlopen)
    monkeypatch.setenv("HEALTH_PUSH_URL", "https://kuma.example/api/push/abc")
    with pytest.raises(SystemExit) as e:
        run_main(monkeypatch, {"keep": None})
    assert "push" in str(e.value) and "abc" not in str(e.value)
