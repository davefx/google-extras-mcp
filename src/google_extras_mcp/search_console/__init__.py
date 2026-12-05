# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Marín Carreño

"""Google Search Console module, through the official Search Console API.

Turned on by GOOGLE_SEARCH_CONSOLE_REFRESH_TOKEN (obtained once with
`google-extras-oauth-token ... search-console`), with the same OAuth client the
server uses for logging in.

Tools: list_sites, search_analytics, inspect_url, list_sitemaps, submit_sitemap.
Properties and sitemaps are never removed through the server.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
import time
import urllib.parse
from typing import Any

import anyio
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from ..config import env
from ..google_api import GoogleApiClient

log = logging.getLogger("google_extras_mcp.search_console")

API_BASE = "https://searchconsole.googleapis.com"

DIMENSIONS = ("query", "page", "country", "device", "date", "searchAppearance")
SEARCH_TYPES = ("web", "image", "video", "news", "discover", "googleNews")
DEVICES = ("DESKTOP", "MOBILE", "TABLET")
MAX_ROWS = 25000  # the API's own limit per request
DOMAIN_PREFIX = "sc-domain:"


class SearchConsoleClient(GoogleApiClient):
    base_url = API_BASE
    service = "Search Console"
    SITES_TTL = 300  # seconds the list of properties is cached for

    def __init__(self, client_id: str, client_secret: str, refresh_token: str):
        super().__init__(client_id, client_secret, refresh_token)
        self._sites: list[dict[str, Any]] | None = None
        self._sites_at = 0.0

    def sites(self) -> list[dict[str, Any]]:
        now = time.monotonic()
        if self._sites is None or now - self._sites_at > self.SITES_TTL:
            self._sites = self.request("GET", "/webmasters/v3/sites").get("siteEntry", [])
            self._sites_at = now
        return self._sites

    def resolve(self, given: str) -> str:
        return resolve_site([s["siteUrl"] for s in self.sites()], given)


def _quote(value: str) -> str:
    return urllib.parse.quote(value, safe="")


def _as_url(value: str) -> str:
    value = value.strip()
    if "://" not in value:
        value = "https://" + value
    parts = urllib.parse.urlsplit(value)
    return urllib.parse.urlunsplit((parts.scheme.lower(), parts.netloc.lower(),
                                    parts.path or "/", parts.query, ""))


def _in_domain(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def resolve_site(site_urls: list[str], given: str) -> str:
    """Find the Search Console property meant by `given`.

    `given` can be a property exactly as Search Console names it
    ("sc-domain:example.com", "https://example.com/"), a bare host ("example.com"),
    or any URL inside a property. A bare host picks its domain property if there
    is one; otherwise the most specific URL-prefix property wins, and a domain
    property covers its subdomains."""
    given = given.strip()
    if given in site_urls:
        return given
    if given.startswith(DOMAIN_PREFIX):
        given = given[len(DOMAIN_PREFIX):]
    url = _as_url(given)
    host = urllib.parse.urlsplit(url).hostname or ""
    # A bare host ("example.com") means the whole site: its domain property, if any.
    if "/" not in given and DOMAIN_PREFIX + host in site_urls:
        return DOMAIN_PREFIX + host
    candidates = [url]
    if "://" not in given:
        candidates.append("http" + url[len("https"):])

    prefixes = [s for s in site_urls if not s.startswith(DOMAIN_PREFIX)
                and any(c.startswith(s.lower()) for c in candidates)]
    if prefixes:
        return max(prefixes, key=len)
    domains = [s for s in site_urls if s.startswith(DOMAIN_PREFIX)
               and _in_domain(host, s[len(DOMAIN_PREFIX):].lower())]
    if domains:
        return max(domains, key=len)
    raise ToolError(f"'{given}' is not one of your Search Console properties: "
                    + ", ".join(site_urls))


def _date(value: str | None, name: str, default: dt.date) -> dt.date:
    if value is None:
        return default
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ToolError(f"{name} must be a date as YYYY-MM-DD, not '{value}'")
    return dt.date.fromisoformat(value)


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def serialize_inspection(result: dict) -> dict[str, Any]:
    index = result.get("indexStatusResult", {})
    data = {
        "verdict": index.get("verdict"),
        "coverage": index.get("coverageState"),
        "indexing": index.get("indexingState"),
        "robots_txt": index.get("robotsTxtState"),
        "page_fetch": index.get("pageFetchState"),
        "last_crawl": index.get("lastCrawlTime"),
        "crawled_as": index.get("crawledAs"),
        "google_canonical": index.get("googleCanonical"),
        "user_canonical": index.get("userCanonical"),
        "sitemaps": index.get("sitemap", []),
        "referring_urls": index.get("referringUrls", []),
        "link": result.get("inspectionResultLink"),
    }
    if "mobileUsabilityResult" in result:
        data["mobile_usability"] = result["mobileUsabilityResult"].get("verdict")
    if "richResultsResult" in result:
        rich = result["richResultsResult"]
        data["rich_results"] = {
            "verdict": rich.get("verdict"),
            "types": [d.get("richResultType") for d in rich.get("detectedItems", [])],
        }
    return {k: v for k, v in data.items() if v not in (None, [])}


def serialize_sitemap(entry: dict) -> dict[str, Any]:
    return {
        "path": entry.get("path"),
        "last_submitted": entry.get("lastSubmitted"),
        "last_downloaded": entry.get("lastDownloaded"),
        "pending": bool(entry.get("isPending")),
        "index": bool(entry.get("isSitemapsIndex")),
        "warnings": _int(entry.get("warnings")),
        "errors": _int(entry.get("errors")),
        "contents": [{"type": c.get("type"), "submitted": _int(c.get("submitted"))}
                     for c in entry.get("contents", [])],
    }


def register_search_console(mcp: FastMCP, client: SearchConsoleClient) -> None:
    """Register the Search Console tools on the given FastMCP server."""

    async def run(fn):
        return await anyio.to_thread.run_sync(fn)

    @mcp.tool
    async def list_sites() -> list[dict[str, Any]]:
        """List the user's Search Console properties and their permission level.
        Domain properties look like 'sc-domain:example.com'; URL-prefix properties
        like 'https://example.com/'."""

        def fn():
            return [{"site_url": s.get("siteUrl"), "permission": s.get("permissionLevel")}
                    for s in client.sites()]

        return await run(fn)

    @mcp.tool
    async def search_analytics(
        site: str,
        start_date: str | None = None,
        end_date: str | None = None,
        dimensions: list[str] | None = None,
        search_type: str = "web",
        query_contains: str | None = None,
        page_contains: str | None = None,
        country: str | None = None,
        device: str | None = None,
        row_limit: int = 25,
        start_row: int = 0,
    ) -> dict[str, Any]:
        """Google Search performance of a property: clicks, impressions, CTR and
        average position, grouped by dimensions.

        site: a property, a bare host ('example.com') or any URL inside one.
        Dates are YYYY-MM-DD; by default the last 28 days up to today. The most
        recent 2-3 days are still incomplete.
        dimensions: any of query, page, country, device, date, searchAppearance
        (default ['query']; [] gives the totals). Rows come sorted by clicks.
        search_type: web, image, video, news, discover or googleNews.
        Filters: query_contains and page_contains match substrings; country is an
        ISO 3166-1 alpha-3 code such as 'esp'; device is desktop, mobile or tablet.
        row_limit is at most 25000; use start_row to page."""
        dims = ["query"] if dimensions is None else list(dimensions)
        unknown = [d for d in dims if d not in DIMENSIONS]
        if unknown:
            raise ToolError(f"Unknown dimension {unknown}: use {', '.join(DIMENSIONS)}")
        if search_type not in SEARCH_TYPES:
            raise ToolError(f"search_type must be one of {', '.join(SEARCH_TYPES)}")
        if device is not None and device.upper() not in DEVICES:
            raise ToolError("device must be desktop, mobile or tablet")
        end = _date(end_date, "end_date", dt.date.today())
        start = _date(start_date, "start_date", end - dt.timedelta(days=27))
        if start > end:
            raise ToolError("start_date is after end_date")

        body: dict[str, Any] = {
            "startDate": start.isoformat(),
            "endDate": end.isoformat(),
            "type": search_type,
            "rowLimit": max(1, min(row_limit, MAX_ROWS)),
            "startRow": max(0, start_row),
            "dataState": "all",
        }
        if dims:
            body["dimensions"] = dims
        filters = []
        if query_contains:
            filters.append({"dimension": "query", "operator": "contains", "expression": query_contains})
        if page_contains:
            filters.append({"dimension": "page", "operator": "contains", "expression": page_contains})
        if country:
            filters.append({"dimension": "country", "operator": "equals", "expression": country.lower()})
        if device:
            filters.append({"dimension": "device", "operator": "equals", "expression": device.upper()})
        if filters:
            body["dimensionFilterGroups"] = [{"filters": filters}]

        def fn():
            site_url = client.resolve(site)
            res = client.request(
                "POST", f"/webmasters/v3/sites/{_quote(site_url)}/searchAnalytics/query", body=body)
            rows = []
            for r in res.get("rows", []):
                row = dict(zip(dims, r.get("keys", [])))
                row.update({
                    "clicks": r.get("clicks", 0),
                    "impressions": r.get("impressions", 0),
                    "ctr": round(r.get("ctr", 0), 4),
                    "position": round(r.get("position", 0), 2),
                })
                rows.append(row)
            return {"site_url": site_url, "start_date": body["startDate"],
                    "end_date": body["endDate"], "search_type": search_type, "rows": rows}

        return await run(fn)

    @mcp.tool
    async def inspect_url(url: str, site: str | None = None) -> dict[str, Any]:
        """Check how Google sees one URL: whether it is indexed, why not, the last
        crawl, robots.txt, and the canonical Google chose. The property is found
        from the URL unless `site` is given. Counts against a daily quota of 2000
        inspections per property."""

        def fn():
            site_url = client.resolve(site or url)
            res = client.request("POST", "/v1/urlInspection/index:inspect",
                                 body={"inspectionUrl": url, "siteUrl": site_url})
            data = serialize_inspection(res.get("inspectionResult", {}))
            data["site_url"] = site_url
            return data

        return await run(fn)

    @mcp.tool
    async def list_sitemaps(site: str) -> list[dict[str, Any]]:
        """List the sitemaps submitted for a property, with their last download,
        errors, warnings and number of URLs submitted."""

        def fn():
            site_url = client.resolve(site)
            res = client.request("GET", f"/webmasters/v3/sites/{_quote(site_url)}/sitemaps")
            return [serialize_sitemap(e) for e in res.get("sitemap", [])]

        return await run(fn)

    @mcp.tool
    async def submit_sitemap(site: str, sitemap_url: str) -> dict[str, Any]:
        """Submit (or resubmit) a sitemap URL to a property, so that Google reads
        it again. The sitemap must be inside the property."""

        def fn():
            site_url = client.resolve(site)
            if site_url.startswith(DOMAIN_PREFIX):
                host = urllib.parse.urlsplit(_as_url(sitemap_url)).hostname or ""
                inside = _in_domain(host, site_url[len(DOMAIN_PREFIX):].lower())
            else:
                inside = _as_url(sitemap_url).startswith(site_url.lower())
            if not inside:
                raise ToolError(f"{sitemap_url} is not inside the property {site_url}")
            client.request(
                "PUT", f"/webmasters/v3/sites/{_quote(site_url)}/sitemaps/{_quote(sitemap_url)}")
            return {"submitted": sitemap_url, "site_url": site_url}

        return await run(fn)


INSTRUCTIONS = (
    "Also access to the user's Google Search Console: list properties, search "
    "performance (clicks, impressions, CTR, position), URL inspection, and sitemaps."
)


def setup(mcp: FastMCP) -> str | None:
    """Module entry point: add the Search Console tools if they are configured."""
    refresh = env("GOOGLE_SEARCH_CONSOLE_REFRESH_TOKEN").strip()
    client_id = env("GOOGLE_OAUTH_CLIENT_ID").strip()
    client_secret = env("GOOGLE_OAUTH_CLIENT_SECRET").strip()
    if not (refresh and client_id and client_secret):
        log.info("Search Console not configured: search console tools disabled")
        return None
    register_search_console(mcp, SearchConsoleClient(client_id, client_secret, refresh))
    return INSTRUCTIONS
