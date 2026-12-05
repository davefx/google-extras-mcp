"""Search Console client and MCP tools, against a fake Search Console API."""

from __future__ import annotations

import datetime as dt
import io
import json
import urllib.error
import urllib.parse

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError

from google_extras_mcp import google_api
from google_extras_mcp.google_api import TOKEN_URL
from google_extras_mcp.search_console import (
    API_BASE,
    SearchConsoleClient,
    register_search_console,
    resolve_site,
    setup,
)

SITES = [
    {"siteUrl": "sc-domain:example.com", "permissionLevel": "siteOwner"},
    {"siteUrl": "https://blog.example.org/", "permissionLevel": "siteFullUser"},
    {"siteUrl": "https://blog.example.org/es/", "permissionLevel": "siteOwner"},
]


class FakeResponse(io.BytesIO):
    pass


class FakeSearchConsoleApi:
    """Routes urlopen calls; records them as (method, path, query, body)."""

    def __init__(self):
        self.calls: list[tuple[str, str, dict, dict | None]] = []
        self.token_requests = 0
        self.sitemaps = {
            "sc-domain:example.com": [{
                "path": "https://example.com/sitemap.xml",
                "lastSubmitted": "2026-11-01T10:00:00Z",
                "lastDownloaded": "2026-12-01T10:00:00Z",
                "isPending": False,
                "isSitemapsIndex": True,
                "warnings": "0",
                "errors": "1",
                "contents": [{"type": "web", "submitted": "120", "indexed": "0"}],
            }],
        }

    def __call__(self, req, data=None, timeout=None):
        if isinstance(req, str):
            assert req == TOKEN_URL
            self.token_requests += 1
            return FakeResponse(json.dumps({"access_token": "at", "expires_in": 3600}).encode())

        assert req.get_header("Authorization") == "Bearer at"
        url = urllib.parse.urlparse(req.full_url)
        # Keep the raw (still percent-encoded) path, as Google receives it.
        raw_path = req.full_url.split("?", 1)[0].removeprefix(API_BASE)
        query = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        body = json.loads(req.data) if req.data else None
        method = req.get_method()
        self.calls.append((method, raw_path, query, body))

        def ok(payload):
            return FakeResponse(json.dumps(payload).encode() if payload is not None else b"")

        if method == "GET" and raw_path == "/webmasters/v3/sites":
            return ok({"siteEntry": SITES})
        parts = raw_path.split("/")
        if raw_path.startswith("/webmasters/v3/sites/"):
            site = urllib.parse.unquote(parts[4])
            rest = parts[5:]
            if method == "POST" and rest == ["searchAnalytics", "query"]:
                return ok({"rows": [
                    {"keys": ["mcp server"], "clicks": 10, "impressions": 200,
                     "ctr": 0.05, "position": 3.456},
                    {"keys": ["keep api"], "clicks": 0, "impressions": 15,
                     "ctr": 0, "position": 12.0},
                ], "responseAggregationType": "byProperty"})
            if method == "GET" and rest == ["sitemaps"]:
                return ok({"sitemap": self.sitemaps.get(site, [])} if site in self.sitemaps else {})
            if method == "PUT" and len(rest) == 2 and rest[0] == "sitemaps":
                return ok(None)
        if method == "POST" and raw_path == "/v1/urlInspection/index:inspect":
            return ok({"inspectionResult": {
                "inspectionResultLink": "https://search.google.com/search-console/inspect?x",
                "indexStatusResult": {
                    "verdict": "PASS",
                    "coverageState": "Submitted and indexed",
                    "robotsTxtState": "ALLOWED",
                    "indexingState": "INDEXING_ALLOWED",
                    "pageFetchState": "SUCCESSFUL",
                    "lastCrawlTime": "2026-12-01T08:00:00Z",
                    "googleCanonical": body["inspectionUrl"],
                    "userCanonical": body["inspectionUrl"],
                },
            }})
        raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, io.BytesIO(b"not found"))


@pytest.fixture
def api(monkeypatch):
    fake = FakeSearchConsoleApi()
    monkeypatch.setattr(google_api.urllib.request, "urlopen", fake)
    return fake


@pytest.fixture
def client(api):
    return SearchConsoleClient("cid", "secret", "refresh")


@pytest.fixture
def server(client):
    mcp = FastMCP("test")
    register_search_console(mcp, client)
    return mcp


async def call(server, tool, **args):
    async with Client(server) as c:
        return (await c.call_tool(tool, args)).data


# --------------------------------------------------------------------------
# Choosing the property
# --------------------------------------------------------------------------

URLS = [s["siteUrl"] for s in SITES]


@pytest.mark.parametrize("given, expected", [
    ("sc-domain:example.com", "sc-domain:example.com"),
    ("https://blog.example.org/", "https://blog.example.org/"),
    ("example.com", "sc-domain:example.com"),
    ("https://example.com", "sc-domain:example.com"),
    ("www.example.com", "sc-domain:example.com"),
    ("blog.example.org", "https://blog.example.org/"),
    ("https://blog.example.org/es/post-1", "https://blog.example.org/es/"),
    ("https://blog.example.org/en/post-2", "https://blog.example.org/"),
    ("https://shop.example.com/cart", "sc-domain:example.com"),
])
def test_resolve_site(given, expected):
    assert resolve_site(URLS, given) == expected


@pytest.mark.parametrize("given, expected", [
    ("example.com", "sc-domain:example.com"),
    ("https://example.com/es/post", "https://example.com/"),
    ("http://www.example.com/x", "http://www.example.com/"),
])
def test_a_bare_host_prefers_its_domain_property(given, expected):
    urls = ["https://example.com/", "sc-domain:example.com", "http://www.example.com/"]
    assert resolve_site(urls, given) == expected


def test_resolve_site_unknown():
    with pytest.raises(ToolError, match="not one of your Search Console properties"):
        resolve_site(URLS, "other.net")


def test_resolve_site_does_not_match_a_suffix_of_another_domain():
    with pytest.raises(ToolError):
        resolve_site(URLS, "notexample.com")


# --------------------------------------------------------------------------
# Tools
# --------------------------------------------------------------------------


async def test_tool_list(server):
    async with Client(server) as c:
        names = {t.name for t in await c.list_tools()}
    assert names == {"list_sites", "search_analytics", "inspect_url", "list_sitemaps", "submit_sitemap"}


async def test_list_sites(server):
    data = await call(server, "list_sites")
    assert data == [
        {"site_url": "sc-domain:example.com", "permission": "siteOwner"},
        {"site_url": "https://blog.example.org/", "permission": "siteFullUser"},
        {"site_url": "https://blog.example.org/es/", "permission": "siteOwner"},
    ]


async def test_search_analytics_defaults(server, api):
    data = await call(server, "search_analytics", site="example.com")
    method, path, _, body = api.calls[-1]
    assert (method, path) == ("POST", "/webmasters/v3/sites/sc-domain%3Aexample.com/searchAnalytics/query")
    end = dt.date.fromisoformat(body["endDate"])
    start = dt.date.fromisoformat(body["startDate"])
    assert end == dt.date.today() and (end - start).days == 27
    assert body["dimensions"] == ["query"]
    assert body["type"] == "web"
    assert body["rowLimit"] == 25
    assert body["dataState"] == "all"
    assert "dimensionFilterGroups" not in body
    assert data["site_url"] == "sc-domain:example.com"
    assert data["start_date"] == body["startDate"] and data["end_date"] == body["endDate"]
    assert data["rows"] == [
        {"query": "mcp server", "clicks": 10, "impressions": 200, "ctr": 0.05, "position": 3.46},
        {"query": "keep api", "clicks": 0, "impressions": 15, "ctr": 0, "position": 12.0},
    ]


async def test_search_analytics_dimensions_filters_and_dates(server, api):
    await call(server, "search_analytics", site="https://blog.example.org/",
               dimensions=["page", "device"], start_date="2026-11-01", end_date="2026-11-30",
               query_contains="mcp", page_contains="/es/", country="esp", device="mobile",
               search_type="image", row_limit=5000, start_row=10)
    body = api.calls[-1][3]
    assert body["dimensions"] == ["page", "device"]
    assert (body["startDate"], body["endDate"]) == ("2026-11-01", "2026-11-30")
    assert body["type"] == "image"
    assert body["rowLimit"] == 5000 and body["startRow"] == 10
    assert body["dimensionFilterGroups"] == [{"filters": [
        {"dimension": "query", "operator": "contains", "expression": "mcp"},
        {"dimension": "page", "operator": "contains", "expression": "/es/"},
        {"dimension": "country", "operator": "equals", "expression": "esp"},
        {"dimension": "device", "operator": "equals", "expression": "MOBILE"},
    ]}]


async def test_search_analytics_totals_without_dimensions(server, api):
    data = await call(server, "search_analytics", site="example.com", dimensions=[])
    assert "dimensions" not in api.calls[-1][3]
    assert data["rows"][0] == {"clicks": 10, "impressions": 200, "ctr": 0.05, "position": 3.46}


@pytest.mark.parametrize("args, message", [
    ({"dimensions": ["keyword"]}, "Unknown dimension"),
    ({"search_type": "shopping"}, "search_type"),
    ({"device": "watch"}, "device"),
    ({"start_date": "01/11/2026"}, "YYYY-MM-DD"),
    ({"start_date": "2026-12-01", "end_date": "2026-11-01"}, "after"),
])
async def test_search_analytics_rejects_bad_arguments(server, args, message):
    async with Client(server) as c:
        with pytest.raises(ToolError, match=message):
            await c.call_tool("search_analytics", {"site": "example.com", **args})


async def test_row_limit_is_capped(server, api):
    await call(server, "search_analytics", site="example.com", row_limit=100000)
    assert api.calls[-1][3]["rowLimit"] == 25000


async def test_inspect_url_finds_the_property(server, api):
    data = await call(server, "inspect_url", url="https://blog.example.org/es/post-1")
    method, path, _, body = api.calls[-1]
    assert (method, path) == ("POST", "/v1/urlInspection/index:inspect")
    assert body == {"inspectionUrl": "https://blog.example.org/es/post-1",
                    "siteUrl": "https://blog.example.org/es/"}
    assert data["verdict"] == "PASS"
    assert data["coverage"] == "Submitted and indexed"
    assert data["last_crawl"] == "2026-12-01T08:00:00Z"
    assert data["google_canonical"] == "https://blog.example.org/es/post-1"
    assert data["link"].startswith("https://search.google.com/")


async def test_list_sitemaps(server, api):
    data = await call(server, "list_sitemaps", site="example.com")
    assert data == [{
        "path": "https://example.com/sitemap.xml",
        "last_submitted": "2026-11-01T10:00:00Z",
        "last_downloaded": "2026-12-01T10:00:00Z",
        "pending": False,
        "index": True,
        "warnings": 0,
        "errors": 1,
        "contents": [{"type": "web", "submitted": 120}],
    }]


async def test_list_sitemaps_empty(server):
    assert await call(server, "list_sitemaps", site="blog.example.org") == []


async def test_submit_sitemap(server, api):
    data = await call(server, "submit_sitemap", site="example.com",
                      sitemap_url="https://example.com/news-sitemap.xml")
    method, path, _, _ = api.calls[-1]
    assert method == "PUT"
    assert path == ("/webmasters/v3/sites/sc-domain%3Aexample.com/sitemaps/"
                    "https%3A%2F%2Fexample.com%2Fnews-sitemap.xml")
    assert data == {"submitted": "https://example.com/news-sitemap.xml",
                    "site_url": "sc-domain:example.com"}


async def test_submit_sitemap_must_belong_to_the_site(server):
    async with Client(server) as c:
        with pytest.raises(ToolError, match="not inside"):
            await c.call_tool("submit_sitemap", {"site": "https://blog.example.org/es/",
                                                 "sitemap_url": "https://blog.example.org/sitemap.xml"})


async def test_sites_are_cached(server, api):
    await call(server, "list_sitemaps", site="example.com")
    await call(server, "list_sitemaps", site="example.com")
    assert sum(1 for c in api.calls if c[1] == "/webmasters/v3/sites") == 1


async def test_api_errors_become_tool_errors(client):
    with pytest.raises(ToolError, match="404"):
        client.request("GET", "/nothing")


# --------------------------------------------------------------------------
# Module entry point
# --------------------------------------------------------------------------


def configure(monkeypatch, refresh="refresh"):
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "cid")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "secret")
    if refresh:
        monkeypatch.setenv("GOOGLE_SEARCH_CONSOLE_REFRESH_TOKEN", refresh)
    else:
        monkeypatch.delenv("GOOGLE_SEARCH_CONSOLE_REFRESH_TOKEN", raising=False)


async def test_setup_adds_tools_when_configured(monkeypatch, api):
    configure(monkeypatch)
    mcp = FastMCP("test")
    assert "Search Console" in setup(mcp)
    async with Client(mcp) as c:
        assert "search_analytics" in {t.name for t in await c.list_tools()}
        await c.call_tool("list_sites", {})
    assert api.token_requests == 1


async def test_setup_without_refresh_token_adds_nothing(monkeypatch):
    configure(monkeypatch, refresh=None)
    mcp = FastMCP("test")
    assert setup(mcp) is None
