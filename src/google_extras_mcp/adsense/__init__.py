# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Marín Carreño

"""AdSense module, through the official AdSense Management API v2.

Turned on by GOOGLE_ADSENSE_REFRESH_TOKEN (obtained once with
`google-extras-oauth-token ... adsense`), with the same OAuth client the server
uses for logging in. Read-only: the token has the adsense.readonly scope, and the
module only sends GET requests. It never changes any ad setting.

Tools: list_adsense_accounts, adsense_report, adsense_payments, adsense_alerts.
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
from ..config import env
from ..google_api import GoogleApiClient

log = logging.getLogger("google_extras_mcp.adsense")

ADSENSE_BASE = "https://adsense.googleapis.com/v2"
SERVICE = "AdSense"

DEFAULT_METRICS = ["ESTIMATED_EARNINGS", "PAGE_VIEWS", "PAGE_VIEWS_RPM", "IMPRESSIONS",
                   "CLICKS", "IMPRESSIONS_CTR"]
# Counts that tell whether a day has figures at all.
PROBE_METRICS = ["PAGE_VIEWS", "AD_REQUESTS", "IMPRESSIONS", "ESTIMATED_EARNINGS"]
MAX_ROWS = 100000


class AdSenseClient(GoogleApiClient):
    base_url = ADSENSE_BASE
    service = "AdSense"
    ACCOUNTS_TTL = 300

    def __init__(self, client_id: str, client_secret: str, refresh_token: str):
        super().__init__(client_id, client_secret, refresh_token)
        self._accounts: list[dict[str, str]] | None = None
        self._accounts_at = 0.0

    def accounts(self) -> list[dict[str, str]]:
        now = time.monotonic()
        if self._accounts is None or now - self._accounts_at > self.ACCOUNTS_TTL:
            accounts, token = [], None
            while True:
                params = {"pageSize": 50}
                if token:
                    params["pageToken"] = token
                res = self.request("GET", "/accounts", params=params)
                for a in res.get("accounts", []):
                    accounts.append({
                        "account_id": a.get("name", "").removeprefix("accounts/"),
                        "name": a.get("displayName", ""),
                        "time_zone": (a.get("timeZone") or {}).get("id", ""),
                        "state": a.get("state", ""),
                    })
                token = res.get("nextPageToken")
                if not token:
                    break
            self._accounts, self._accounts_at = accounts, now
        return self._accounts

    def resolve(self, given: str | None) -> dict[str, str]:
        return resolve_account(self.accounts(), given, SERVICE)

    def report(self, account_id: str, start: dt.date, end: dt.date, dimensions: list[str],
               metrics: list[str], filters: list[str], limit: int = MAX_ROWS) -> dict[str, Any]:
        params: dict[str, Any] = {
            "dateRange": "CUSTOM",
            "startDate.year": start.year, "startDate.month": start.month, "startDate.day": start.day,
            "endDate.year": end.year, "endDate.month": end.month, "endDate.day": end.day,
            "metrics": metrics,
            "limit": max(1, min(limit, MAX_ROWS)),
        }
        if dimensions:
            params["dimensions"] = dimensions
            params["orderBy"] = "+DATE" if "DATE" in dimensions else "-" + metrics[0]
        if filters:
            params["filters"] = filters
        return self.request("GET", f"/accounts/{account_id}/reports:generate", params=params)


def resolve_account(accounts: list[dict[str, str]], given: str | None, service: str) -> dict[str, str]:
    """The account meant by `given`: its publisher id (pub-...), 'accounts/pub-...',
    or (part of) its name. Without `given`, the only account."""
    listing = ", ".join(f"{a.get('name') or a['account_id']} ({a['account_id']})" for a in accounts)
    if not accounts:
        raise ToolError(f"The Google account has no {service} account")
    if not given or not given.strip():
        if len(accounts) == 1:
            return accounts[0]
        raise ToolError(f"Several {service} accounts; say which: {listing}")
    q = given.strip().removeprefix("accounts/")
    for a in accounts:
        if a["account_id"] == q:
            return a
    hits = [a for a in accounts if ads.fold(q) in ads.fold(a.get("name"))]
    if len(hits) == 1:
        return hits[0]
    raise ToolError(f"No single {service} account matches '{given}'. Accounts: {listing}")


def _date(d: dict | None) -> str | None:
    if not d:
        return None
    return f"{d['year']:04d}-{d['month']:02d}-{d['day']:02d}"


def _number(raw: str | None, kind: str) -> int | float | str | None:
    if raw is None:
        return None
    try:
        if kind in ("METRIC_TALLY", "METRIC_MILLISECONDS"):
            return int(raw)
        return round(float(raw), 4)
    except ValueError:
        return raw


def serialize_report(res: dict, metrics: list[str] | None = None) -> dict[str, Any]:
    """Rows as {dimension or metric: value}, numbers as numbers, money in the
    account's currency (AdSense already gives it as an amount, not micros).
    `metrics` restricts the metrics shown (the others were only asked to find
    the days with data)."""
    headers = res.get("headers", [])
    keep = [metrics is None or h["type"] == "DIMENSION" or h["name"] in metrics for h in headers]

    def convert(cells, with_dimensions=True):
        out = {}
        for h, k, c in zip(headers, keep, cells):
            if not k:
                continue
            if h["type"] == "DIMENSION":
                if with_dimensions:
                    out[h["name"]] = c.get("value")
            else:
                out[h["name"]] = _number(c.get("value"), h["type"])
        return out

    rows = [convert(r.get("cells", [])) for r in res.get("rows", [])]
    totals = convert(res["totals"]["cells"], False) if res.get("totals") and rows else None
    currency = next((h.get("currencyCode") for h in headers if h.get("currencyCode")), None)
    return {"rows": rows, "totals": totals, "currency": currency}


def register_adsense(mcp: FastMCP, client: AdSenseClient) -> None:
    """Register the AdSense tools on the given FastMCP server."""

    async def run(fn):
        return await anyio.to_thread.run_sync(fn)

    @mcp.tool
    async def list_adsense_accounts() -> list[dict[str, Any]]:
        """List the AdSense accounts the user can read (publisher id, time zone,
        state) and their sites (domains)."""

        def fn():
            out = []
            for a in client.accounts():
                res = client.request("GET", f"/accounts/{a['account_id']}/sites", params={"pageSize": 1000})
                sites = [{"domain": s.get("domain"), "state": s.get("state"),
                          "auto_ads": bool(s.get("autoAdsEnabled"))} for s in res.get("sites", [])]
                out.append({**a, "sites": sites})
            return out

        return await run(fn)

    @mcp.tool
    async def adsense_report(
        account: str | None = None,
        start_date: str = "28daysAgo",
        end_date: str = "today",
        dimensions: list[str] | None = None,
        metrics: list[str] | None = None,
        domain: str | None = None,
        filters: list[str] | None = None,
        compare_previous: bool = False,
        limit: int = 100,
    ) -> dict[str, Any]:
        """AdSense earnings and traffic report, with totals.

        account: publisher id (pub-...) or name; may be omitted with a single account.
        Dates: YYYY-MM-DD, 'today', 'yesterday' or 'NdaysAgo', in the account's
        time zone. Figures arrive about a day late: last_date_with_data says the
        last day with figures, and has_data is false when there are none at all
        (never read that as a measured zero).
        dimensions: e.g. DATE, MONTH, DOMAIN_NAME, AD_UNIT_NAME, COUNTRY_NAME,
        PLATFORM_TYPE_NAME, URL_CHANNEL_NAME. None: totals only.
        metrics (default ESTIMATED_EARNINGS, PAGE_VIEWS, PAGE_VIEWS_RPM, IMPRESSIONS,
        CLICKS, IMPRESSIONS_CTR): any AdSense metric, e.g. AD_REQUESTS,
        IMPRESSIONS_RPM, COST_PER_CLICK, ACTIVE_VIEW_VIEWABILITY. Money is in
        `currency`; ratios (CTR, coverage, viewability) are fractions (0.012 = 1.2%).
        domain: only this site (matches DOMAIN_NAME containing it).
        filters: raw AdSense filters, all must match, e.g. 'COUNTRY_CODE==ES',
        'AD_UNIT_NAME=@banner'.
        compare_previous: also the totals of the period of the same length just
        before, with the change in percent."""
        mets = list(metrics) if metrics else list(DEFAULT_METRICS)
        dims = list(dimensions or [])
        flt = list(filters or []) + ([f"DOMAIN_NAME=@{domain.strip()}"] if domain else [])

        def fn():
            acc = client.resolve(account)
            aid = acc["account_id"]
            start, end = ads.date_range(start_date, end_date, ads.today_in(acc["time_zone"]))

            res = serialize_report(client.report(aid, start, end, dims, mets, flt, limit))
            if "DATE" in dims and any(m in mets for m in PROBE_METRICS):
                last = ads.last_date(res["rows"], "DATE", tuple(PROBE_METRICS))
            else:
                probe = serialize_report(client.report(aid, start, end, ["DATE"], PROBE_METRICS, flt))
                last = ads.last_date(probe["rows"], "DATE", tuple(PROBE_METRICS))
            result: dict[str, Any] = {
                "account_id": aid, "currency": res["currency"],
                "start_date": start.isoformat(), "end_date": end.isoformat(),
                "rows": res["rows"], "totals": res["totals"], "last_date_with_data": last,
            }
            if domain:
                result["domain"] = domain.strip()
            ads.describe(result, SERVICE)

            if compare_previous:
                ps, pe = ads.previous_period(start, end)
                ask = mets + [m for m in PROBE_METRICS if m not in mets]
                prev_res = client.report(aid, ps, pe, ["DATE"], ask, flt)
                every = serialize_report(prev_res)
                shown = serialize_report(prev_res, mets)
                prev: dict[str, Any] = {
                    "start_date": ps.isoformat(), "end_date": pe.isoformat(),
                    "rows": [], "totals": shown["totals"],
                    "last_date_with_data": ads.last_date(every["rows"], "DATE", tuple(PROBE_METRICS)),
                }
                ads.describe(prev, SERVICE)
                del prev["rows"]
                if prev["has_data"] and result["totals"]:
                    prev["change_percent"] = ads.changes(result["totals"], prev["totals"])
                result["previous"] = prev
            return result

        return await run(fn)

    @mcp.tool
    async def adsense_payments(account: str | None = None) -> dict[str, Any]:
        """AdSense payments: the unpaid balance and the payments made, as AdSense
        formats them (with the currency)."""

        def fn():
            aid = client.resolve(account)["account_id"]
            res = client.request("GET", f"/accounts/{aid}/payments")
            payments = [{"date": _date(p.get("date")), "amount": p.get("amount"),
                         "unpaid": p.get("name", "").endswith("/unpaid")}
                        for p in res.get("payments", [])]
            return {"account_id": aid, "payments": payments}

        return await run(fn)

    @mcp.tool
    async def adsense_alerts(account: str | None = None) -> dict[str, Any]:
        """AdSense alerts (ads.txt, payments, account issues...) and policy issues
        (pages or sites with restricted or disabled ad serving)."""

        def fn():
            aid = client.resolve(account)["account_id"]
            res = client.request("GET", f"/accounts/{aid}/alerts")
            out: dict[str, Any] = {
                "account_id": aid,
                "alerts": [{"severity": a.get("severity"), "type": a.get("type"),
                            "message": a.get("message")} for a in res.get("alerts", [])],
            }
            try:
                issues, token = [], None
                while True:
                    params = {"pageSize": 1000, **({"pageToken": token} if token else {})}
                    pres = client.request("GET", f"/accounts/{aid}/policyIssues", params=params)
                    issues += pres.get("policyIssues", [])
                    token = pres.get("nextPageToken")
                    if not token:
                        break
            except ToolError as e:
                out["policy_issues"] = None
                out["policy_issues_error"] = str(e)
                return out
            out["policy_issues"] = [{
                "site": i.get("site"), "site_section": i.get("siteSection"), "uri": i.get("uri"),
                "entity_type": i.get("entityType"), "action": i.get("action"),
                "topics": [{"topic": t.get("topic"), "must_fix": bool(t.get("mustFix"))}
                           for t in i.get("policyTopics", [])],
                "first_detected": _date(i.get("firstDetectedDate")),
                "last_detected": _date(i.get("lastDetectedDate")),
                "warning_escalation_date": _date(i.get("warningEscalationDate")),
                "ad_requests": int(i["adRequestCount"]) if i.get("adRequestCount") else None,
            } for i in issues]
            return out

        return await run(fn)


INSTRUCTIONS = (
    "Also read-only access to the user's AdSense: earnings and traffic reports, "
    "payments, alerts and policy issues."
)


def setup(mcp: FastMCP) -> str | None:
    """Module entry point: add the AdSense tools if they are configured."""
    refresh = env("GOOGLE_ADSENSE_REFRESH_TOKEN").strip()
    client_id = env("GOOGLE_OAUTH_CLIENT_ID").strip()
    client_secret = env("GOOGLE_OAUTH_CLIENT_SECRET").strip()
    if not (refresh and client_id and client_secret):
        log.info("AdSense not configured: AdSense tools disabled")
        return None
    register_adsense(mcp, AdSenseClient(client_id, client_secret, refresh))
    return INSTRUCTIONS
