"""AdSense client and MCP tools, against a fake AdSense Management API v2."""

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
from google_extras_mcp.adsense import ADSENSE_BASE, AdSenseClient, register_adsense, setup
from google_extras_mcp.google_api import TOKEN_URL

TODAY = dt.date(2026, 12, 13)

ACCOUNTS = {"accounts": [{"name": "accounts/pub-111", "displayName": "David Marín",
                          "timeZone": {"id": "Europe/Madrid"}, "state": "READY",
                          "createTime": "2020-01-01T00:00:00Z"}]}
SITES = {"sites": [{"name": "accounts/pub-111/sites/1", "domain": "acme.example", "state": "READY",
                    "autoAdsEnabled": True},
                   {"name": "accounts/pub-111/sites/2", "domain": "other.example",
                    "state": "GETTING_READY"}]}


def _day_data():
    """Daily figures per domain. Data stops on 2026-12-11 (AdSense lags)."""
    data = []
    for d in range(1, 12):
        date = f"2026-12-{d:02d}"
        data.append({"DATE": date, "DOMAIN_NAME": "acme.example", "ESTIMATED_EARNINGS": 0.10 * d,
                     "PAGE_VIEWS": 100 + d, "IMPRESSIONS": 200 + 2 * d, "AD_REQUESTS": 210 + 2 * d, "CLICKS": d % 3})
        data.append({"DATE": date, "DOMAIN_NAME": "other.example", "ESTIMATED_EARNINGS": 0.05,
                     "PAGE_VIEWS": 10, "IMPRESSIONS": 20, "AD_REQUESTS": 25, "CLICKS": 0})
    return data


DATA = _day_data()
TALLIES = ("PAGE_VIEWS", "IMPRESSIONS", "AD_REQUESTS", "CLICKS")


def _metric(name, rows):
    earn = sum(r["ESTIMATED_EARNINGS"] for r in rows)
    pv = sum(r["PAGE_VIEWS"] for r in rows)
    impr = sum(r["IMPRESSIONS"] for r in rows)
    clicks = sum(r["CLICKS"] for r in rows)
    requests = sum(r["AD_REQUESTS"] for r in rows)
    if name == "ESTIMATED_EARNINGS":
        return "METRIC_CURRENCY", f"{earn:.2f}"
    if name in TALLIES:
        return "METRIC_TALLY", str({"PAGE_VIEWS": pv, "IMPRESSIONS": impr, "AD_REQUESTS": requests,
                                "CLICKS": clicks}[name])
    if name == "PAGE_VIEWS_RPM":
        return "METRIC_CURRENCY", f"{(earn / pv * 1000) if pv else 0:.2f}"
    if name == "IMPRESSIONS_CTR":
        return "METRIC_RATIO", f"{(clicks / impr) if impr else 0:.4f}"
    raise AssertionError(name)


def fake_report(query):
    def date(prefix):
        return f"{int(query[prefix + '.year'][0]):04d}-{int(query[prefix + '.month'][0]):02d}-" \
               f"{int(query[prefix + '.day'][0]):02d}"

    assert query["dateRange"] == ["CUSTOM"]
    start, end = date("startDate"), date("endDate")
    rows = [r for r in DATA if start <= r["DATE"] <= end]
    for f in query.get("filters", []):
        field, value = f.split("=@")
        rows = [r for r in rows if value in r[field]]
    dims = query.get("dimensions", [])
    metrics = query["metrics"]
    groups: dict[tuple, list] = {}
    for r in rows:
        groups.setdefault(tuple(r[d] for d in dims), []).append(r)
    headers = [{"name": d, "type": "DIMENSION"} for d in dims]
    headers += [{"name": m, "type": _metric(m, [])[0],
                 **({"currencyCode": "EUR"} if _metric(m, [])[0] == "METRIC_CURRENCY" else {})}
                for m in metrics]
    out = {"headers": headers, "totalMatchedRows": str(len(groups)),
           "startDate": {"year": int(start[:4]), "month": int(start[5:7]), "day": int(start[8:])},
           "endDate": {"year": int(end[:4]), "month": int(end[5:7]), "day": int(end[8:])}}
    if groups:
        out["rows"] = [{"cells": [{"value": v} for v in key] + [{"value": _metric(m, g)[1]} for m in metrics]}
                       for key, g in sorted(groups.items())]
        out["totals"] = {"cells": [{} for _ in dims] + [{"value": _metric(m, rows)[1]} for m in metrics]}
    return out


class FakeResponse(io.BytesIO):
    pass


class FakeAdSenseApi:
    def __init__(self):
        self.calls: list[tuple[str, str, dict]] = []
        self.policy_status = 200

    def __call__(self, req, data=None, timeout=None):
        if isinstance(req, str):
            assert req == TOKEN_URL
            return FakeResponse(json.dumps({"access_token": "at", "expires_in": 3600}).encode())
        assert req.get_header("Authorization") == "Bearer at"
        assert req.get_method() == "GET", "AdSense tools must only read"
        url = urllib.parse.urlparse(req.full_url)
        query = urllib.parse.parse_qs(url.query)
        path = url.path.removeprefix("/v2")
        self.calls.append((req.get_method(), path, query))

        def ok(payload):
            return FakeResponse(json.dumps(payload).encode())

        if path == "/accounts":
            return ok(ACCOUNTS)
        if path == "/accounts/pub-111/sites":
            return ok(SITES)
        if path == "/accounts/pub-111/reports:generate":
            return ok(fake_report(query))
        if path == "/accounts/pub-111/payments":
            return ok({"payments": [
                {"name": "accounts/pub-111/payments/unpaid", "amount": "€61.20"},
                {"name": "accounts/pub-111/payments/2026-11-21", "amount": "€104.33",
                 "date": {"year": 2026, "month": 11, "day": 21}},
            ]})
        if path == "/accounts/pub-111/alerts":
            return ok({"alerts": [{"name": "accounts/pub-111/alerts/a1", "severity": "WARNING",
                                   "type": "ADS_TXT_ISSUES", "message": "Fix ads.txt on acme.example"}]})
        if path == "/accounts/pub-111/policyIssues":
            if self.policy_status != 200:
                raise urllib.error.HTTPError(req.full_url, self.policy_status, "x", {}, io.BytesIO(b"denied"))
            return ok({"policyIssues": [{
                "name": "accounts/pub-111/policyIssues/p1", "site": "acme.example",
                "uri": "https://acme.example/x", "entityType": "PAGE", "action": "AD_SERVING_RESTRICTED",
                "policyTopics": [{"topic": "copyrighted-content", "mustFix": True}],
                "firstDetectedDate": {"year": 2026, "month": 12, "day": 1},
                "lastDetectedDate": {"year": 2026, "month": 12, "day": 10},
                "adRequestCount": "1500"}]})
        raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, io.BytesIO(b"not found"))


@pytest.fixture
def api(monkeypatch):
    fake = FakeAdSenseApi()
    monkeypatch.setattr(google_api.urllib.request, "urlopen", fake)
    monkeypatch.setattr(ads, "today_in", lambda tz: TODAY)
    return fake


@pytest.fixture
def server(api):
    mcp = FastMCP("test")
    register_adsense(mcp, AdSenseClient("cid", "secret", "refresh"))
    return mcp


async def call(server, tool, **args):
    async with Client(server) as c:
        return (await c.call_tool(tool, args)).data


def reports(api):
    return [q for m, p, q in api.calls if p.endswith("reports:generate")]


# --------------------------------------------------------------------------


async def test_tool_list(server):
    async with Client(server) as c:
        assert {t.name for t in await c.list_tools()} == {
            "list_adsense_accounts", "adsense_report", "adsense_payments", "adsense_alerts"}


async def test_list_accounts_with_their_sites(server):
    accounts = await call(server, "list_adsense_accounts")
    assert accounts == [{
        "account_id": "pub-111", "name": "David Marín", "time_zone": "Europe/Madrid", "state": "READY",
        "sites": [{"domain": "acme.example", "state": "READY", "auto_ads": True},
                  {"domain": "other.example", "state": "GETTING_READY", "auto_ads": False}],
    }]


async def test_daily_report_for_a_domain(server, api):
    res = await call(server, "adsense_report", domain="acme.example", dimensions=["DATE"],
                     start_date="2026-12-09", end_date="2026-12-12")
    q = reports(api)[0]
    assert q["filters"] == ["DOMAIN_NAME=@acme.example"]
    assert q["dimensions"] == ["DATE"]
    assert q["metrics"] == ["ESTIMATED_EARNINGS", "PAGE_VIEWS", "PAGE_VIEWS_RPM", "IMPRESSIONS",
                            "CLICKS", "IMPRESSIONS_CTR"]
    assert (q["startDate.year"], q["startDate.month"], q["startDate.day"]) == (["2026"], ["12"], ["9"])
    assert res["account_id"] == "pub-111"
    assert res["currency"] == "EUR"
    assert res["start_date"] == "2026-12-09" and res["end_date"] == "2026-12-12"
    assert res["has_data"] is True
    assert [r["DATE"] for r in res["rows"]] == ["2026-12-09", "2026-12-10", "2026-12-11"]
    first = res["rows"][0]
    assert first["ESTIMATED_EARNINGS"] == 0.9 and first["PAGE_VIEWS"] == 109
    assert first["IMPRESSIONS_CTR"] == 0.0
    assert res["totals"]["ESTIMATED_EARNINGS"] == 3.0
    assert res["totals"]["PAGE_VIEWS"] == 330
    assert res["last_date_with_data"] == "2026-12-11"
    assert "2026-12-12" in res["note"]


async def test_last_date_with_data_without_a_date_dimension(server, api):
    res = await call(server, "adsense_report", dimensions=["DOMAIN_NAME"],
                     start_date="2026-12-01", end_date="today")
    assert res["end_date"] == "2026-12-13"
    assert {r["DOMAIN_NAME"] for r in res["rows"]} == {"acme.example", "other.example"}
    assert res["last_date_with_data"] == "2026-12-11"
    assert reports(api)[1]["dimensions"] == ["DATE"]


async def test_relative_dates_use_the_account_time_zone(server, api):
    res = await call(server, "adsense_report", start_date="7daysAgo", end_date="yesterday")
    assert (res["start_date"], res["end_date"]) == ("2026-12-06", "2026-12-12")


async def test_no_data_is_not_reported_as_zero(server):
    res = await call(server, "adsense_report", start_date="2026-12-12", end_date="2026-12-13")
    assert res["has_data"] is False
    assert res["rows"] == [] and res["totals"] is None
    assert res["last_date_with_data"] is None
    assert "no data" in res["note"].lower()


async def test_compare_with_the_previous_period(server):
    res = await call(server, "adsense_report", domain="acme.example",
                     start_date="2026-12-08", end_date="2026-12-11", compare_previous=True)
    prev = res["previous"]
    assert (prev["start_date"], prev["end_date"]) == ("2026-12-04", "2026-12-07")
    assert prev["totals"]["ESTIMATED_EARNINGS"] == 2.2
    assert res["totals"]["ESTIMATED_EARNINGS"] == 3.8
    assert prev["change_percent"]["ESTIMATED_EARNINGS"] == pytest.approx(72.7, abs=0.1)


async def test_previous_period_without_data(server):
    res = await call(server, "adsense_report", start_date="2026-12-01", end_date="2026-12-02",
                     compare_previous=True)
    assert res["previous"]["has_data"] is False
    assert res["previous"]["totals"] is None
    assert "change_percent" not in res["previous"]


async def test_account_by_id_and_unknown_account(server):
    res = await call(server, "adsense_report", account="pub-111", start_date="2026-12-11",
                     end_date="2026-12-11")
    assert res["totals"]["ESTIMATED_EARNINGS"] == 1.15
    with pytest.raises(ToolError, match="pub-111"):
        await call(server, "adsense_report", account="pub-999")


async def test_bad_date_is_rejected(server):
    with pytest.raises(ToolError, match="end_date"):
        await call(server, "adsense_report", end_date="ayer")


async def test_payments(server):
    res = await call(server, "adsense_payments")
    assert res == {"account_id": "pub-111", "payments": [
        {"date": None, "amount": "€61.20", "unpaid": True},
        {"date": "2026-11-21", "amount": "€104.33", "unpaid": False},
    ]}


async def test_alerts_and_policy_issues(server):
    res = await call(server, "adsense_alerts")
    assert res["alerts"] == [{"severity": "WARNING", "type": "ADS_TXT_ISSUES",
                              "message": "Fix ads.txt on acme.example"}]
    issue = res["policy_issues"][0]
    assert issue["site"] == "acme.example" and issue["action"] == "AD_SERVING_RESTRICTED"
    assert issue["topics"] == [{"topic": "copyrighted-content", "must_fix": True}]
    assert issue["last_detected"] == "2026-12-10" and issue["ad_requests"] == 1500


async def test_alerts_still_answer_when_policy_issues_are_unavailable(server, api):
    api.policy_status = 403
    res = await call(server, "adsense_alerts")
    assert res["alerts"]
    assert res["policy_issues"] is None and "403" in res["policy_issues_error"]


# --------------------------------------------------------------------------
# Module setup
# --------------------------------------------------------------------------


async def test_setup_adds_tools_when_configured(monkeypatch, api):
    monkeypatch.setenv("GOOGLE_ADSENSE_REFRESH_TOKEN", "r")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "cid")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "s")
    mcp = FastMCP("t")
    assert "AdSense" in setup(mcp)
    async with Client(mcp) as c:
        assert "adsense_report" in {t.name for t in await c.list_tools()}


def test_setup_without_refresh_token_adds_nothing(monkeypatch):
    monkeypatch.delenv("GOOGLE_ADSENSE_REFRESH_TOKEN", raising=False)
    assert setup(FastMCP("t")) is None


def test_token_helper_asks_for_the_read_only_scope():
    from google_extras_mcp.oauth_token import MODULES

    assert MODULES["adsense"] == ("https://www.googleapis.com/auth/adsense.readonly",
                                  "GOOGLE_ADSENSE_REFRESH_TOKEN")


def test_base_url():
    assert ADSENSE_BASE == "https://adsense.googleapis.com/v2"
