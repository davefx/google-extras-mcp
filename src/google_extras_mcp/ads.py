# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Marín Carreño

"""Helpers shared by the AdSense and AdMob modules: report dates in the account's
time zone, the previous period of a range, and relative changes."""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastmcp.exceptions import ToolError

DAYS_AGO_RE = re.compile(r"(\d+)daysAgo")
DATE_HELP = "YYYY-MM-DD, 'today', 'yesterday' or 'NdaysAgo'"
LAG_NOTE = ("The last day with {service} figures is {last}; {missing}: none. Either they are "
            "not processed yet (they usually arrive about a day late) or there was no ad "
            "traffic. Those days are not counted as a measured zero.")
NO_DATA_NOTE = ("No data for this period: {service} has no figures for it. Either they are "
                "not processed yet (they usually arrive about a day late) or there was no ad "
                "traffic. Do not read this as a measured zero.")


def today_in(time_zone: str | None) -> dt.date:
    """Today's date in the account's reporting time zone (UTC if unknown)."""
    try:
        tz = ZoneInfo(time_zone) if time_zone else dt.timezone.utc
    except (ZoneInfoNotFoundError, ValueError):
        tz = dt.timezone.utc
    return dt.datetime.now(tz).date()


def resolve_date(value: str, today: dt.date, name: str) -> dt.date:
    value = (value or "").strip()
    if value == "today":
        return today
    if value == "yesterday":
        return today - dt.timedelta(days=1)
    m = DAYS_AGO_RE.fullmatch(value)
    if m:
        return today - dt.timedelta(days=int(m.group(1)))
    try:
        return dt.date.fromisoformat(value) if len(value) == 10 else _bad(value, name)
    except ValueError:
        return _bad(value, name)


def _bad(value: str, name: str):
    raise ToolError(f"{name} must be {DATE_HELP}, not '{value}'")


def date_range(start: str, end: str, today: dt.date) -> tuple[dt.date, dt.date]:
    s, e = resolve_date(start, today, "start_date"), resolve_date(end, today, "end_date")
    if s > e:
        raise ToolError(f"start_date ({s}) is after end_date ({e})")
    return s, e


def previous_period(start: dt.date, end: dt.date) -> tuple[dt.date, dt.date]:
    """The period of the same length that ends the day before `start`."""
    length = end - start
    prev_end = start - dt.timedelta(days=1)
    return prev_end - length, prev_end


def changes(current: dict, previous: dict) -> dict[str, float | None]:
    """Relative change in percent of each metric found in both (None if the
    previous value is 0)."""
    out: dict[str, float | None] = {}
    for key, cur in current.items():
        if key not in previous or not isinstance(cur, (int, float)):
            continue
        prev = previous[key]
        out[key] = round((cur - prev) / prev * 100, 1) if prev else None
    return out


def fold(text: str | None) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", (text or "").lower())
                   if not unicodedata.combining(c))


def last_date(daily_rows: list[dict], date_key: str, counts: tuple[str, ...]) -> str | None:
    """The last date whose row has any non-zero count (requests, views, impressions...)."""
    dates = [r[date_key] for r in daily_rows if any(r.get(c) for c in counts)]
    return max(dates) if dates else None


def describe(result: dict, service: str) -> None:
    """Add has_data (some day of the range has figures), and a note when there is no
    data, or none at the end of the range. Without data, rows and totals are
    cleared: an API that answers zeros for days it has not processed must not
    look like a measured zero."""
    last = result.get("last_date_with_data")
    result["has_data"] = last is not None
    if not result["has_data"]:
        result["rows"] = []
        result["totals"] = None
        result["note"] = NO_DATA_NOTE.format(service=service)
    elif last and last < result["end_date"]:
        first_missing = (dt.date.fromisoformat(last) + dt.timedelta(days=1)).isoformat()
        missing = first_missing if first_missing == result["end_date"] \
            else f"{first_missing} to {result['end_date']}"
        result["note"] = LAG_NOTE.format(last=last, missing=missing, service=service)
