# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Marín Carreño

"""AdMob module, through the official AdMob API v1.

Turned on by GOOGLE_ADMOB_REFRESH_TOKEN (obtained once with
`google-extras-oauth-token ... admob`), with the same OAuth client the server
uses for logging in. Read-only: the token has the admob.readonly scope, and the
module only lists accounts and apps and generates reports. It never changes any
ad setting.

Tools: list_admob_accounts, admob_network_report.
"""

from __future__ import annotations

import datetime as dt
import logging
import time
from typing import Any

import anyio
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from .. import ads
from ..adsense import resolve_account
from ..config import env
from ..google_api import GoogleApiClient

log = logging.getLogger("google_extras_mcp.admob")

ADMOB_BASE = "https://admob.googleapis.com/v1"
SERVICE = "AdMob"

DEFAULT_METRICS = ["ESTIMATED_EARNINGS", "IMPRESSIONS", "CLICKS", "IMPRESSION_RPM",
                   "AD_REQUESTS", "MATCH_RATE", "SHOW_RATE"]
# Additive metrics: totals and the ratios are computed from them.
BASE_METRICS = ["ESTIMATED_EARNINGS", "IMPRESSIONS", "CLICKS", "AD_REQUESTS", "MATCHED_REQUESTS"]
METRICS = set(BASE_METRICS) | {"IMPRESSION_RPM", "IMPRESSION_CTR", "MATCH_RATE", "SHOW_RATE"}
COUNTS = ("AD_REQUESTS", "IMPRESSIONS", "ESTIMATED_EARNINGS")
LABELLED = ("APP", "AD_UNIT")
MAX_ROWS = 100000


class AdMobClient(GoogleApiClient):
    base_url = ADMOB_BASE
    service = "AdMob"
    TTL = 300

    def __init__(self, client_id: str, client_secret: str, refresh_token: str):
        super().__init__(client_id, client_secret, refresh_token)
        self._accounts: list[dict[str, str]] | None = None
        self._accounts_at = 0.0
        self._apps: dict[str, tuple[float, list[dict[str, Any]]]] = {}

    def accounts(self) -> list[dict[str, str]]:
        now = time.monotonic()
        if self._accounts is None or now - self._accounts_at > self.TTL:
            res = self.request("GET", "/accounts")
            self._accounts = [{
                "account_id": a.get("publisherId") or a.get("name", "").removeprefix("accounts/"),
                "currency": a.get("currencyCode", ""),
                "time_zone": a.get("reportingTimeZone", ""),
            } for a in res.get("account", [])]
            self._accounts_at = now
        return self._accounts

    def resolve(self, given: str | None) -> dict[str, str]:
        return resolve_account(self.accounts(), given, SERVICE)

    def apps(self, account_id: str) -> list[dict[str, Any]]:
        now = time.monotonic()
        cached = self._apps.get(account_id)
        if cached and now - cached[0] < self.TTL:
            return cached[1]
        apps, token = [], None
        while True:
            params = {"pageSize": 1000, **({"pageToken": token} if token else {})}
            res = self.request("GET", f"/accounts/{account_id}/apps", params=params)
            for a in res.get("apps", []):
                linked = a.get("linkedAppInfo") or {}
                manual = a.get("manualAppInfo") or {}
                apps.append({
                    "app_id": a.get("appId"),
                    "name": linked.get("displayName") or manual.get("displayName") or "",
                    "package_name": linked.get("appStoreId"),
                    "platform": a.get("platform"),
                    "approval_state": a.get("appApprovalState"),
                })
            token = res.get("nextPageToken")
            if not token:
                break
        self._apps[account_id] = (now, apps)
        return apps

    def report(self, account: dict[str, str], start: dt.date, end: dt.date,
               dimensions: list[str], metrics: list[str], app_id: str | None,
               limit: int = MAX_ROWS) -> tuple[list[dict], str | None]:
        """Network report rows (dimension and metric values, converted) and currency."""

        def day(d):
            return {"year": d.year, "month": d.month, "day": d.day}

        spec: dict[str, Any] = {
            "dateRange": {"startDate": day(start), "endDate": day(end)},
            "metrics": metrics,
            "maxReportRows": max(1, min(limit, MAX_ROWS)),
        }
        if dimensions:
            spec["dimensions"] = dimensions
        if app_id:
            spec["dimensionFilters"] = [{"dimension": "APP", "matchesAny": {"values": [app_id]}}]
        spec["sortConditions"] = [{"dimension": "DATE", "order": "ASCENDING"}] if "DATE" in dimensions \
            else [{"metric": metrics[0], "order": "DESCENDING"}]
        if account.get("currency"):
            spec["localizationSettings"] = {"currencyCode": account["currency"]}
        res = self.request("POST", f"/accounts/{account['account_id']}/networkReport:generate",
                           body={"reportSpec": spec})
        rows, currency = [], account.get("currency") or None
        for part in res if isinstance(res, list) else [res]:
            if "header" in part:
                currency = (part["header"].get("localizationSettings") or {}).get("currencyCode") or currency
            elif "row" in part:
                rows.append(_row(part["row"]))
        return rows, currency


def _row(row: dict) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for dim, v in (row.get("dimensionValues") or {}).items():
        value = v.get("value")
        if dim == "DATE" and value and len(value) == 8:
            value = f"{value[:4]}-{value[4:6]}-{value[6:]}"
        elif dim == "MONTH" and value and len(value) == 6:
            value = f"{value[:4]}-{value[4:]}"
        if dim in LABELLED:
            out[dim] = v.get("displayLabel") or value
            out[dim + "_ID"] = value
        else:
            out[dim] = value
    for metric, v in (row.get("metricValues") or {}).items():
        if "microsValue" in v:
            out[metric] = round(int(v["microsValue"]) / 1e6, 6)
        elif "integerValue" in v:
            out[metric] = int(v["integerValue"])
        elif "doubleValue" in v:
            out[metric] = round(float(v["doubleValue"]), 4)
    return out


def totals_of(rows: list[dict], metrics: list[str]) -> dict[str, float | int | None]:
    """Totals of the additive metrics, and the ratios recomputed from them."""
    s = {m: sum(r.get(m) or 0 for r in rows) for m in BASE_METRICS}

    def ratio(a, b, scale=1):
        return round(a / b * scale, 4) if b else None

    derived = {
        "ESTIMATED_EARNINGS": round(s["ESTIMATED_EARNINGS"], 4),
        "IMPRESSION_RPM": ratio(s["ESTIMATED_EARNINGS"], s["IMPRESSIONS"], 1000),
        "IMPRESSION_CTR": ratio(s["CLICKS"], s["IMPRESSIONS"]),
        "MATCH_RATE": ratio(s["MATCHED_REQUESTS"], s["AD_REQUESTS"]),
        "SHOW_RATE": ratio(s["IMPRESSIONS"], s["MATCHED_REQUESTS"]),
    }
    return {m: derived.get(m, s.get(m)) for m in metrics}


def resolve_app(apps: list[dict[str, Any]], given: str) -> dict[str, Any]:
    """The AdMob app meant by `given`: its app id (ca-app-pub-...~...), its store
    package name (com.example.acme), or (part of) its name."""
    q = given.strip()
    for a in apps:
        if q == a["app_id"] or (a["package_name"] and q.lower() == a["package_name"].lower()):
            return a
    f = ads.fold(q)
    exact = [a for a in apps if ads.fold(a["name"]) == f]
    hits = exact or [a for a in apps if f in ads.fold(a["name"])
                     or (a["package_name"] and f in a["package_name"].lower())]
    if len(hits) == 1:
        return hits[0]
    listing = ", ".join(f"{a['name']} ({a['package_name'] or a['app_id']})" for a in (hits or apps))
    if hits:
        raise ToolError(f"'{given}' matches several AdMob apps: {listing}")
    raise ToolError(f"No AdMob app matches '{given}'. Apps: {listing}")


def register_admob(mcp: FastMCP, client: AdMobClient) -> None:
    """Register the AdMob tools on the given FastMCP server."""

    async def run(fn):
        return await anyio.to_thread.run_sync(fn)

    @mcp.tool
    async def list_admob_accounts() -> list[dict[str, Any]]:
        """List the AdMob accounts the user can read (publisher id, currency,
        reporting time zone) and their apps (app id, name, store package name)."""

        def fn():
            return [{**a, "apps": client.apps(a["account_id"])} for a in client.accounts()]

        return await run(fn)

    @mcp.tool
    async def admob_network_report(
        account: str | None = None,
        app: str | None = None,
        start_date: str = "28daysAgo",
        end_date: str = "today",
        dimensions: list[str] | None = None,
        metrics: list[str] | None = None,
        compare_previous: bool = False,
        limit: int = 100,
    ) -> dict[str, Any]:
        """AdMob network report (earnings and ad traffic of your apps), with totals.

        account: publisher id (pub-...); may be omitted with a single account.
        app: only this app: its package name (com.example.acme), AdMob app id or name.
        Dates: YYYY-MM-DD, 'today', 'yesterday' or 'NdaysAgo', in the account's
        reporting time zone. Figures arrive about a day late: last_date_with_data
        says the last day with figures, and has_data is false when there are none
        (never read that as a measured zero).
        dimensions: e.g. DATE, MONTH, WEEK, APP, AD_UNIT, COUNTRY, FORMAT,
        PLATFORM, AD_TYPE, APP_VERSION_NAME. None: totals only.
        metrics (default ESTIMATED_EARNINGS, IMPRESSIONS, CLICKS, IMPRESSION_RPM,
        AD_REQUESTS, MATCH_RATE, SHOW_RATE; also MATCHED_REQUESTS, IMPRESSION_CTR).
        ESTIMATED_EARNINGS and IMPRESSION_RPM (eCPM) are in `currency`; rates are
        fractions (0.9 = 90%).
        compare_previous: also the totals of the period of the same length just
        before, with the change in percent."""
        mets = list(metrics) if metrics else list(DEFAULT_METRICS)
        unknown = [m for m in mets if m not in METRICS]
        if unknown:
            raise ToolError(f"Unknown AdMob metrics {unknown}: use {', '.join(sorted(METRICS))}")
        dims = list(dimensions or [])
        ask = mets + [m for m in BASE_METRICS if m not in mets]

        def fn():
            acc = client.resolve(account)
            start, end = ads.date_range(start_date, end_date, ads.today_in(acc["time_zone"]))
            chosen = resolve_app(client.apps(acc["account_id"]), app) if app else None
            app_id = chosen["app_id"] if chosen else None

            def daily(s, e):
                rows, _ = client.report(acc, s, e, ["DATE"], BASE_METRICS, app_id)
                return rows

            rows, currency = client.report(acc, start, end, dims, ask, app_id, limit)
            days = rows if dims == ["DATE"] and len(rows) < limit else daily(start, end)
            result: dict[str, Any] = {
                "account_id": acc["account_id"], "currency": currency,
                "start_date": start.isoformat(), "end_date": end.isoformat(),
                "rows": [{k: v for k, v in r.items() if k not in ask or k in mets} for r in rows],
                "totals": totals_of(days, mets),
                "last_date_with_data": ads.last_date(days, "DATE", COUNTS),
            }
            if chosen:
                result["app"] = {"app_id": chosen["app_id"], "name": chosen["name"]}
            ads.describe(result, SERVICE)

            if compare_previous:
                ps, pe = ads.previous_period(start, end)
                prev_days = daily(ps, pe)
                prev: dict[str, Any] = {
                    "start_date": ps.isoformat(), "end_date": pe.isoformat(), "rows": [],
                    "totals": totals_of(prev_days, mets),
                    "last_date_with_data": ads.last_date(prev_days, "DATE", COUNTS),
                }
                ads.describe(prev, SERVICE)
                del prev["rows"]
                if prev["has_data"] and result["totals"]:
                    prev["change_percent"] = ads.changes(
                        {k: v for k, v in result["totals"].items() if v is not None}, prev["totals"])
                result["previous"] = prev
            return result

        return await run(fn)


INSTRUCTIONS = (
    "Also read-only access to the user's AdMob: apps and network reports "
    "(earnings, impressions, eCPM, match rate)."
)


def setup(mcp: FastMCP) -> str | None:
    """Module entry point: add the AdMob tools if they are configured."""
    refresh = env("GOOGLE_ADMOB_REFRESH_TOKEN").strip()
    client_id = env("GOOGLE_OAUTH_CLIENT_ID").strip()
    client_secret = env("GOOGLE_OAUTH_CLIENT_SECRET").strip()
    if not (refresh and client_id and client_secret):
        log.info("AdMob not configured: AdMob tools disabled")
        return None
    register_admob(mcp, AdMobClient(client_id, client_secret, refresh))
    return INSTRUCTIONS
