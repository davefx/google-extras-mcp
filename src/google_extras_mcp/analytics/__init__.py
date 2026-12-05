# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Marín Carreño

"""Google Analytics (GA4) module, through the official Admin and Data APIs.

Turned on by GOOGLE_ANALYTICS_REFRESH_TOKEN (obtained once with
`google-extras-oauth-token ... analytics`), with the same OAuth client the server
uses for logging in. Read-only: the token has the analytics.readonly scope.

Tools: list_analytics_properties, run_report, run_realtime_report,
get_analytics_fields.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any

import anyio
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from ..config import env
from ..google_api import GoogleApiClient

log = logging.getLogger("google_extras_mcp.analytics")

ADMIN_BASE = "https://analyticsadmin.googleapis.com/v1beta"
DATA_BASE = "https://analyticsdata.googleapis.com/v1beta"

DEFAULT_METRICS = ["activeUsers", "sessions", "screenPageViews"]
MATCH_TYPES = {"exact": "EXACT", "contains": "CONTAINS", "begins_with": "BEGINS_WITH",
               "ends_with": "ENDS_WITH"}
MAX_ROWS = 100000
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}|today|yesterday|\d+daysAgo")


class AnalyticsClient(GoogleApiClient):
    base_url = DATA_BASE
    service = "Google Analytics"
    PROPERTIES_TTL = 300

    def __init__(self, client_id: str, client_secret: str, refresh_token: str):
        super().__init__(client_id, client_secret, refresh_token)
        self._props: list[dict[str, str]] | None = None
        self._props_at = 0.0

    def properties(self) -> list[dict[str, str]]:
        now = time.monotonic()
        if self._props is not None and now - self._props_at < self.PROPERTIES_TTL:
            return self._props
        props: list[dict[str, str]] = []
        token = None
        while True:
            params = {"pageSize": 200}
            if token:
                params["pageToken"] = token
            res = self.request("GET", ADMIN_BASE + "/accountSummaries", params=params)
            for account in res.get("accountSummaries", []):
                for p in account.get("propertySummaries", []):
                    props.append({
                        "property_id": p.get("property", "").removeprefix("properties/"),
                        "name": p.get("displayName", ""),
                        "account": account.get("displayName", ""),
                    })
            token = res.get("nextPageToken")
            if not token:
                break
        self._props, self._props_at = props, now
        return props

    def resolve(self, given: str) -> str:
        return resolve_property(self.properties(), given)


def _fold(text: str) -> str:
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFKD", text.lower())
                   if not unicodedata.combining(c))


def resolve_property(props: list[dict[str, str]], given: str) -> str:
    """Find the GA4 property meant by `given`: its numeric id, 'properties/<id>',
    or (part of) its display name, ignoring case and accents."""
    given = given.strip().removeprefix("properties/")
    if given.isdigit():
        return given
    q = _fold(given)
    exact = [p for p in props if _fold(p["name"]) == q]
    if len(exact) == 1:
        return exact[0]["property_id"]
    hits = [p for p in props if q in _fold(p["name"])]
    if len(hits) == 1:
        return hits[0]["property_id"]
    if hits:
        raise ToolError(f"'{given}' matches several properties: "
                        + ", ".join(f"{p['name']} ({p['property_id']})" for p in hits))
    raise ToolError(f"No Google Analytics property matches '{given}'. Properties: "
                    + ", ".join(f"{p['name']} ({p['property_id']})" for p in props))


def _check_date(value: str, name: str) -> str:
    if not DATE_RE.fullmatch(value):
        raise ToolError(f"{name} must be YYYY-MM-DD, 'today', 'yesterday' or 'NdaysAgo', not '{value}'")
    return value


def _filter_expr(f: dict) -> dict:
    dimension = f.get("dimension")
    if not dimension or "value" not in f:
        raise ToolError("Each filter needs a 'dimension' and a 'value'")
    match = str(f.get("match", "exact")).lower()
    if match not in MATCH_TYPES:
        raise ToolError(f"Filter match must be one of {', '.join(MATCH_TYPES)}")
    return {"filter": {"fieldName": dimension, "stringFilter": {
        "matchType": MATCH_TYPES[match], "value": str(f["value"]), "caseSensitive": False}}}


def _value(raw: str, kind: str) -> int | float | str:
    try:
        if kind == "TYPE_INTEGER":
            return int(raw)
        return round(float(raw), 4)
    except (TypeError, ValueError):
        return raw


def serialize_report(res: dict) -> dict[str, Any]:
    dims = [h["name"] for h in res.get("dimensionHeaders", [])]
    mets = [(h["name"], h.get("type", "")) for h in res.get("metricHeaders", [])]

    def metrics_of(row):
        return {name: _value(v.get("value"), kind)
                for (name, kind), v in zip(mets, row.get("metricValues", []))}

    rows = []
    for r in res.get("rows", []):
        row = {d: v.get("value") for d, v in zip(dims, r.get("dimensionValues", []))}
        row.update(metrics_of(r))
        rows.append(row)
    data: dict[str, Any] = {"rows": rows, "row_count": res.get("rowCount", len(rows))}
    if res.get("totals"):
        data["totals"] = metrics_of(res["totals"][0])
    return data


def register_analytics(mcp: FastMCP, client: AnalyticsClient) -> None:
    """Register the Google Analytics tools on the given FastMCP server."""

    async def run(fn):
        return await anyio.to_thread.run_sync(fn)

    @mcp.tool
    async def list_analytics_properties() -> list[dict[str, str]]:
        """List the Google Analytics (GA4) properties the user can read, with
        their numeric id and account."""
        return await run(client.properties)

    @mcp.tool
    async def run_report(
        property: str,
        metrics: list[str] | None = None,
        dimensions: list[str] | None = None,
        start_date: str = "28daysAgo",
        end_date: str = "today",
        filters: list[dict[str, str]] | None = None,
        order_by: str | None = None,
        ascending: bool = False,
        limit: int = 25,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Run a Google Analytics (GA4) report.

        property: numeric id, or (part of) the property's name.
        metrics: GA4 API names, default activeUsers, sessions, screenPageViews.
        Common ones: totalUsers, newUsers, engagedSessions, engagementRate,
        averageSessionDuration, bounceRate, eventCount, conversions, keyEvents.
        dimensions: e.g. date, pagePath, pageTitle, landingPage,
        sessionDefaultChannelGroup, sessionSource, sessionMedium, country, city,
        deviceCategory, eventName. Use get_analytics_fields for the full list.
        Dates: YYYY-MM-DD, 'today', 'yesterday' or 'NdaysAgo'.
        filters: all must match, each {dimension, value, match} with match one of
        exact (default), contains, begins_with, ends_with; case-insensitive.
        order_by: a metric or dimension of the report (default: the first metric),
        descending unless ascending is true. Totals are included."""
        mets = DEFAULT_METRICS if metrics is None else list(metrics)
        if not mets:
            raise ToolError("Give at least one metric")
        dims = list(dimensions or [])
        body: dict[str, Any] = {
            "dateRanges": [{"startDate": _check_date(start_date, "start_date"),
                            "endDate": _check_date(end_date, "end_date")}],
            "metrics": [{"name": m} for m in mets],
            "limit": max(1, min(limit, MAX_ROWS)),
            "metricAggregations": ["TOTAL"],
        }
        if offset:
            body["offset"] = max(0, offset)
        if dims:
            body["dimensions"] = [{"name": d} for d in dims]
        if filters:
            exprs = [_filter_expr(f) for f in filters]
            body["dimensionFilter"] = exprs[0] if len(exprs) == 1 else {"andGroup": {"expressions": exprs}}
        key = order_by or mets[0]
        if key in mets:
            body["orderBys"] = [{"metric": {"metricName": key}, "desc": not ascending}]
        elif key in dims:
            body["orderBys"] = [{"dimension": {"dimensionName": key}, "desc": not ascending}]
        else:
            raise ToolError(f"order_by must be one of the report's metrics or dimensions, not '{key}'")

        def fn():
            pid = client.resolve(property)
            res = client.request("POST", f"/properties/{pid}:runReport", body=body)
            data = serialize_report(res)
            data.update({"property_id": pid, "start_date": start_date, "end_date": end_date})
            return data

        return await run(fn)

    @mcp.tool
    async def run_realtime_report(
        property: str,
        metrics: list[str] | None = None,
        dimensions: list[str] | None = None,
        limit: int = 25,
    ) -> dict[str, Any]:
        """What is happening on the site right now (the last 30 minutes): by
        default active users. Useful dimensions: country, city, deviceCategory,
        unifiedScreenName, eventName, minutesAgo."""
        body: dict[str, Any] = {"metrics": [{"name": m} for m in (metrics or ["activeUsers"])]}
        if dimensions:
            body["dimensions"] = [{"name": d} for d in dimensions]
        body["limit"] = max(1, min(limit, MAX_ROWS))

        def fn():
            pid = client.resolve(property)
            data = serialize_report(client.request("POST", f"/properties/{pid}:runRealtimeReport", body=body))
            data["property_id"] = pid
            return data

        return await run(fn)

    @mcp.tool
    async def get_analytics_fields(property: str, search: str | None = None) -> dict[str, Any]:
        """The dimensions and metrics a property offers (including its custom
        ones). Without `search`, only their API names; with it, the matching
        fields with their description."""

        def fn():
            pid = client.resolve(property)
            res = client.request("GET", f"/properties/{pid}/metadata")
            if not search:
                return {"dimensions": [d["apiName"] for d in res.get("dimensions", [])],
                        "metrics": [m["apiName"] for m in res.get("metrics", [])]}
            q = _fold(search)

            def pick(items):
                return [{"name": i["apiName"], "ui_name": i.get("uiName"),
                         "category": i.get("category"), "description": i.get("description")}
                        for i in items
                        if q in _fold(" ".join([i["apiName"], i.get("uiName", ""), i.get("description", "")]))]

            return {"dimensions": pick(res.get("dimensions", [])), "metrics": pick(res.get("metrics", []))}

        return await run(fn)


INSTRUCTIONS = (
    "Also read access to the user's Google Analytics (GA4): properties, reports "
    "and realtime data."
)


def setup(mcp: FastMCP) -> str | None:
    """Module entry point: add the Google Analytics tools if they are configured."""
    refresh = env("GOOGLE_ANALYTICS_REFRESH_TOKEN").strip()
    client_id = env("GOOGLE_OAUTH_CLIENT_ID").strip()
    client_secret = env("GOOGLE_OAUTH_CLIENT_SECRET").strip()
    if not (refresh and client_id and client_secret):
        log.info("Google Analytics not configured: analytics tools disabled")
        return None
    register_analytics(mcp, AnalyticsClient(client_id, client_secret, refresh))
    return INSTRUCTIONS
