# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Marín Carreño

"""PageSpeed Insights + Chrome UX Report (CrUX) module.

Turned on by GOOGLE_PAGESPEED_API_KEY: an API key of the Google Cloud project,
with the PageSpeed Insights API and the Chrome UX Report API enabled (best
restricted to those two). Both APIs give public data, so no OAuth is needed.

Tools: pagespeed (a Lighthouse run plus Chrome's field data), crux_record (real
users' Core Web Vitals over the last 28 days) and crux_history (their weekly trend).
"""

from __future__ import annotations

import logging
import urllib.parse
from typing import Any

import anyio
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from ..config import env
from ..google_api import ApiKeyClient

log = logging.getLogger("google_extras_mcp.pagespeed")

PSI_URL = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"
CRUX_BASE = "https://chromeuxreport.googleapis.com/v1"

CATEGORIES = {
    "performance": "PERFORMANCE",
    "accessibility": "ACCESSIBILITY",
    "best-practices": "BEST_PRACTICES",
    "seo": "SEO",
}
STRATEGIES = ("mobile", "desktop")
FORM_FACTORS = ("PHONE", "DESKTOP", "TABLET")
LAB_METRICS = {
    "first-contentful-paint": "first_contentful_paint",
    "largest-contentful-paint": "largest_contentful_paint",
    "total-blocking-time": "total_blocking_time",
    "cumulative-layout-shift": "cumulative_layout_shift",
    "speed-index": "speed_index",
}
# CrUX metrics worth reporting, in this order, with the name they are shown under.
CRUX_METRICS = {
    "largest_contentful_paint": "largest_contentful_paint",
    "interaction_to_next_paint": "interaction_to_next_paint",
    "cumulative_layout_shift": "cumulative_layout_shift",
    "first_contentful_paint": "first_contentful_paint",
    "experimental_time_to_first_byte": "time_to_first_byte",
    "round_trip_time": "round_trip_time",
}
HISTORY_METRICS = ["largest_contentful_paint", "interaction_to_next_paint", "cumulative_layout_shift"]
MAX_FINDINGS = 10


class PageSpeedClient(ApiKeyClient):
    base_url = PSI_URL
    service = "PageSpeed Insights"
    timeout = 120  # a Lighthouse run can take close to a minute


class CruxClient(ApiKeyClient):
    base_url = CRUX_BASE
    service = "Chrome UX Report"


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


def _as_url(value: str) -> str:
    value = value.strip()
    if "://" not in value:
        value = "https://" + value
    parts = urllib.parse.urlsplit(value)
    return urllib.parse.urlunsplit((parts.scheme.lower(), parts.netloc.lower(),
                                    parts.path or "/", parts.query, ""))


def _origin(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def _number(value: Any) -> float | int | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = float(value)
    if isinstance(value, float) and value.is_integer() and value > 10:
        return int(value)
    return value


def _score(value: Any) -> int | None:
    return None if value is None else round(value * 100)


def _date(d: dict | None) -> str | None:
    if not d:
        return None
    return f"{d['year']:04d}-{d['month']:02d}-{d['day']:02d}"


def _form_factor(value: str | None) -> str | None:
    if value is None:
        return None
    ff = value.strip().upper()
    if ff not in FORM_FACTORS:
        raise ToolError("form_factor must be phone, desktop or tablet (or nothing, for all)")
    return ff


# --------------------------------------------------------------------------
# Serializers
# --------------------------------------------------------------------------


def _field(experience: dict | None) -> dict[str, Any] | None:
    if not experience or not experience.get("metrics"):
        return None
    metrics = {}
    for name, m in experience["metrics"].items():
        p75 = m.get("percentile")
        if name == "CUMULATIVE_LAYOUT_SHIFT_SCORE" and p75 is not None:
            p75 = p75 / 100  # PSI reports CLS multiplied by 100
        metrics[name] = {"p75": p75, "category": m.get("category")}
    return {"overall": experience.get("overall_category"), "metrics": metrics}


def serialize_pagespeed(res: dict) -> dict[str, Any]:
    lh = res.get("lighthouseResult", {})
    audits = lh.get("audits", {})
    data: dict[str, Any] = {
        "final_url": lh.get("finalUrl") or res.get("id"),
        "fetched": lh.get("fetchTime"),
        "scores": {name: _score(c.get("score")) for name, c in lh.get("categories", {}).items()},
    }
    lab = {}
    for audit_id, name in LAB_METRICS.items():
        a = audits.get(audit_id)
        if a and a.get("numericValue") is not None:
            value = a["numericValue"]
            value = round(value, 4) if audit_id == "cumulative-layout-shift" else round(value)
            lab[name] = {"value": value, "display": a.get("displayValue"), "score": _score(a.get("score"))}
    data["lab"] = lab

    # Metrics and hidden audits (such as Time to Interactive) are not findings.
    skip = set(LAB_METRICS) | {"interactive"}
    for category in lh.get("categories", {}).values():
        for ref in category.get("auditRefs") or []:
            if ref.get("group") in ("metrics", "hidden"):
                skip.add(ref.get("id"))

    opportunities, diagnostics = [], []
    for audit_id, a in audits.items():
        score = a.get("score")
        if audit_id in skip or score is None or score >= 0.9:
            continue
        if a.get("scoreDisplayMode") in ("notApplicable", "informative", "manual", "error"):
            continue
        details = a.get("details") or {}
        item = {"id": audit_id, "title": a.get("title"), "score": _score(score)}
        if a.get("displayValue"):
            item["display"] = a["displayValue"]
        # Lighthouse 13 gives estimated savings per metric; older versions overallSavingsMs.
        savings = max([details.get("overallSavingsMs") or 0,
                       *(v or 0 for v in (a.get("metricSavings") or {}).values())])
        if savings > 0:
            item["savings_ms"] = round(savings)
            opportunities.append(item)
        else:
            diagnostics.append(item)
    opportunities.sort(key=lambda o: -o["savings_ms"])
    diagnostics.sort(key=lambda d: d["score"])
    data["opportunities"] = opportunities[:MAX_FINDINGS]
    data["diagnostics"] = diagnostics[:MAX_FINDINGS]

    field = {"page": _field(res.get("loadingExperience")),
             "origin": _field(res.get("originLoadingExperience"))}
    if res.get("loadingExperience", {}).get("origin_fallback"):
        field["page"] = None
    data["field"] = {k: v for k, v in field.items() if v}
    if not data["field"]:
        data["field_note"] = ("No real-user data for this form factor in PageSpeed; "
                              "crux_record may still have it for all devices or the origin.")
    return data


def serialize_crux(record: dict) -> dict[str, Any]:
    metrics = {}
    raw = record.get("metrics", {})
    form_factors = (raw.get("form_factors") or {}).get("fractions")
    for crux_name, name in CRUX_METRICS.items():
        m = raw.get(crux_name)
        if not m or "percentiles" not in m:
            continue
        item = {"p75": _number(m["percentiles"].get("p75"))}
        hist = m.get("histogram", [])
        if len(hist) == 3:
            for key, bin_ in zip(("good", "needs_improvement", "poor"), hist):
                item[key] = round(bin_.get("density", 0), 4)
        metrics[name] = item
    period = record.get("collectionPeriod", {})
    data: dict[str, Any] = {
        "key": record.get("key", {}),
        "metrics": metrics,
        "period": {"first": _date(period.get("firstDate")), "last": _date(period.get("lastDate"))},
    }
    if form_factors:
        data["form_factors"] = form_factors
    return data


# --------------------------------------------------------------------------
# Tools
# --------------------------------------------------------------------------


def register_pagespeed(mcp: FastMCP, psi: PageSpeedClient, crux: CruxClient) -> None:
    """Register the PageSpeed Insights and CrUX tools on the given FastMCP server."""

    async def run(fn):
        return await anyio.to_thread.run_sync(fn)

    def crux_query(path: str, url: str, form_factor: str | None, extra: dict | None = None):
        """Query CrUX for a page, falling back to its origin when the page has too
        little traffic. A bare host means the whole origin."""
        target = _as_url(url)
        bare = "/" not in url.strip().split("://", 1)[-1].rstrip("/")
        keys = [("origin", _origin(target))] if bare else [("url", target), ("origin", _origin(target))]
        for level, value in keys:
            body = {level: value}
            if form_factor:
                body["formFactor"] = form_factor
            body.update(extra or {})
            try:
                return level, crux.request("POST", path, body=body)
            except ToolError as e:
                if ": 404 " not in str(e):
                    raise
        raise ToolError(f"There is no Chrome UX Report data for {url}: the site (or its "
                        "pages, with that form factor) has too few Chrome visits to be reported.")

    @mcp.tool
    async def pagespeed(
        url: str,
        strategy: str = "mobile",
        categories: list[str] | None = None,
    ) -> dict[str, Any]:
        """Run PageSpeed Insights (Lighthouse) on a public URL: scores, lab metrics
        (FCP, LCP, TBT, CLS, Speed Index), the failing audits with the biggest
        savings first, and Chrome's real-user field data for the page and its
        origin when there is enough traffic. Takes 10-60 seconds.

        strategy: mobile (default) or desktop.
        categories: any of performance (default), accessibility, best-practices, seo."""
        strategy = strategy.strip().lower()
        if strategy not in STRATEGIES:
            raise ToolError("strategy must be mobile or desktop")
        cats = categories or ["performance"]
        unknown = [c for c in cats if c not in CATEGORIES]
        if unknown:
            raise ToolError(f"Unknown category {unknown}: use {', '.join(CATEGORIES)}")
        params = {"url": _as_url(url), "strategy": strategy.upper(),
                  "category": [CATEGORIES[c] for c in cats]}

        def fn():
            data = serialize_pagespeed(psi.request("GET", "", params=params))
            data["strategy"] = strategy
            return data

        return await run(fn)

    @mcp.tool
    async def crux_record(url: str, form_factor: str | None = None) -> dict[str, Any]:
        """Core Web Vitals of real Chrome users over the last 28 days, from the
        Chrome UX Report: for each metric (LCP, INP, CLS, FCP, TTFB...) its 75th
        percentile and the share of good / needs-improvement / poor visits.

        url: a page, or a bare host ('example.com') for the whole origin. A page
        with too little traffic falls back to its origin (said in 'note').
        form_factor: phone, desktop or tablet; nothing means all devices."""
        ff = _form_factor(form_factor)

        def fn():
            level, res = crux_query("/records:queryRecord", url, ff)
            data = serialize_crux(res.get("record", {}))
            data["level"] = level
            if level == "origin" and "/" in url.strip().split("://", 1)[-1].rstrip("/"):
                data["note"] = "The page has not enough Chrome traffic: these are its origin's figures."
            return data

        return await run(fn)

    @mcp.tool
    async def crux_history(url: str, form_factor: str | None = None,
                           metrics: list[str] | None = None) -> dict[str, Any]:
        """Weekly trend of the Core Web Vitals of real Chrome users (75th
        percentile of each 28-day window, about the last 6 months), from the
        Chrome UX Report History API.

        url: a page, or a bare host for the whole origin (falls back to the origin
        when the page has too little traffic).
        form_factor: phone, desktop or tablet; nothing means all devices.
        metrics: CrUX metric names (default largest_contentful_paint,
        interaction_to_next_paint, cumulative_layout_shift); others are
        first_contentful_paint and experimental_time_to_first_byte."""
        ff = _form_factor(form_factor)
        wanted = list(metrics or HISTORY_METRICS)

        def fn():
            level, res = crux_query("/records:queryHistoryRecord", url, ff, {"metrics": wanted})
            record = res.get("record", {})
            ends = [_date(p.get("lastDate")) for p in record.get("collectionPeriods", [])]
            series = [{"end": end} for end in ends]
            for name, m in record.get("metrics", {}).items():
                p75s = m.get("percentilesTimeseries", {}).get("p75s", [])
                for row, value in zip(series, p75s):
                    row[name] = _number(value)
            return {"key": record.get("key", {}), "level": level, "series": series}

        return await run(fn)


INSTRUCTIONS = (
    "Also PageSpeed Insights (Lighthouse audits of any public URL) and the Chrome UX "
    "Report (real users' Core Web Vitals and their trend)."
)


def setup(mcp: FastMCP) -> str | None:
    """Module entry point: add the PageSpeed/CrUX tools if an API key is configured."""
    key = env("GOOGLE_PAGESPEED_API_KEY").strip()
    if not key:
        log.info("GOOGLE_PAGESPEED_API_KEY not set: PageSpeed tools disabled")
        return None
    register_pagespeed(mcp, PageSpeedClient(key), CruxClient(key))
    return INSTRUCTIONS
