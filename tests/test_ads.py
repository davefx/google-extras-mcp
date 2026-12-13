"""Helpers shared by the AdSense and AdMob modules: dates, previous period, changes."""

from __future__ import annotations

import datetime as dt

import pytest
from fastmcp.exceptions import ToolError

from google_extras_mcp import ads

TODAY = dt.date(2026, 12, 13)


@pytest.mark.parametrize("given, expected", [
    ("2026-11-30", dt.date(2026, 11, 30)),
    ("today", TODAY),
    ("yesterday", dt.date(2026, 12, 12)),
    ("7daysAgo", dt.date(2026, 12, 6)),
    ("0daysAgo", TODAY),
])
def test_resolve_date(given, expected):
    assert ads.resolve_date(given, TODAY, "start_date") == expected


@pytest.mark.parametrize("given", ["13/12/2026", "2026-13-01", "lastweek", ""])
def test_bad_dates_are_rejected_with_the_parameter_name(given):
    with pytest.raises(ToolError, match="start_date"):
        ads.resolve_date(given, TODAY, "start_date")


def test_date_range_must_be_in_order():
    with pytest.raises(ToolError, match="after"):
        ads.date_range("2026-12-10", "2026-12-01", TODAY)


def test_previous_period_has_the_same_length_and_ends_the_day_before():
    assert ads.previous_period(dt.date(2026, 12, 5), dt.date(2026, 12, 11)) == \
        (dt.date(2026, 11, 28), dt.date(2026, 12, 4))
    assert ads.previous_period(dt.date(2026, 12, 12), dt.date(2026, 12, 12)) == \
        (dt.date(2026, 12, 11), dt.date(2026, 12, 11))


def test_change_in_percent():
    assert ads.changes({"a": 15.0, "b": 10, "c": 5}, {"a": 10.0, "b": 0, "d": 1}) == \
        {"a": 50.0, "b": None}


def test_today_in_an_unknown_time_zone_falls_back_to_utc():
    assert ads.today_in("Not/AZone") == dt.datetime.now(dt.timezone.utc).date()


def test_today_in_a_time_zone():
    assert isinstance(ads.today_in("Europe/Madrid"), dt.date)


def test_note_for_days_without_figures_gives_both_possible_causes():
    result = {"end_date": "2026-12-12", "rows": [{"x": 1}], "totals": {"x": 1},
              "last_date_with_data": "2026-12-06"}
    ads.describe(result, "AdMob")
    assert result["has_data"] is True
    note = result["note"]
    assert "2026-12-06" in note and "2026-12-07 to 2026-12-12" in note
    assert "not processed yet" in note and "no ad traffic" in note


def test_note_without_any_figures():
    result = {"end_date": "2026-12-12", "rows": [], "totals": {"x": 0}, "last_date_with_data": None}
    ads.describe(result, "AdSense")
    assert result["has_data"] is False and result["totals"] is None
    assert result["note"].startswith("No data for this period")
    assert "not processed yet" in result["note"] and "no ad traffic" in result["note"]
    assert "zero" in result["note"]
