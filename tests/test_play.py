"""Google Play client and MCP tools, against fake Publisher + Reporting APIs."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError

from google_extras_mcp import google_api, oauth_token
from google_extras_mcp.google_api import TOKEN_URL
from google_extras_mcp.play import (
    PUBLISHER_BASE,
    REPORTING_BASE,
    PlayClient,
    register_play,
    resolve_app,
    setup,
)

APPS = [
    {"apps": [{"name": "apps/com.davefx.photowidget", "packageName": "com.davefx.photowidget",
               "displayName": "DFX Photo Widget"}], "nextPageToken": "p2"},
    {"apps": [{"name": "apps/com.davefx.laudanza", "packageName": "com.davefx.laudanza",
               "displayName": "Laudanza"},
              {"name": "apps/com.davefx.laudanza.beta", "packageName": "com.davefx.laudanza.beta",
               "displayName": "Laudanza Beta"}]},
]

REVIEWS = {"reviews": [
    {"reviewId": "r1", "authorName": "Ana",
     "comments": [{"userComment": {"text": "\tNo carga las fotos", "starRating": 2,
                                   "lastModified": {"seconds": "1764990000"}, "reviewerLanguage": "es",
                                   "device": "a52", "androidOsVersion": 34, "appVersionCode": 41,
                                   "appVersionName": "4.1", "thumbsUpCount": 3}}]},
    {"reviewId": "r2", "authorName": "Bob",
     "comments": [{"userComment": {"text": "Great widget", "starRating": 5,
                                   "lastModified": {"seconds": "1764900000"}}},
                  {"developerComment": {"text": "Thanks!", "lastModified": {"seconds": "1764950000"}}}]},
]}

FRESHNESS = {"freshnessInfo": {"freshnesses": [
    {"aggregationPeriod": "HOURLY", "latestEndTime": {"year": 2026, "month": 12, "day": 5, "hours": 7,
                                                       "timeZone": {"id": "America/Los_Angeles"}}},
    {"aggregationPeriod": "DAILY", "latestEndTime": {"year": 2026, "month": 12, "day": 5,
                                                      "timeZone": {"id": "America/Los_Angeles"}}},
]}}


def day(d, month=12):
    return {"year": 2026, "month": month, "day": d, "timeZone": {"id": "America/Los_Angeles"}}


def metric_row(d, rate, users, version=None, kind="crash"):
    row = {"aggregationPeriod": "DAILY", "startTime": day(d),
           "metrics": [{"metric": f"{kind}Rate", "decimalValue": {"value": str(rate)}},
                       {"metric": f"userPerceived{kind.capitalize()}Rate", "decimalValue": {"value": str(rate / 2)}},
                       {"metric": "distinctUsers", "decimalValue": {"value": str(users)}}]}
    if version:
        row["dimensions"] = [{"dimension": "versionCode", "stringValue": version}]
    return row


ISSUES = {"errorIssues": [
    {"name": "apps/com.davefx.photowidget/errorIssues/a", "type": "ANR", "cause": "Input dispatching timed out",
     "location": "com.davefx.Main.onCreate", "errorReportCount": "4", "distinctUsers": "3",
     "lastErrorReportTime": "2026-12-04T10:00:00Z", "firstAppVersion": {"versionCode": "39"},
     "lastAppVersion": {"versionCode": "41"}, "issueUri": "https://play.google.com/console/x"},
    {"name": "apps/com.davefx.photowidget/errorIssues/b", "type": "CRASH", "cause": "java.lang.NullPointerException",
     "location": "com.davefx.Widget.update", "errorReportCount": "17", "distinctUsers": "9",
     "lastErrorReportTime": "2026-12-05T10:00:00Z"},
]}

TRACKS = {"tracks": [
    {"track": "production", "releases": [
        {"name": "4.1", "versionCodes": ["41"], "status": "completed",
         "releaseNotes": [{"language": "es-ES", "text": "Arreglos"}]}]},
    {"track": "beta", "releases": [
        {"name": "4.2", "versionCodes": ["42"], "status": "inProgress", "userFraction": 0.2}]},
]}


class FakeResponse(io.BytesIO):
    pass


class FakePlayApi:
    def __init__(self):
        self.calls: list[tuple[str, str, dict, dict | None]] = []
        self.metric_rows: list[dict] = [metric_row(3, 0.01, 100), metric_row(4, 0.03, 300)]

    def __call__(self, req, data=None, timeout=None):
        if isinstance(req, str):
            assert req == TOKEN_URL
            return FakeResponse(json.dumps({"access_token": "at", "expires_in": 3600}).encode())
        url = urllib.parse.urlparse(req.full_url)
        base = f"{url.scheme}://{url.netloc}{url.path}"
        query = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        body = json.loads(req.data) if req.data else None
        method = req.get_method()
        self.calls.append((method, base, query, body))
        pub = PUBLISHER_BASE + "/applications/com.davefx.photowidget"
        rep = REPORTING_BASE + "/apps/com.davefx.photowidget"

        def ok(obj):
            return FakeResponse(json.dumps(obj).encode())

        if base == REPORTING_BASE + "/apps:search":
            return ok(APPS[1] if query.get("pageToken") == "p2" else APPS[0])
        if base == pub + "/reviews" and method == "GET":
            return ok(REVIEWS)
        if base == pub + "/reviews/r1:reply" and method == "POST":
            return ok({"result": {"replyText": body["replyText"], "lastEdited": {"seconds": "1765000000"}}})
        if base in (rep + "/crashRateMetricSet", rep + "/anrRateMetricSet") and method == "GET":
            return ok(FRESHNESS)
        if base in (rep + "/crashRateMetricSet:query", rep + "/anrRateMetricSet:query"):
            return ok({"rows": self.metric_rows})
        if base == rep + "/errorIssues:search":
            return ok(ISSUES)
        if base == pub + "/edits" and method == "POST":
            return ok({"id": "e1"})
        if base == pub + "/edits/e1/tracks":
            return ok(TRACKS)
        if base == pub + "/edits/e1" and method == "DELETE":
            return FakeResponse(b"")
        raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, io.BytesIO(b"not found"))


@pytest.fixture
def api(monkeypatch):
    fake = FakePlayApi()
    monkeypatch.setattr(google_api.urllib.request, "urlopen", fake)
    return fake


@pytest.fixture
def server(api):
    mcp = FastMCP("test")
    register_play(mcp, PlayClient("cid", "secret", "refresh"))
    return mcp


async def call(server, tool, **args):
    async with Client(server) as c:
        return (await c.call_tool(tool, args)).data


async def test_tool_list(server):
    async with Client(server) as c:
        names = {t.name for t in await c.list_tools()}
    assert names == {"list_play_apps", "list_reviews", "reply_to_review", "get_vitals",
                     "list_error_issues", "list_releases"}


# ---- Apps --------------------------------------------------------------------


async def test_list_apps_is_paginated(server):
    apps = await call(server, "list_play_apps")
    assert [a["package_name"] for a in apps] == [
        "com.davefx.photowidget", "com.davefx.laudanza", "com.davefx.laudanza.beta"]
    assert apps[0]["name"] == "DFX Photo Widget"


APP_LIST = [{"package_name": "com.davefx.photowidget", "name": "DFX Photo Widget"},
            {"package_name": "com.davefx.laudanza", "name": "Laudanza"},
            {"package_name": "com.davefx.laudanza.beta", "name": "Laudanza Beta"}]


def test_resolve_app_by_package_or_name():
    assert resolve_app(APP_LIST, "com.davefx.laudanza") == "com.davefx.laudanza"
    assert resolve_app(APP_LIST, "photo widget") == "com.davefx.photowidget"
    assert resolve_app(APP_LIST, "laudanza") == "com.davefx.laudanza"  # exact name wins
    with pytest.raises(ToolError, match="several"):
        resolve_app(APP_LIST, "lauda")
    with pytest.raises(ToolError, match="No Google Play app"):
        resolve_app(APP_LIST, "kryptica")


def test_unknown_package_name_is_used_as_is():
    # The Reporting API only lists apps with vitals data; a package name is trusted.
    assert resolve_app(APP_LIST, "com.example.other") == "com.example.other"


# ---- Reviews -----------------------------------------------------------------


async def test_list_reviews(server, api):
    reviews = await call(server, "list_reviews", app="photo widget", translation_language="es")
    method, base, query, _ = api.calls[-1]
    assert base == PUBLISHER_BASE + "/applications/com.davefx.photowidget/reviews"
    assert query["translationLanguage"] == "es"
    first = reviews[0]
    assert first["review_id"] == "r1" and first["author"] == "Ana"
    assert first["rating"] == 2 and first["text"] == "No carga las fotos"
    assert first["app_version"] == "4.1" and first["device"] == "a52"
    assert first["date"] == "2025-12-06T03:00:00Z"
    assert "reply" not in first
    assert reviews[1]["reply"]["text"] == "Thanks!"


async def test_list_unanswered_reviews(server):
    reviews = await call(server, "list_reviews", app="com.davefx.photowidget", unanswered_only=True)
    assert [r["review_id"] for r in reviews] == ["r1"]


async def test_reply_to_review(server, api):
    data = await call(server, "reply_to_review", app="com.davefx.photowidget", review_id="r1",
                      text="Gracias, Ana. Lo arreglamos en la 4.2.")
    method, base, _, body = api.calls[-1]
    assert (method, base) == ("POST", PUBLISHER_BASE + "/applications/com.davefx.photowidget/reviews/r1:reply")
    assert body == {"replyText": "Gracias, Ana. Lo arreglamos en la 4.2."}
    assert data["replied"] == "r1" and data["text"].startswith("Gracias")


async def test_reply_is_limited_to_350_characters(server, api):
    async with Client(server) as c:
        with pytest.raises(ToolError, match="350"):
            await c.call_tool("reply_to_review", {"app": "com.davefx.photowidget", "review_id": "r1",
                                                  "text": "x" * 351})
    assert not any(c[0] == "POST" for c in api.calls)


async def test_empty_reply_is_rejected(server):
    async with Client(server) as c:
        with pytest.raises(ToolError, match="empty"):
            await c.call_tool("reply_to_review", {"app": "com.davefx.photowidget", "review_id": "r1", "text": "  "})


# ---- Vitals ------------------------------------------------------------------


async def test_vitals_daily_crash_rate(server, api):
    data = await call(server, "get_vitals", app="com.davefx.photowidget", days=7)
    _, base, _, body = api.calls[-1]
    assert base == REPORTING_BASE + "/apps/com.davefx.photowidget/crashRateMetricSet:query"
    spec = body["timelineSpec"]
    assert spec["aggregationPeriod"] == "DAILY"
    assert spec["endTime"] == day(5)
    assert spec["startTime"] == day(28, month=11)
    assert body["metrics"] == ["crashRate", "userPerceivedCrashRate", "distinctUsers"]
    assert data["rows"][0] == {"date": "2026-12-03", "crash_rate": 0.01,
                               "user_perceived_crash_rate": 0.005, "distinct_users": 100}
    # Period figure: rates weighted by users.
    assert data["summary"]["crash_rate"] == pytest.approx(0.025)
    assert data["summary"]["user_days"] == 400


async def test_vitals_by_version_are_summarised_per_value(server, api):
    api.metric_rows = [metric_row(3, 0.02, 100, "41"), metric_row(4, 0.04, 100, "41"),
                       metric_row(3, 0.0, 50, "40")]
    data = await call(server, "get_vitals", app="com.davefx.photowidget", kind="crash", dimension="versionCode")
    body = api.calls[-1][3]
    assert body["dimensions"] == ["versionCode"]
    by = {r["versionCode"]: r for r in data["by_versionCode"]}
    assert by["41"]["crash_rate"] == pytest.approx(0.03) and by["41"]["user_days"] == 200
    assert by["40"]["crash_rate"] == 0
    assert "rows" not in data


async def test_vitals_anr(server, api):
    api.metric_rows = [metric_row(4, 0.002, 10, kind="anr")]
    data = await call(server, "get_vitals", app="com.davefx.photowidget", kind="anr")
    assert api.calls[-1][1].endswith("/anrRateMetricSet:query")
    assert data["rows"][0]["anr_rate"] == 0.002


async def test_vitals_rejects_unknown_kind_and_dimension(server):
    async with Client(server) as c:
        with pytest.raises(ToolError, match="kind"):
            await c.call_tool("get_vitals", {"app": "com.davefx.photowidget", "kind": "battery"})
        with pytest.raises(ToolError, match="dimension"):
            await c.call_tool("get_vitals", {"app": "com.davefx.photowidget", "dimension": "colour"})


# ---- Errors and releases -----------------------------------------------------


async def test_error_issues_most_reported_first(server, api):
    issues = await call(server, "list_error_issues", app="com.davefx.photowidget")
    assert [i["type"] for i in issues] == ["CRASH", "ANR"]
    assert issues[0]["reports"] == 17 and issues[0]["users"] == 9
    assert issues[1]["versions"] == "39-41"


async def test_error_issues_filter_by_type(server, api):
    await call(server, "list_error_issues", app="com.davefx.photowidget", type="crash")
    assert api.calls[-1][2]["filter"] == "errorIssueType = CRASH"


async def test_list_releases_uses_a_throwaway_edit(server, api):
    tracks = await call(server, "list_releases", app="com.davefx.photowidget")
    methods = [(c[0], c[1].rsplit("/", 2)[-2:]) for c in api.calls]
    assert methods[-1][0] == "DELETE"  # the edit is discarded, nothing is committed
    assert not any("commit" in c[1] for c in api.calls)
    assert tracks[0] == {"track": "production", "releases": [
        {"name": "4.1", "version_codes": ["41"], "status": "completed",
         "notes": {"es-ES": "Arreglos"}}]}
    assert tracks[1]["releases"][0]["user_fraction"] == 0.2


# ---- Setup and token ---------------------------------------------------------


async def test_setup_adds_tools_when_configured(monkeypatch, api):
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "cid")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "secret")
    monkeypatch.setenv("GOOGLE_PLAY_REFRESH_TOKEN", "refresh")
    mcp = FastMCP("test")
    assert "Google Play" in setup(mcp)
    async with Client(mcp) as c:
        assert "reply_to_review" in {t.name for t in await c.list_tools()}


def test_setup_without_refresh_token_adds_nothing(monkeypatch):
    monkeypatch.delenv("GOOGLE_PLAY_REFRESH_TOKEN", raising=False)
    assert setup(FastMCP("test")) is None


def test_token_helper_asks_for_both_play_scopes():
    scope, key = oauth_token.MODULES["play"]
    assert key == "GOOGLE_PLAY_REFRESH_TOKEN"
    assert scope.split()[:2] == ["https://www.googleapis.com/auth/androidpublisher",
                                 "https://www.googleapis.com/auth/playdeveloperreporting"]


async def test_vitals_without_rows_say_there_is_no_data(server, api):
    api.metric_rows = []
    data = await call(server, "get_vitals", app="com.davefx.photowidget")
    assert data["summary"] is None
    assert "too few users" in data["note"]
