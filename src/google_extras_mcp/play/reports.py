# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Marín Carreño

"""Google Play's exported monthly reports, read from the developer account's Cloud
Storage bucket (Play Console → Download reports → Copy Cloud Storage URI).

They carry what the Play APIs don't: installs, ratings and the full review
history. Google updates them daily, with a 1-2 day lag. Columns are taken from
each CSV's header, so new or renamed columns come through as they are.

Needs GOOGLE_PLAY_REPORTS_BUCKET and the devstorage.read_only scope in the Play
refresh token.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import re
import urllib.parse
from typing import Any

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

STORAGE_BASE = "https://storage.googleapis.com/storage/v1"

DIMENSIONS = ("overview", "country", "app_version", "os_version", "device", "language", "carrier")
DEFAULT_DAYS = 30
# Columns that stay text even when they look like numbers (version names, codes...).
TEXT_COLUMN = re.compile(
    r"(^|_)(name|code|text|title|link|language|device|country|carrier|version|date|time)$")


def _snake(header: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", header.strip().lower()).strip("_")


def _value(key: str, raw: str) -> Any:
    raw = raw.strip()
    if raw in ("", "NA", "N/A", "-"):
        return None
    if TEXT_COLUMN.search(key):
        return raw
    try:
        number = float(raw.replace(",", "")) if re.fullmatch(r"-?[\d,]*\.?\d+", raw) else None
    except ValueError:
        number = None
    if number is None:
        return raw
    return int(number) if number.is_integer() and "." not in raw else number


def parse_csv(data: bytes) -> list[dict[str, Any]]:
    """Parse a Play report: UTF-16 with a BOM (most reports) or UTF-8."""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = data.decode("utf-16")
    else:
        text = data.decode("utf-8-sig")
    reader = csv.reader(io.StringIO(text))
    try:
        header = [_snake(h) for h in next(reader)]
    except StopIteration:
        return []
    return [{k: _value(k, v) for k, v in zip(header, row)} for row in reader if any(row)]


def months_between(start: dt.date, end: dt.date) -> list[str]:
    months, year, month = [], start.year, start.month
    while (year, month) <= (end.year, end.month):
        months.append(f"{year:04d}{month:02d}")
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return months


def _date(value: str | None, name: str, default: dt.date) -> dt.date:
    if value is None:
        return default
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        raise ToolError(f"{name} must be a date as YYYY-MM-DD, not '{value}'") from None


def _range(start_date: str | None, end_date: str | None) -> tuple[dt.date, dt.date]:
    end = _date(end_date, "end_date", dt.date.today())
    start = _date(start_date, "start_date", end - dt.timedelta(days=DEFAULT_DAYS - 1))
    if start > end:
        raise ToolError("start_date is after end_date")
    return start, end


def _summable(key: str) -> bool:
    return key.startswith("daily_") and "average" not in key or key.endswith("_events")


def _latest_kept(key: str) -> bool:
    return not _summable(key) and ("average" not in key or key.startswith("total_"))


def summarise(rows: list[dict[str, Any]], skip: tuple[str, ...] = ()) -> dict[str, Any]:
    """Add up daily figures and events; keep the latest value of totals, actives and
    total averages. Rows must be sorted by date."""
    out: dict[str, Any] = {}
    for row in rows:
        for key, value in row.items():
            if key in skip or key == "date" or key == "package_name" or not isinstance(value, (int, float)):
                continue
            if _summable(key):
                out[key] = out.get(key, 0) + value
            elif _latest_kept(key):
                out[key] = value
    return out


def register_reports(mcp: FastMCP, client, bucket: str, run) -> None:
    """Register the report tools; `client` is the module's PlayClient."""

    def fetch(package: str, kind: str, start: dt.date, end: dt.date, dimension: str | None) -> list[dict]:
        rows: list[dict] = []
        found = False
        for month in months_between(start, end):
            if kind == "reviews":
                name = f"reviews/reviews_{package}_{month}.csv"
            else:
                name = f"stats/{kind}/{kind}_{package}_{month}_{dimension}.csv"
            data = client.download(f"{STORAGE_BASE}/b/{bucket}/o/{urllib.parse.quote(name, safe='')}?alt=media")
            if data is None:
                continue
            found = True
            rows += parse_csv(data)
        if not found:
            raise ToolError(f"No {kind} report for {package} between {start} and {end} in the Play "
                            f"reports bucket: Google only writes one for a month with {kind} data, "
                            "and new apps get them a few days after publishing.")
        return rows

    def in_range(rows, key, start, end):
        lo, hi = start.isoformat(), (end + dt.timedelta(days=1)).isoformat()
        return [r for r in rows if r.get(key) and lo <= str(r[key]) < hi]

    def stats(app, kind, start_date, end_date, dimension):
        if dimension not in DIMENSIONS:
            raise ToolError(f"Unknown dimension '{dimension}': use {', '.join(DIMENSIONS)}")
        start, end = _range(start_date, end_date)
        package = client.resolve(app)
        rows = sorted(in_range(fetch(package, kind, start, end, dimension), "date", start, end),
                      key=lambda r: r["date"])
        data: dict[str, Any] = {"app": package, "start": start.isoformat(), "end": end.isoformat(),
                                "last_date": rows[-1]["date"] if rows else None}
        if dimension == "overview":
            data["summary"] = summarise(rows)
            data["rows"] = [{k: v for k, v in r.items() if k != "package_name"} for r in rows]
            return data
        # The dimension's column is the one text column besides date and package.
        dim_key = next((k for k in (rows[0] if rows else {})
                        if k not in ("date", "package_name") and isinstance(rows[0][k], str)), dimension)
        groups: dict[Any, list[dict]] = {}
        for r in rows:
            groups.setdefault(r.get(dim_key), []).append(r)
        breakdown = [{dim_key: value, **summarise(g, skip=(dim_key,))} for value, g in groups.items()]
        first_sum = next((k for b in breakdown for k in b if _summable(k)), None)
        if first_sum:
            breakdown.sort(key=lambda b: -(b.get(first_sum) or 0))
        data[f"by_{dimension}"] = breakdown
        return data

    @mcp.tool
    async def get_installs(app: str, start_date: str | None = None, end_date: str | None = None,
                           dimension: str = "overview") -> dict[str, Any]:
        """Installs of a Google Play app, from Play's exported reports (1-2 days of
        lag): daily device and user installs, uninstalls, upgrades, active devices
        and install events, as the report's columns name them.

        Dates are YYYY-MM-DD; by default the last 30 days. The summary adds up the
        daily figures and keeps the latest value of the others: active_device_installs
        is the current install base (Google no longer fills total_user_installs, so it
        reads 0).
        dimension: overview (daily rows) or country, app_version, os_version, device,
        language or carrier (one line per value over the period)."""
        return await run(lambda: stats(app, "installs", start_date, end_date, dimension))

    @mcp.tool
    async def get_ratings(app: str, start_date: str | None = None, end_date: str | None = None,
                          dimension: str = "overview") -> dict[str, Any]:
        """Star ratings of a Google Play app, from Play's exported reports: each day's
        average of new ratings and the running total average (what the store shows).
        Same dates and dimensions as get_installs."""
        return await run(lambda: stats(app, "ratings", start_date, end_date, dimension))

    @mcp.tool
    async def get_review_history(
        app: str,
        start_date: str | None = None,
        end_date: str | None = None,
        stars: list[int] | None = None,
        unanswered_only: bool = False,
        with_text_only: bool = True,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Every review of a Google Play app in a date range (by last update), from
        Play's exported reports, newest first: unlike list_reviews it is not limited
        to the last 7 days. stars filters by rating (e.g. [1, 2]); with_text_only
        leaves out star-only ratings. To answer one, use reply_to_review with a
        review id from list_reviews (the reports don't carry review ids)."""
        start, end = _range(start_date, end_date)

        def fn():
            package = client.resolve(app)
            rows = fetch(package, "reviews", start, end, None)
            rows = in_range(rows, "review_last_update_date_and_time", start, end)
            out = []
            for r in rows:
                if stars and r.get("star_rating") not in stars:
                    continue
                if with_text_only and not (r.get("review_text") or r.get("review_title")):
                    continue
                if unanswered_only and r.get("developer_reply_text"):
                    continue
                item = {
                    "date": r.get("review_last_update_date_and_time"),
                    "rating": r.get("star_rating"),
                    "title": r.get("review_title"),
                    "text": r.get("review_text"),
                    "language": r.get("reviewer_language"),
                    "device": r.get("device"),
                    "app_version": r.get("app_version_name") or r.get("app_version_code"),
                    "link": r.get("review_link"),
                }
                if r.get("developer_reply_text"):
                    item["reply"] = {"text": r["developer_reply_text"],
                                     "date": r.get("developer_reply_date_and_time")}
                out.append({k: v for k, v in item.items() if v is not None})
            out.sort(key=lambda i: i.get("date") or "", reverse=True)
            return out[:max(1, limit)]

        return await run(fn)
