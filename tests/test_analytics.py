"""Google Analytics (GA4) client and MCP tools, against a fake Admin + Data API."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError

from google_extras_mcp import google_api
from google_extras_mcp.analytics import (
    ADMIN_BASE,
    DATA_BASE,
    AnalyticsClient,
    register_analytics,
    resolve_property,
    setup,
)
from google_extras_mcp.google_api import TOKEN_URL

SUMMARIES = [
    {"accountSummaries": [
        {"account": "accounts/1", "displayName": "DaveFX",
         "propertySummaries": [
             {"property": "properties/111", "displayName": "davefx.com", "propertyType": "PROPERTY_TYPE_ORDINARY"},
             {"property": "properties/112", "displayName": "Cuéntamo web", "propertyType": "PROPERTY_TYPE_ORDINARY"},
         ]},
     ], "nextPageToken": "p2"},
    {"accountSummaries": [
        {"account": "accounts/2", "displayName": "Laudanza",
         "propertySummaries": [
             {"property": "properties/221", "displayName": "Laudanza app", "propertyType": "PROPERTY_TYPE_ORDINARY"},
             {"property": "properties/222", "displayName": "Laudanza docs", "propertyType": "PROPERTY_TYPE_ORDINARY"},
         ]},
     ]},
]

REPORT = {
    "dimensionHeaders": [{"name": "pagePath"}],
    "metricHeaders": [{"name": "activeUsers", "type": "TYPE_INTEGER"},
                      {"name": "engagementRate", "type": "TYPE_FLOAT"}],
    "rows": [
        {"dimensionValues": [{"value": "/es/"}], "metricValues": [{"value": "120"}, {"value": "0.61234"}]},
        {"dimensionValues": [{"value": "/es/blog/"}], "metricValues": [{"value": "45"}, {"value": "0.5"}]},
    ],
    "totals": [{"dimensionValues": [{"value": "RESERVED_TOTAL"}],
                "metricValues": [{"value": "165"}, {"value": "0.58"}]}],
    "rowCount": 2,
}

METADATA = {
    "dimensions": [
        {"apiName": "pagePath", "uiName": "Page path", "description": "The page path.", "category": "Page / screen"},
        {"apiName": "country", "uiName": "Country", "description": "Country of the user.", "category": "Geography"},
    ],
    "metrics": [
        {"apiName": "activeUsers", "uiName": "Active users", "description": "Distinct users.", "category": "User", "type": "TYPE_INTEGER"},
        {"apiName": "sessions", "uiName": "Sessions", "description": "Sessions started.", "category": "Session", "type": "TYPE_INTEGER"},
    ],
}


class FakeResponse(io.BytesIO):
    pass


class FakeAnalyticsApi:
    def __init__(self):
        self.calls: list[tuple[str, str, dict, dict | None]] = []
        self.token_requests = 0

    def __call__(self, req, data=None, timeout=None):
        if isinstance(req, str):
            assert req == TOKEN_URL
            self.token_requests += 1
            return FakeResponse(json.dumps({"access_token": "at", "expires_in": 3600}).encode())

        assert req.get_header("Authorization") == "Bearer at"
        url = urllib.parse.urlparse(req.full_url)
        base = f"{url.scheme}://{url.netloc}"
        query = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        body = json.loads(req.data) if req.data else None
        method = req.get_method()
        self.calls.append((method, base + url.path, query, body))

        def ok(payload):
            return FakeResponse(json.dumps(payload).encode())

        if base + url.path == ADMIN_BASE + "/accountSummaries":
            return ok(SUMMARIES[1] if query.get("pageToken") == "p2" else SUMMARIES[0])
        if base == DATA_BASE.split("/v1beta")[0]:
            path = url.path.removeprefix("/v1beta/")
            if path.endswith(":runReport"):
                return ok(REPORT)
            if path.endswith(":runRealtimeReport"):
                return ok({"dimensionHeaders": [{"name": "country"}],
                           "metricHeaders": [{"name": "activeUsers", "type": "TYPE_INTEGER"}],
                           "rows": [{"dimensionValues": [{"value": "Spain"}], "metricValues": [{"value": "3"}]}],
                           "rowCount": 1})
            if path.endswith("/metadata"):
                return ok(METADATA)
        raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, io.BytesIO(b"not found"))


@pytest.fixture
def api(monkeypatch):
    fake = FakeAnalyticsApi()
    monkeypatch.setattr(google_api.urllib.request, "urlopen", fake)
    return fake


@pytest.fixture
def client(api):
    return AnalyticsClient("cid", "secret", "refresh")


@pytest.fixture
def server(client):
    mcp = FastMCP("test")
    register_analytics(mcp, client)
    return mcp


async def call(server, tool, **args):
    async with Client(server) as c:
        return (await c.call_tool(tool, args)).data


# --------------------------------------------------------------------------
# Choosing the property
# --------------------------------------------------------------------------

PROPS = [
    {"property_id": "111", "name": "davefx.com", "account": "DaveFX"},
    {"property_id": "112", "name": "Cuéntamo web", "account": "DaveFX"},
    {"property_id": "221", "name": "Laudanza app", "account": "Laudanza"},
    {"property_id": "222", "name": "Laudanza docs", "account": "Laudanza"},
]


@pytest.mark.parametrize("given, expected", [
    ("111", "111"),
    ("properties/112", "112"),
    ("davefx.com", "111"),
    ("DAVEFX.COM", "111"),
    ("cuentamo", "112"),
    ("laudanza app", "221"),
])
def test_resolve_property(given, expected):
    assert resolve_property(PROPS, given) == expected


def test_resolve_property_ambiguous():
    with pytest.raises(ToolError, match="matches several"):
        resolve_property(PROPS, "laudanza")


def test_resolve_property_unknown():
    with pytest.raises(ToolError, match="No Google Analytics property"):
        resolve_property(PROPS, "hermaily")


def test_an_unlisted_numeric_id_is_used_as_is():
    assert resolve_property(PROPS, "999") == "999"


# --------------------------------------------------------------------------
# Tools
# --------------------------------------------------------------------------


async def test_tool_list(server):
    async with Client(server) as c:
        names = {t.name for t in await c.list_tools()}
    assert names == {"list_analytics_properties", "run_report", "run_realtime_report", "get_analytics_fields"}


async def test_list_properties_follows_pages(server, api):
    data = await call(server, "list_analytics_properties")
    assert data == PROPS
    assert sum(1 for c in api.calls if c[1].endswith("/accountSummaries")) == 2


async def test_properties_are_cached(server, api):
    await call(server, "list_analytics_properties")
    await call(server, "run_report", property="davefx.com")
    assert sum(1 for c in api.calls if c[1].endswith("/accountSummaries")) == 2


async def test_run_report_defaults(server, api):
    data = await call(server, "run_report", property="davefx.com")
    method, url, _, body = api.calls[-1]
    assert (method, url) == ("POST", DATA_BASE + "/properties/111:runReport")
    assert body["dateRanges"] == [{"startDate": "28daysAgo", "endDate": "today"}]
    assert body["metrics"] == [{"name": "activeUsers"}, {"name": "sessions"}, {"name": "screenPageViews"}]
    assert "dimensions" not in body
    assert body["limit"] == 25
    assert body["metricAggregations"] == ["TOTAL"]
    assert body["orderBys"] == [{"metric": {"metricName": "activeUsers"}, "desc": True}]
    assert data["property_id"] == "111"


async def test_run_report_rows_are_typed(server):
    data = await call(server, "run_report", property="111", dimensions=["pagePath"],
                      metrics=["activeUsers", "engagementRate"])
    assert data["rows"] == [
        {"pagePath": "/es/", "activeUsers": 120, "engagementRate": 0.6123},
        {"pagePath": "/es/blog/", "activeUsers": 45, "engagementRate": 0.5},
    ]
    assert data["totals"] == {"activeUsers": 165, "engagementRate": 0.58}
    assert data["row_count"] == 2


async def test_run_report_filters_order_and_paging(server, api):
    await call(server, "run_report", property="111", dimensions=["pagePath", "country"],
               metrics=["sessions"], start_date="2026-11-01", end_date="yesterday",
               filters=[{"dimension": "pagePath", "value": "/es/", "match": "begins_with"},
                        {"dimension": "country", "value": "Spain"}],
               order_by="pagePath", ascending=True, limit=500, offset=25)
    body = api.calls[-1][3]
    assert body["dateRanges"] == [{"startDate": "2026-11-01", "endDate": "yesterday"}]
    assert body["dimensions"] == [{"name": "pagePath"}, {"name": "country"}]
    assert body["dimensionFilter"] == {"andGroup": {"expressions": [
        {"filter": {"fieldName": "pagePath",
                    "stringFilter": {"matchType": "BEGINS_WITH", "value": "/es/", "caseSensitive": False}}},
        {"filter": {"fieldName": "country",
                    "stringFilter": {"matchType": "EXACT", "value": "Spain", "caseSensitive": False}}},
    ]}}
    assert body["orderBys"] == [{"dimension": {"dimensionName": "pagePath"}, "desc": False}]
    assert body["limit"] == 500 and body["offset"] == 25


async def test_run_report_single_filter_is_not_wrapped(server, api):
    await call(server, "run_report", property="111", dimensions=["pagePath"],
               filters=[{"dimension": "pagePath", "value": "blog", "match": "contains"}])
    assert api.calls[-1][3]["dimensionFilter"] == {"filter": {
        "fieldName": "pagePath",
        "stringFilter": {"matchType": "CONTAINS", "value": "blog", "caseSensitive": False}}}


@pytest.mark.parametrize("args, message", [
    ({"start_date": "01/11/2026"}, "start_date"),
    ({"end_date": "last week"}, "end_date"),
    ({"metrics": []}, "at least one metric"),
    ({"filters": [{"dimension": "country", "value": "Spain", "match": "regex"}]}, "match"),
    ({"filters": [{"value": "Spain"}]}, "dimension"),
    ({"order_by": "country"}, "order_by"),
])
async def test_run_report_rejects_bad_arguments(server, args, message):
    async with Client(server) as c:
        with pytest.raises(ToolError, match=message):
            await c.call_tool("run_report", {"property": "111", **args})


async def test_limit_is_capped(server, api):
    await call(server, "run_report", property="111", limit=10**9)
    assert api.calls[-1][3]["limit"] == 100000


async def test_realtime_report(server, api):
    data = await call(server, "run_realtime_report", property="davefx.com", dimensions=["country"])
    method, url, _, body = api.calls[-1]
    assert (method, url) == ("POST", DATA_BASE + "/properties/111:runRealtimeReport")
    assert body == {"metrics": [{"name": "activeUsers"}], "dimensions": [{"name": "country"}], "limit": 25}
    assert data["rows"] == [{"country": "Spain", "activeUsers": 3}]


async def test_fields_search(server, api):
    data = await call(server, "get_analytics_fields", property="111", search="user")
    assert api.calls[-1][1] == DATA_BASE + "/properties/111/metadata"
    assert data == {
        "dimensions": [{"name": "country", "ui_name": "Country", "category": "Geography",
                        "description": "Country of the user."}],
        "metrics": [{"name": "activeUsers", "ui_name": "Active users", "category": "User",
                     "description": "Distinct users."}],
    }


async def test_fields_without_search_lists_names_only(server):
    data = await call(server, "get_analytics_fields", property="111")
    assert data == {"dimensions": ["pagePath", "country"], "metrics": ["activeUsers", "sessions"]}


# --------------------------------------------------------------------------
# Module entry point
# --------------------------------------------------------------------------


def configure(monkeypatch, refresh="refresh"):
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "cid")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "secret")
    if refresh:
        monkeypatch.setenv("GOOGLE_ANALYTICS_REFRESH_TOKEN", refresh)
    else:
        monkeypatch.delenv("GOOGLE_ANALYTICS_REFRESH_TOKEN", raising=False)


async def test_setup_adds_tools_when_configured(monkeypatch, api):
    configure(monkeypatch)
    mcp = FastMCP("test")
    assert "Google Analytics" in setup(mcp)
    async with Client(mcp) as c:
        assert "run_report" in {t.name for t in await c.list_tools()}


async def test_setup_without_refresh_token_adds_nothing(monkeypatch):
    configure(monkeypatch, refresh=None)
    assert setup(FastMCP("test")) is None
