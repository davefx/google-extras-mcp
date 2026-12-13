"""AdMob client and MCP tools, against a fake AdMob API v1."""

from __future__ import annotations

import datetime as dt
import io
import json
import urllib.error
import urllib.parse

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError

from google_extras_mcp import ads, google_api
from google_extras_mcp.admob import ADMOB_BASE, AdMobClient, register_admob, setup
from google_extras_mcp.google_api import TOKEN_URL

TODAY = dt.date(2026, 12, 13)
LAUDANZA = "ca-app-pub-999~1"
CUENTAMO = "ca-app-pub-999~2"

ACCOUNTS = {"account": [{"name": "accounts/pub-999", "publisherId": "pub-999",
                         "reportingTimeZone": "Europe/Madrid", "currencyCode": "EUR"}]}
APPS = [
    {"apps": [{"name": "accounts/pub-999/apps/1", "appId": LAUDANZA, "platform": "ANDROID",
               "manualAppInfo": {"displayName": "Laudanza"},
               "linkedAppInfo": {"appStoreId": "app.laudanza", "displayName": "Laudanza"},
               "appApprovalState": "APPROVED"}],
     "nextPageToken": "p2"},
    {"apps": [{"name": "accounts/pub-999/apps/2", "appId": CUENTAMO, "platform": "ANDROID",
               "manualAppInfo": {"displayName": "Cuéntamo"},
               "appApprovalState": "IN_REVIEW"}]},
]
NAMES = {LAUDANZA: "Laudanza", CUENTAMO: "Cuéntamo"}


def _data():
    """Daily figures per app. Data stops on 2026-12-11 (AdMob lags)."""
    out = []
    for d in range(1, 12):
        out.append({"DATE": f"202612{d:02d}", "APP": LAUDANZA, "AD_REQUESTS": 1000,
                    "MATCHED_REQUESTS": 900, "IMPRESSIONS": 600, "CLICKS": 6,
                    "ESTIMATED_EARNINGS": 1_200_000})
        out.append({"DATE": f"202612{d:02d}", "APP": CUENTAMO, "AD_REQUESTS": 500,
                    "MATCHED_REQUESTS": 400, "IMPRESSIONS": 300, "CLICKS": 1,
                    "ESTIMATED_EARNINGS": 300_000})
    return out


DATA = _data()
COUNTS = ("AD_REQUESTS", "MATCHED_REQUESTS", "IMPRESSIONS", "CLICKS")


def _value(metric, rows):
    s = {k: sum(r[k] for r in rows) for k in COUNTS + ("ESTIMATED_EARNINGS",)}
    if metric == "ESTIMATED_EARNINGS":
        return {"microsValue": str(s["ESTIMATED_EARNINGS"])}
    if metric in COUNTS:
        return {"integerValue": str(s[metric])}
    ratio = {"IMPRESSION_RPM": (s["ESTIMATED_EARNINGS"] / 1e6, s["IMPRESSIONS"] / 1000),
             "MATCH_RATE": (s["MATCHED_REQUESTS"], s["AD_REQUESTS"]),
             "SHOW_RATE": (s["IMPRESSIONS"], s["MATCHED_REQUESTS"]),
             "IMPRESSION_CTR": (s["CLICKS"], s["IMPRESSIONS"])}[metric]
    return {"doubleValue": ratio[0] / ratio[1] if ratio[1] else 0}


def fake_report(spec):
    def date(d):
        return f"{d['year']:04d}{d['month']:02d}{d['day']:02d}"

    start, end = date(spec["dateRange"]["startDate"]), date(spec["dateRange"]["endDate"])
    rows = [r for r in DATA if start <= r["DATE"] <= end]
    for f in spec.get("dimensionFilters", []):
        rows = [r for r in rows if r[f["dimension"]] in f["matchesAny"]["values"]]
    dims = spec.get("dimensions", [])
    groups: dict[tuple, list] = {}
    for r in rows:
        groups.setdefault(tuple(r[d] for d in dims), []).append(r)
    out = [{"header": {"dateRange": spec["dateRange"],
                       "localizationSettings": {"currencyCode": "EUR"},
                       "reportingTimeZone": "Europe/Madrid"}}]
    for key, g in sorted(groups.items()):
        dv = {}
        for d, v in zip(dims, key):
            dv[d] = {"value": v, "displayLabel": NAMES[v]} if d == "APP" else {"value": v}
        out.append({"row": {"dimensionValues": dv,
                            "metricValues": {m: _value(m, g) for m in spec["metrics"]}}})
    out.append({"footer": {"matchingRowCount": str(len(groups))}})
    return out


class FakeResponse(io.BytesIO):
    pass


class FakeAdMobApi:
    def __init__(self):
        self.calls: list[tuple[str, str, dict, dict | None]] = []

    def __call__(self, req, data=None, timeout=None):
        if isinstance(req, str):
            assert req == TOKEN_URL
            return FakeResponse(json.dumps({"access_token": "at", "expires_in": 3600}).encode())
        assert req.get_header("Authorization") == "Bearer at"
        url = urllib.parse.urlparse(req.full_url)
        query = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        body = json.loads(req.data) if req.data else None
        path = url.path.removeprefix("/v1")
        self.calls.append((req.get_method(), path, query, body))

        def ok(payload):
            return FakeResponse(json.dumps(payload).encode())

        if path == "/accounts":
            return ok(ACCOUNTS)
        if path == "/accounts/pub-999/apps":
            return ok(APPS[1] if query.get("pageToken") == "p2" else APPS[0])
        if path == "/accounts/pub-999/networkReport:generate" and req.get_method() == "POST":
            return ok(fake_report(body["reportSpec"]))
        raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, io.BytesIO(b"not found"))


@pytest.fixture
def api(monkeypatch):
    fake = FakeAdMobApi()
    monkeypatch.setattr(google_api.urllib.request, "urlopen", fake)
    monkeypatch.setattr(ads, "today_in", lambda tz: TODAY)
    return fake


@pytest.fixture
def server(api):
    mcp = FastMCP("test")
    register_admob(mcp, AdMobClient("cid", "secret", "refresh"))
    return mcp


async def call(server, tool, **args):
    async with Client(server) as c:
        return (await c.call_tool(tool, args)).data


def specs(api):
    return [b["reportSpec"] for m, p, q, b in api.calls if p.endswith("networkReport:generate")]


# --------------------------------------------------------------------------


async def test_tool_list(server):
    async with Client(server) as c:
        assert {t.name for t in await c.list_tools()} == {"list_admob_accounts", "admob_network_report"}


async def test_list_accounts_with_their_apps(server):
    accounts = await call(server, "list_admob_accounts")
    assert accounts == [{
        "account_id": "pub-999", "currency": "EUR", "time_zone": "Europe/Madrid",
        "apps": [
            {"app_id": LAUDANZA, "name": "Laudanza", "package_name": "app.laudanza",
             "platform": "ANDROID", "approval_state": "APPROVED"},
            {"app_id": CUENTAMO, "name": "Cuéntamo", "package_name": None,
             "platform": "ANDROID", "approval_state": "IN_REVIEW"},
        ],
    }]


async def test_daily_report_for_an_app_by_package_name(server, api):
    res = await call(server, "admob_network_report", app="app.laudanza", dimensions=["DATE"],
                     start_date="2026-12-10", end_date="2026-12-12")
    spec = specs(api)[0]
    assert spec["dateRange"] == {"startDate": {"year": 2026, "month": 12, "day": 10},
                                 "endDate": {"year": 2026, "month": 12, "day": 12}}
    assert spec["dimensionFilters"] == [{"dimension": "APP", "matchesAny": {"values": [LAUDANZA]}}]
    assert spec["sortConditions"] == [{"dimension": "DATE", "order": "ASCENDING"}]
    assert res["account_id"] == "pub-999" and res["currency"] == "EUR"
    assert res["app"] == {"app_id": LAUDANZA, "name": "Laudanza"}
    assert res["has_data"] is True
    assert [r["DATE"] for r in res["rows"]] == ["2026-12-10", "2026-12-11"]
    row = res["rows"][0]
    assert row["ESTIMATED_EARNINGS"] == 1.2
    assert row["IMPRESSIONS"] == 600 and row["AD_REQUESTS"] == 1000
    assert row["IMPRESSION_RPM"] == 2.0
    assert row["MATCH_RATE"] == 0.9
    assert set(row) == {"DATE", "ESTIMATED_EARNINGS", "IMPRESSIONS", "CLICKS", "IMPRESSION_RPM",
                        "AD_REQUESTS", "MATCH_RATE", "SHOW_RATE"}
    t = res["totals"]
    assert t["ESTIMATED_EARNINGS"] == 2.4 and t["IMPRESSIONS"] == 1200 and t["CLICKS"] == 12
    assert t["IMPRESSION_RPM"] == 2.0 and t["MATCH_RATE"] == 0.9
    assert t["SHOW_RATE"] == pytest.approx(0.6667, abs=1e-4)
    assert res["last_date_with_data"] == "2026-12-11"
    assert "2026-12-12" in res["note"]


async def test_app_by_name_and_breakdown_by_app(server, api):
    res = await call(server, "admob_network_report", app="laudanza", start_date="2026-12-11",
                     end_date="2026-12-11")
    assert res["app"]["app_id"] == LAUDANZA
    res = await call(server, "admob_network_report", dimensions=["APP"], metrics=["ESTIMATED_EARNINGS"],
                     start_date="2026-12-11", end_date="2026-12-11")
    assert res["rows"] == [
        {"APP": "Laudanza", "APP_ID": LAUDANZA, "ESTIMATED_EARNINGS": 1.2},
        {"APP": "Cuéntamo", "APP_ID": CUENTAMO, "ESTIMATED_EARNINGS": 0.3},
    ]
    assert res["totals"] == {"ESTIMATED_EARNINGS": 1.5}
    assert specs(api)[-2]["sortConditions"] == [{"metric": "ESTIMATED_EARNINGS", "order": "DESCENDING"}]


async def test_unknown_app_lists_the_apps(server):
    with pytest.raises(ToolError, match="app.laudanza"):
        await call(server, "admob_network_report", app="com.example.none")


async def test_unknown_metric_is_rejected(server):
    with pytest.raises(ToolError, match="ECPM"):
        await call(server, "admob_network_report", metrics=["ECPM"])


async def test_no_data_is_not_reported_as_zero(server):
    res = await call(server, "admob_network_report", app="app.laudanza",
                     start_date="yesterday", end_date="today")
    assert (res["start_date"], res["end_date"]) == ("2026-12-12", "2026-12-13")
    assert res["has_data"] is False and res["rows"] == [] and res["totals"] is None
    assert res["last_date_with_data"] is None
    assert "no data" in res["note"].lower()


async def test_compare_with_the_previous_period(server):
    res = await call(server, "admob_network_report", app="app.laudanza",
                     start_date="2026-12-06", end_date="2026-12-11", compare_previous=True)
    prev = res["previous"]
    assert (prev["start_date"], prev["end_date"]) == ("2026-11-30", "2026-12-05")
    assert prev["totals"]["ESTIMATED_EARNINGS"] == 6.0
    assert res["totals"]["ESTIMATED_EARNINGS"] == 7.2
    assert prev["change_percent"]["ESTIMATED_EARNINGS"] == 20.0
    assert prev["change_percent"]["MATCH_RATE"] == 0.0


# --------------------------------------------------------------------------
# Module setup
# --------------------------------------------------------------------------


async def test_setup_adds_tools_when_configured(monkeypatch, api):
    monkeypatch.setenv("GOOGLE_ADMOB_REFRESH_TOKEN", "r")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "cid")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "s")
    mcp = FastMCP("t")
    assert "AdMob" in setup(mcp)
    async with Client(mcp) as c:
        assert "admob_network_report" in {t.name for t in await c.list_tools()}


def test_setup_without_refresh_token_adds_nothing(monkeypatch):
    monkeypatch.delenv("GOOGLE_ADMOB_REFRESH_TOKEN", raising=False)
    assert setup(FastMCP("t")) is None


def test_token_helper_asks_for_the_read_only_scope():
    from google_extras_mcp.oauth_token import MODULES

    assert MODULES["admob"] == ("https://www.googleapis.com/auth/admob.readonly",
                                "GOOGLE_ADMOB_REFRESH_TOKEN")


def test_base_url():
    assert ADMOB_BASE == "https://admob.googleapis.com/v1"
