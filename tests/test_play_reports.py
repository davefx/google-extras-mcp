"""Google Play exported reports (Cloud Storage CSVs): installs, ratings, review history."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError

from google_extras_mcp import google_api, oauth_token
from google_extras_mcp.google_api import TOKEN_URL
from google_extras_mcp.play import PlayClient, register_play, setup
from google_extras_mcp.play.reports import STORAGE_BASE, months_between, parse_csv

BUCKET = "pubsite_prod_rev_123"
PKG = "app.example"


def utf16(text: str) -> bytes:
    return text.encode("utf-16")  # with BOM, as Google writes them


INSTALLS_NOV = (
    "Date,Package Name,Daily Device Installs,Daily Device Uninstalls,Total User Installs,Active Device Installs,Install events\n"
    "2026-11-29,app.example,3,1,100,80,4\n"
    "2026-11-30,app.example,2,0,102,81,2\n")
INSTALLS_DEC = (
    "Date,Package Name,Daily Device Installs,Daily Device Uninstalls,Total User Installs,Active Device Installs,Install events\n"
    "2026-12-01,app.example,5,2,107,84,6\n"
    "2026-12-02,app.example,1,1,108,84,1\n")
INSTALLS_COUNTRY_DEC = (
    "Date,Package Name,Country,Daily Device Installs,Total User Installs\n"
    "2026-12-01,app.example,ES,4,90\n"
    "2026-12-01,app.example,MX,1,17\n"
    "2026-12-02,app.example,ES,1,91\n")
RATINGS_DEC = (
    "Date,Package Name,Daily Average Rating,Total Average Rating\n"
    "2026-12-01,app.example,NA,4.5\n"
    "2026-12-02,app.example,5,4.52\n")
REVIEWS_DEC = (
    "Package Name,App Version Code,App Version Name,Reviewer Language,Device,Review Submit Date and Time,"
    "Review Submit Millis Since Epoch,Review Last Update Date and Time,Review Last Update Millis Since Epoch,"
    "Star Rating,Review Title,Review Text,Developer Reply Date and Time,Developer Reply Millis Since Epoch,"
    "Developer Reply Text,Review Link\n"
    "app.example,12,1.2,es,a52,2026-12-01T10:00:00Z,1,2026-12-01T10:00:00Z,1,2,,\"No va, \"\"nada\"\"\",,,,https://play.google.com/r1\n"
    "app.example,12,1.2,en,pixel,2026-12-02T10:00:00Z,1,2026-12-02T10:00:00Z,1,5,,Great,2026-12-03T10:00:00Z,1,Thanks!,https://play.google.com/r2\n"
    "app.example,12,1.2,en,pixel,2026-12-03T10:00:00Z,1,2026-12-03T10:00:00Z,1,4,,,,,,\n")

OBJECTS = {
    f"stats/installs/installs_{PKG}_202611_overview.csv": utf16(INSTALLS_NOV),
    f"stats/installs/installs_{PKG}_202612_overview.csv": utf16(INSTALLS_DEC),
    f"stats/installs/installs_{PKG}_202612_country.csv": utf16(INSTALLS_COUNTRY_DEC),
    f"stats/ratings/ratings_{PKG}_202612_overview.csv": utf16(RATINGS_DEC),
    f"reviews/reviews_{PKG}_202612.csv": utf16(REVIEWS_DEC),
}


class FakeStorage:
    def __init__(self):
        self.fetched: list[str] = []

    def __call__(self, req, data=None, timeout=None):
        if isinstance(req, str):
            assert req == TOKEN_URL
            return io.BytesIO(json.dumps({"access_token": "at", "expires_in": 3600}).encode())
        url = urllib.parse.urlparse(req.full_url)
        prefix = urllib.parse.urlparse(f"{STORAGE_BASE}/b/{BUCKET}/o/").path
        assert url.path.startswith(prefix), url.path
        assert urllib.parse.parse_qs(url.query) == {"alt": ["media"]}
        name = urllib.parse.unquote(url.path[len(prefix):])
        assert "/" not in url.path[len(prefix):], "object names must be fully encoded"
        self.fetched.append(name)
        if name in OBJECTS:
            return io.BytesIO(OBJECTS[name])
        raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, io.BytesIO(b"No such object"))


@pytest.fixture
def storage(monkeypatch):
    fake = FakeStorage()
    monkeypatch.setattr(google_api.urllib.request, "urlopen", fake)
    return fake


@pytest.fixture
def server(storage):
    mcp = FastMCP("test")
    register_play(mcp, PlayClient("cid", "secret", "refresh"), reports_bucket=BUCKET)
    return mcp


async def call(server, tool, **args):
    async with Client(server) as c:
        return (await c.call_tool(tool, args)).data


# ---- Helpers -----------------------------------------------------------------


def test_parse_csv_reads_utf16_and_utf8_with_generic_columns():
    rows = parse_csv(utf16("Date,Daily Device Installs,Notes\n2026-12-01,3,NA\n"))
    assert rows == [{"date": "2026-12-01", "daily_device_installs": 3, "notes": None}]
    assert parse_csv("﻿Date,Total Average Rating\n2026-12-01,4.25\n".encode("utf-8")) == [
        {"date": "2026-12-01", "total_average_rating": 4.25}]


def test_months_between():
    import datetime as dt
    assert months_between(dt.date(2026, 11, 20), dt.date(2027, 1, 3)) == ["202611", "202612", "202701"]


# ---- Installs ----------------------------------------------------------------


async def test_tools_only_with_a_bucket(storage):
    mcp = FastMCP("test")
    register_play(mcp, PlayClient("cid", "secret", "refresh"))
    async with Client(mcp) as c:
        names = {t.name for t in await c.list_tools()}
    assert "get_installs" not in names and "list_reviews" in names


async def test_installs_across_months(server, storage):
    data = await call(server, "get_installs", app=PKG, start_date="2026-11-30", end_date="2026-12-02")
    assert storage.fetched == [f"stats/installs/installs_{PKG}_202611_overview.csv",
                               f"stats/installs/installs_{PKG}_202612_overview.csv"]
    assert [r["date"] for r in data["rows"]] == ["2026-11-30", "2026-12-01", "2026-12-02"]
    s = data["summary"]
    # Daily columns and events are added up; totals and actives are the latest value.
    assert s["daily_device_installs"] == 8 and s["install_events"] == 9
    assert s["total_user_installs"] == 108 and s["active_device_installs"] == 84
    assert data["last_date"] == "2026-12-02"


async def test_installs_by_country(server, storage):
    data = await call(server, "get_installs", app=PKG, start_date="2026-12-01", end_date="2026-12-31",
                      dimension="country")
    assert storage.fetched[-1] == f"stats/installs/installs_{PKG}_202612_country.csv"
    assert data["by_country"] == [
        {"country": "ES", "daily_device_installs": 5, "total_user_installs": 91},
        {"country": "MX", "daily_device_installs": 1, "total_user_installs": 17},
    ]
    assert "rows" not in data


async def test_installs_missing_months_are_skipped(server):
    data = await call(server, "get_installs", app=PKG, start_date="2026-10-01", end_date="2026-11-30")
    assert len(data["rows"]) == 2


async def test_installs_without_any_report(server):
    async with Client(server) as c:
        with pytest.raises(ToolError, match="No installs report"):
            await c.call_tool("get_installs", {"app": "com.other", "start_date": "2026-12-01"})


async def test_installs_rejects_unknown_dimension(server):
    async with Client(server) as c:
        with pytest.raises(ToolError, match="dimension"):
            await c.call_tool("get_installs", {"app": PKG, "dimension": "planet"})


# ---- Ratings -----------------------------------------------------------------


async def test_ratings(server):
    data = await call(server, "get_ratings", app=PKG, start_date="2026-12-01", end_date="2026-12-31")
    assert data["summary"] == {"total_average_rating": 4.52}
    assert data["rows"][0] == {"date": "2026-12-01", "daily_average_rating": None, "total_average_rating": 4.5}


# ---- Review history ----------------------------------------------------------


async def test_review_history(server):
    reviews = await call(server, "get_review_history", app=PKG, start_date="2026-12-01", end_date="2026-12-31")
    # Newest first; reviews without text are star-only ratings and are left out by default.
    assert [r["rating"] for r in reviews] == [5, 2]
    assert reviews[1]["text"] == 'No va, "nada"'
    assert reviews[1]["language"] == "es" and reviews[1]["app_version"] == "1.2"
    assert reviews[0]["reply"] == {"text": "Thanks!", "date": "2026-12-03T10:00:00Z"}
    assert reviews[0]["link"] == "https://play.google.com/r2"


async def test_review_history_filters(server):
    low = await call(server, "get_review_history", app=PKG, start_date="2026-12-01", stars=[1, 2])
    assert [r["rating"] for r in low] == [2]
    unanswered = await call(server, "get_review_history", app=PKG, start_date="2026-12-01",
                            unanswered_only=True, with_text_only=False)
    assert [r["rating"] for r in unanswered] == [4, 2]


# ---- Setup -------------------------------------------------------------------


async def test_setup_reads_the_bucket(monkeypatch, storage):
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "cid")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "secret")
    monkeypatch.setenv("GOOGLE_PLAY_REFRESH_TOKEN", "refresh")
    monkeypatch.setenv("GOOGLE_PLAY_REPORTS_BUCKET", "gs://" + BUCKET + "/stats/installs/")
    mcp = FastMCP("test")
    setup(mcp)
    async with Client(mcp) as c:
        assert "get_installs" in {t.name for t in await c.list_tools()}
        await c.call_tool("get_ratings", {"app": PKG, "start_date": "2026-12-01"})


def test_token_helper_asks_for_storage_read_only():
    scope, _ = oauth_token.MODULES["play"]
    assert "https://www.googleapis.com/auth/devstorage.read_only" in scope.split()
