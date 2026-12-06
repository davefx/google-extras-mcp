"""PageSpeed Insights + CrUX client and MCP tools, against fake APIs."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError

from google_extras_mcp import google_api
from google_extras_mcp.pagespeed import (
    CRUX_BASE,
    PSI_URL,
    CruxClient,
    PageSpeedClient,
    register_pagespeed,
    setup,
)


def audit(score, numeric=None, display=None, **extra):
    data = {"score": score, "scoreDisplayMode": "numeric", "title": extra.pop("title", "x")}
    if numeric is not None:
        data["numericValue"] = numeric
    if display:
        data["displayValue"] = display
    data.update(extra)
    return data


PSI = {
    "id": "https://example.com/es/",
    "loadingExperience": {
        "id": "https://example.com/es/",
        "overall_category": "FAST",
        "metrics": {
            "LARGEST_CONTENTFUL_PAINT_MS": {"percentile": 1800, "category": "FAST"},
            "CUMULATIVE_LAYOUT_SHIFT_SCORE": {"percentile": 5, "category": "FAST"},
            "INTERACTION_TO_NEXT_PAINT": {"percentile": 120, "category": "FAST"},
        },
    },
    "originLoadingExperience": {
        "id": "https://example.com",
        "overall_category": "AVERAGE",
        "metrics": {"LARGEST_CONTENTFUL_PAINT_MS": {"percentile": 2600, "category": "AVERAGE"}},
    },
    "lighthouseResult": {
        "lighthouseVersion": "12.0.0",
        "fetchTime": "2026-12-06T10:00:00.000Z",
        "finalUrl": "https://example.com/es/",
        "categories": {
            "performance": {"score": 0.87, "auditRefs": [
                {"id": "largest-contentful-paint", "group": "metrics"},
                {"id": "interactive", "group": "hidden"},
                {"id": "render-blocking-insight", "group": "insights"},
            ]},
            "seo": {"score": 1},
        },
        "audits": {
            "first-contentful-paint": audit(0.9, 1234.5, "1.2 s"),
            "largest-contentful-paint": audit(0.7, 2890.1, "2.9 s"),
            "total-blocking-time": audit(0.95, 80, "80 ms"),
            "cumulative-layout-shift": audit(1, 0.0123, "0.012"),
            "speed-index": audit(0.8, 3100, "3.1 s"),
            "render-blocking-resources": audit(0.3, title="Eliminate render-blocking resources",
                                               display="Potential savings of 450 ms",
                                               details={"type": "opportunity", "overallSavingsMs": 450}),
            "unused-javascript": audit(0.5, title="Reduce unused JavaScript",
                                       display="Potential savings of 120 KiB",
                                       details={"type": "opportunity", "overallSavingsMs": 900}),
            "uses-long-cache-ttl": audit(0.4, title="Serve static assets with an efficient cache policy",
                                         display="12 resources found", details={"type": "table"}),
            "image-alt": audit(0, title="Images lack alt", scoreDisplayMode="binary"),
            "uses-http2": audit(1, title="Use HTTP/2", details={"type": "opportunity", "overallSavingsMs": 0}),
            "font-display": audit(None, title="Font display", scoreDisplayMode="notApplicable"),
            # Lighthouse 13: insights carry their savings in metricSavings.
            "render-blocking-insight": audit(0, title="Render-blocking requests",
                                             display="Est savings of 600 ms", scoreDisplayMode="metricSavings",
                                             metricSavings={"LCP": 600, "FCP": 600}, details={"type": "table"}),
            "legacy-javascript-insight": audit(0.5, title="Legacy JavaScript", display="Est savings of 10 KiB",
                                               scoreDisplayMode="metricSavings",
                                               metricSavings={"LCP": 0, "FCP": 0}, details={"type": "table"}),
            "interactive": audit(0.74, 5200, "5.2 s", title="Time to Interactive"),
        },
    },
}

CRUX_RECORD = {
    "record": {
        "key": {"origin": "https://example.com", "formFactor": "PHONE"},
        "metrics": {
            "largest_contentful_paint": {
                "histogram": [{"start": 0, "end": 2500, "density": 0.8123},
                              {"start": 2500, "end": 4000, "density": 0.1},
                              {"start": 4000, "density": 0.0877}],
                "percentiles": {"p75": 2210},
            },
            "cumulative_layout_shift": {
                "histogram": [{"start": "0.00", "end": "0.10", "density": 0.95},
                              {"start": "0.10", "end": "0.25", "density": 0.03},
                              {"start": "0.25", "density": 0.02}],
                "percentiles": {"p75": "0.03"},
            },
            "form_factors": {"fractions": {"phone": 0.6, "desktop": 0.4}},
            "experimental_largest_contentful_paint_with_softnavs": {"percentiles": {"p75": 2431}},
            "experimental_ad_kilobytes": {"percentiles": {"p75": 1327}},
            "experimental_time_to_first_byte": {"percentiles": {"p75": 1449}},
        },
        "collectionPeriod": {"firstDate": {"year": 2026, "month": 11, "day": 7},
                             "lastDate": {"year": 2026, "month": 12, "day": 4}},
    },
}

CRUX_HISTORY = {
    "record": {
        "key": {"origin": "https://example.com"},
        "metrics": {
            "largest_contentful_paint": {"percentilesTimeseries": {"p75s": [2500, None, 2210]}},
            "cumulative_layout_shift": {"percentilesTimeseries": {"p75s": ["0.05", "0.04", "0.03"]}},
        },
        "collectionPeriods": [
            {"firstDate": {"year": 2026, "month": 10, "day": 1}, "lastDate": {"year": 2026, "month": 10, "day": 28}},
            {"firstDate": {"year": 2026, "month": 10, "day": 8}, "lastDate": {"year": 2026, "month": 11, "day": 4}},
            {"firstDate": {"year": 2026, "month": 10, "day": 15}, "lastDate": {"year": 2026, "month": 11, "day": 11}},
        ],
    },
}


class FakeResponse(io.BytesIO):
    pass


class FakeApis:
    def __init__(self):
        self.calls: list[tuple[str, str, dict, dict | None]] = []
        self.crux_urls_with_data = {"https://example.com/es/"}

    def __call__(self, req, data=None, timeout=None):
        assert not isinstance(req, str), "API-key modules must not ask for OAuth tokens"
        assert req.get_header("X-goog-api-key") == "KEY"
        assert "key=" not in req.full_url, "the key must not travel in the URL"
        url = urllib.parse.urlparse(req.full_url)
        query = urllib.parse.parse_qs(url.query)
        body = json.loads(req.data) if req.data else None
        base = f"{url.scheme}://{url.netloc}{url.path}"
        self.calls.append((req.get_method(), base, query, body))
        if base == PSI_URL:
            return FakeResponse(json.dumps(PSI).encode())
        if base == CRUX_BASE + "/records:queryRecord":
            if "url" in body and body["url"] not in self.crux_urls_with_data:
                raise urllib.error.HTTPError(req.full_url, 404, "nf", {},
                                             io.BytesIO(b'{"error":{"message":"chrome ux report data not found"}}'))
            return FakeResponse(json.dumps(CRUX_RECORD).encode())
        if base == CRUX_BASE + "/records:queryHistoryRecord":
            return FakeResponse(json.dumps(CRUX_HISTORY).encode())
        raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, io.BytesIO(b"nf"))


@pytest.fixture
def api(monkeypatch):
    fake = FakeApis()
    monkeypatch.setattr(google_api.urllib.request, "urlopen", fake)
    return fake


@pytest.fixture
def server(api):
    mcp = FastMCP("test")
    register_pagespeed(mcp, PageSpeedClient("KEY"), CruxClient("KEY"))
    return mcp


async def call(server, tool, **args):
    async with Client(server) as c:
        return (await c.call_tool(tool, args)).data


async def test_tool_list(server):
    async with Client(server) as c:
        names = {t.name for t in await c.list_tools()}
    assert names == {"pagespeed", "crux_record", "crux_history"}


# ---- PageSpeed ---------------------------------------------------------------


async def test_pagespeed_request(server, api):
    await call(server, "pagespeed", url="example.com/es/")
    method, base, query, _ = api.calls[-1]
    assert (method, base) == ("GET", PSI_URL)
    assert query["url"] == ["https://example.com/es/"]
    assert query["strategy"] == ["MOBILE"]
    assert query["category"] == ["PERFORMANCE"]


async def test_pagespeed_several_categories_and_desktop(server, api):
    await call(server, "pagespeed", url="https://example.com/", strategy="desktop",
               categories=["performance", "seo", "best-practices"])
    _, _, query, _ = api.calls[-1]
    assert query["strategy"] == ["DESKTOP"]
    assert query["category"] == ["PERFORMANCE", "SEO", "BEST_PRACTICES"]


async def test_pagespeed_rejects_unknown_category(server):
    async with Client(server) as c:
        with pytest.raises(ToolError, match="category"):
            await c.call_tool("pagespeed", {"url": "https://example.com/", "categories": ["speed"]})


async def test_pagespeed_summary(server):
    data = await call(server, "pagespeed", url="https://example.com/es/")
    assert data["final_url"] == "https://example.com/es/"
    assert data["scores"] == {"performance": 87, "seo": 100}
    lab = data["lab"]
    assert lab["largest_contentful_paint"] == {"value": 2890, "display": "2.9 s", "score": 70}
    assert lab["cumulative_layout_shift"]["value"] == 0.0123
    # Opportunities: failing ones, biggest savings first; passed ones are left out.
    titles = [o["title"] for o in data["opportunities"]]
    assert titles == ["Reduce unused JavaScript", "Render-blocking requests", "Eliminate render-blocking resources"]
    assert [o["savings_ms"] for o in data["opportunities"]] == [900, 600, 450]
    # Other failing audits (no time savings), without metrics, hidden or not-applicable ones.
    diag = [d["title"] for d in data["diagnostics"]]
    assert diag == ["Images lack alt", "Serve static assets with an efficient cache policy", "Legacy JavaScript"]


async def test_pagespeed_without_field_data_says_so(server, monkeypatch):
    from google_extras_mcp import pagespeed as mod

    res = {**PSI, "loadingExperience": {"initial_url": "https://example.com/es/"}, "originLoadingExperience": {}}
    data = mod.serialize_pagespeed(res)
    assert data["field"] == {}
    assert "crux_record" in data["field_note"]


async def test_pagespeed_field_data(server):
    data = await call(server, "pagespeed", url="https://example.com/es/")
    field = data["field"]
    assert field["page"]["overall"] == "FAST"
    assert field["page"]["metrics"]["LARGEST_CONTENTFUL_PAINT_MS"] == {"p75": 1800, "category": "FAST"}
    # PSI gives CLS multiplied by 100
    assert field["page"]["metrics"]["CUMULATIVE_LAYOUT_SHIFT_SCORE"]["p75"] == 0.05
    assert field["origin"]["overall"] == "AVERAGE"


# ---- CrUX --------------------------------------------------------------------


async def test_crux_record_for_url(server, api):
    data = await call(server, "crux_record", url="https://example.com/es/", form_factor="phone")
    _, base, _, body = api.calls[-1]
    assert base == CRUX_BASE + "/records:queryRecord"
    assert body == {"url": "https://example.com/es/", "formFactor": "PHONE"}
    lcp = data["metrics"]["largest_contentful_paint"]
    assert lcp == {"p75": 2210, "good": 0.8123, "needs_improvement": 0.1, "poor": 0.0877}
    assert data["metrics"]["cumulative_layout_shift"]["p75"] == 0.03
    # Core metrics only, TTFB under a plain name; experimental noise left out.
    assert list(data["metrics"]) == ["largest_contentful_paint", "cumulative_layout_shift", "time_to_first_byte"]
    assert data["form_factors"] == {"phone": 0.6, "desktop": 0.4}
    assert data["period"] == {"first": "2026-11-07", "last": "2026-12-04"}
    assert data["level"] == "url"


async def test_crux_bare_host_means_origin(server, api):
    data = await call(server, "crux_record", url="example.com")
    _, _, _, body = api.calls[-1]
    assert body == {"origin": "https://example.com"}
    assert data["level"] == "origin"


async def test_crux_falls_back_to_origin(server, api):
    data = await call(server, "crux_record", url="https://example.com/es/rarely-visited/")
    bodies = [c[3] for c in api.calls]
    assert bodies == [{"url": "https://example.com/es/rarely-visited/"}, {"origin": "https://example.com"}]
    assert data["level"] == "origin"
    assert "not enough" in data["note"]


async def test_crux_no_data_at_all(server, monkeypatch):
    def nothing(req, data=None, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, io.BytesIO(b"not found"))

    monkeypatch.setattr(google_api.urllib.request, "urlopen", nothing)
    async with Client(server) as c:
        with pytest.raises(ToolError, match="no Chrome UX Report data"):
            await c.call_tool("crux_record", {"url": "https://tiny.example/"})


async def test_crux_rejects_bad_form_factor(server):
    async with Client(server) as c:
        with pytest.raises(ToolError, match="form_factor"):
            await c.call_tool("crux_record", {"url": "example.com", "form_factor": "watch"})


async def test_crux_history(server, api):
    data = await call(server, "crux_history", url="example.com", form_factor="desktop")
    _, base, _, body = api.calls[-1]
    assert base == CRUX_BASE + "/records:queryHistoryRecord"
    assert body == {"origin": "https://example.com", "formFactor": "DESKTOP",
                    "metrics": ["largest_contentful_paint", "interaction_to_next_paint",
                                "cumulative_layout_shift"]}
    assert data["series"] == [
        {"end": "2026-10-28", "largest_contentful_paint": 2500, "cumulative_layout_shift": 0.05},
        {"end": "2026-11-04", "largest_contentful_paint": None, "cumulative_layout_shift": 0.04},
        {"end": "2026-11-11", "largest_contentful_paint": 2210, "cumulative_layout_shift": 0.03},
    ]


# ---- Setup -------------------------------------------------------------------


async def test_setup_adds_tools_when_configured(monkeypatch, api):
    monkeypatch.setenv("GOOGLE_PAGESPEED_API_KEY", "KEY")
    mcp = FastMCP("test")
    assert "PageSpeed" in setup(mcp)
    async with Client(mcp) as c:
        assert "pagespeed" in {t.name for t in await c.list_tools()}
        await c.call_tool("crux_record", {"url": "example.com"})


def test_setup_without_key_adds_nothing(monkeypatch):
    monkeypatch.delenv("GOOGLE_PAGESPEED_API_KEY", raising=False)
    assert setup(FastMCP("test")) is None


def test_key_is_not_in_error_messages(api):
    client = CruxClient("KEY")
    with pytest.raises(ToolError) as err:
        client.request("GET", "/nowhere")
    assert "KEY" not in str(err.value)
