# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Marín Carreño

"""Google Play module, through the Google Play Android Developer API (reviews,
releases) and the Play Developer Reporting API (apps, vitals, error issues).

Turned on by GOOGLE_PLAY_REFRESH_TOKEN (obtained once with
`google-extras-oauth-token ... play`), with the same OAuth client the server uses
for logging in. The account must have access to the apps in the Play Console.

Tools: list_play_apps, list_reviews, reply_to_review, get_vitals,
list_error_issues, list_releases. The only change it can make is replying to a
review; releases are read through an edit that is always discarded.
"""

from __future__ import annotations

import datetime as dt
import logging
import time
import unicodedata
import urllib.parse
from typing import Any

import anyio
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from ..config import caller, env
from ..google_api import GoogleApiClient
from .reports import register_reports

log = logging.getLogger("google_extras_mcp.play")

PUBLISHER_BASE = "https://androidpublisher.googleapis.com/androidpublisher/v3"
REPORTING_BASE = "https://playdeveloperreporting.googleapis.com/v1beta1"

MAX_REPLY = 350  # Google Play's limit for a developer reply
VITALS = {
    "crash": ("crashRateMetricSet", ["crashRate", "userPerceivedCrashRate", "distinctUsers"]),
    "anr": ("anrRateMetricSet", ["anrRate", "userPerceivedAnrRate", "distinctUsers"]),
}
VITALS_DIMENSIONS = ("versionCode", "apiLevel", "deviceModel", "deviceBrand", "deviceType",
                     "countryCode", "deviceRamBucket", "deviceSocMake", "deviceSocModel")
ERROR_TYPES = ("CRASH", "ANR", "NON_FATAL")


class PlayClient(GoogleApiClient):
    base_url = PUBLISHER_BASE
    service = "Google Play"
    APPS_TTL = 300

    def __init__(self, client_id: str, client_secret: str, refresh_token: str):
        super().__init__(client_id, client_secret, refresh_token)
        self._apps: list[dict[str, str]] | None = None
        self._apps_at = 0.0

    def apps(self) -> list[dict[str, str]]:
        now = time.monotonic()
        if self._apps is None or now - self._apps_at > self.APPS_TTL:
            apps, token = [], None
            while True:
                params = {"pageSize": 1000}
                if token:
                    params["pageToken"] = token
                res = self.request("GET", REPORTING_BASE + "/apps:search", params=params)
                apps += [{"package_name": a.get("packageName"), "name": a.get("displayName")}
                         for a in res.get("apps", [])]
                token = res.get("nextPageToken")
                if not token:
                    break
            self._apps, self._apps_at = apps, now
        return self._apps

    def resolve(self, given: str) -> str:
        given = given.strip()
        if _looks_like_package(given):
            return given
        return resolve_app(self.apps(), given)


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


def _looks_like_package(value: str) -> bool:
    return "." in value and " " not in value and all(
        part and part[0].isalpha() for part in value.split("."))


def _fold(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", (text or "").lower())
                   if not unicodedata.combining(c))


def resolve_app(apps: list[dict[str, str]], given: str) -> str:
    """Find the app meant by `given`: a package name (used as is), or (part of) its
    name in the Play Console, ignoring case and accents."""
    given = given.strip()
    if _looks_like_package(given):
        return given
    q = _fold(given)
    exact = [a for a in apps if _fold(a["name"]) == q]
    if len(exact) == 1:
        return exact[0]["package_name"]
    hits = [a for a in apps if q in _fold(a["name"]) or q in a["package_name"].lower()]
    if len(hits) == 1:
        return hits[0]["package_name"]
    listing = ", ".join(f"{a['name']} ({a['package_name']})" for a in (hits or apps))
    if hits:
        raise ToolError(f"'{given}' matches several apps: {listing}")
    raise ToolError(f"No Google Play app matches '{given}'. Apps: {listing}")


def _quote(value: str) -> str:
    return urllib.parse.quote(value, safe="")


def _timestamp(value: dict | None) -> str | None:
    if not value or "seconds" not in value:
        return None
    moment = dt.datetime.fromtimestamp(int(value["seconds"]), dt.UTC)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _snake(name: str) -> str:
    return "".join("_" + c.lower() if c.isupper() else c for c in name)


def _num(value: Any) -> float | int:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return 0
    return int(f) if f.is_integer() and abs(f) >= 1 else f


def serialize_review(review: dict) -> dict[str, Any]:
    data: dict[str, Any] = {"review_id": review.get("reviewId"), "author": review.get("authorName")}
    for comment in review.get("comments", []):
        if "userComment" in comment:
            u = comment["userComment"]
            data.update({
                "rating": u.get("starRating"),
                "text": (u.get("text") or "").strip(),
                "date": _timestamp(u.get("lastModified")),
                "language": u.get("reviewerLanguage"),
                "device": u.get("device"),
                "android": u.get("androidOsVersion"),
                "app_version": u.get("appVersionName") or u.get("appVersionCode"),
                "thumbs_up": u.get("thumbsUpCount"),
            })
            if u.get("originalText"):
                data["original_text"] = u["originalText"].strip()
        elif "developerComment" in comment:
            d = comment["developerComment"]
            data["reply"] = {"text": d.get("text"), "date": _timestamp(d.get("lastModified"))}
    return {k: v for k, v in data.items() if v not in (None, "")}


def _date_dict(d: dict) -> dt.date:
    return dt.date(d["year"], d["month"], d["day"])


def _with_date(base: dict, date: dt.date) -> dict:
    out = {k: v for k, v in base.items() if k not in ("hours", "minutes", "seconds", "nanos")}
    out.update({"year": date.year, "month": date.month, "day": date.day})
    return out


# --------------------------------------------------------------------------
# Tools
# --------------------------------------------------------------------------


def register_play(mcp: FastMCP, client: PlayClient, reports_bucket: str | None = None) -> None:
    """Register the Google Play tools on the given FastMCP server; with the Cloud
    Storage bucket of Play's exported reports, also installs, ratings and the full
    review history."""

    async def run(fn):
        return await anyio.to_thread.run_sync(fn)

    if reports_bucket:
        register_reports(mcp, client, reports_bucket, run)

    @mcp.tool
    async def list_play_apps() -> list[dict[str, str]]:
        """List the Google Play apps the account can see in the Play Console
        (those the Play Developer Reporting API knows about), with their package names."""
        return await run(client.apps)

    @mcp.tool
    async def list_reviews(
        app: str,
        unanswered_only: bool = False,
        translation_language: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """List an app's Google Play reviews that have text, newest first, with the
        developer's reply if there is one. Google only gives reviews created or
        changed in the last 7 days through the API; older ones are in the Play Console.

        app: package name or (part of) the app's name.
        translation_language: e.g. 'es' to get every review translated (the
        original then comes in original_text)."""

        def fn():
            package = client.resolve(app)
            reviews, token = [], None
            while len(reviews) < limit:
                params: dict[str, Any] = {"maxResults": 100}
                if translation_language:
                    params["translationLanguage"] = translation_language
                if token:
                    params["token"] = token
                res = client.request("GET", f"/applications/{_quote(package)}/reviews", params=params)
                for r in res.get("reviews", []):
                    item = serialize_review(r)
                    if unanswered_only and "reply" in item:
                        continue
                    reviews.append(item)
                token = (res.get("tokenPagination") or {}).get("nextPageToken")
                if not token:
                    break
            return reviews[:max(1, limit)]

        return await run(fn)

    @mcp.tool
    async def reply_to_review(app: str, review_id: str, text: str) -> dict[str, Any]:
        """Publish the developer's public reply to a Google Play review (at most 350
        characters). It replaces any earlier reply to that review, and the reviewer
        is notified. Show the user the exact text and get their approval first."""
        text = text.strip()
        if not text:
            raise ToolError("The reply is empty")
        if len(text) > MAX_REPLY:
            raise ToolError(f"The reply has {len(text)} characters; Google Play allows {MAX_REPLY}")

        def fn():
            package = client.resolve(app)
            res = client.request("POST", f"/applications/{_quote(package)}/reviews/{_quote(review_id)}:reply",
                                 body={"replyText": text})
            result = res.get("result", {})
            log.info("%s replied to review %s of %s", caller(), review_id, package)
            return {"replied": review_id, "app": package, "text": result.get("replyText", text),
                    "date": _timestamp(result.get("lastEdited"))}

        return await run(fn)

    @mcp.tool
    async def get_vitals(
        app: str,
        kind: str = "crash",
        days: int = 28,
        dimension: str | None = None,
    ) -> dict[str, Any]:
        """Stability of an app from Android vitals: daily crash or ANR rate (share of
        daily users affected), the user-perceived rate (what Play uses for its bad
        behaviour thresholds: 1.09% crashes, 0.47% ANRs) and daily users.

        kind: crash or anr. days: how many days back from the latest complete day
        (data lags 1-2 days).
        dimension: break the period down by versionCode, apiLevel, deviceModel,
        deviceBrand, deviceType, countryCode, deviceRamBucket, deviceSocMake or
        deviceSocModel; each value then gets its user-weighted rates over the period."""
        kind = kind.strip().lower()
        if kind not in VITALS:
            raise ToolError("kind must be crash or anr")
        if dimension is not None and dimension not in VITALS_DIMENSIONS:
            raise ToolError(f"Unknown dimension '{dimension}': use {', '.join(VITALS_DIMENSIONS)}")
        metric_set, metrics = VITALS[kind]
        days = max(1, min(days, 365))

        def fn():
            package = client.resolve(app)
            base = f"{REPORTING_BASE}/apps/{_quote(package)}/{metric_set}"
            fresh = client.request("GET", base).get("freshnessInfo", {}).get("freshnesses", [])
            latest = next((f["latestEndTime"] for f in fresh if f.get("aggregationPeriod") == "DAILY"), None)
            if not latest:
                raise ToolError(f"Google Play has no daily {kind} data for {package} yet")
            end = _date_dict(latest)
            start = end - dt.timedelta(days=days)
            body: dict[str, Any] = {
                "timelineSpec": {"aggregationPeriod": "DAILY",
                                 "startTime": _with_date(latest, start),
                                 "endTime": _with_date(latest, end)},
                "metrics": metrics,
                "pageSize": 10000,
            }
            if dimension:
                body["dimensions"] = [dimension]
            rows = []
            for r in client.request("POST", base + ":query", body=body).get("rows", []):
                row: dict[str, Any] = {"date": _date_dict(r["startTime"]).isoformat()}
                for d in r.get("dimensions", []):
                    row[d.get("dimension")] = d.get("stringValue", d.get("int64Value"))
                for m in r.get("metrics", []):
                    row[_snake(m["metric"])] = _num((m.get("decimalValue") or {}).get("value"))
                rows.append(row)

            rate_keys = [_snake(m) for m in metrics if m != "distinctUsers"]

            def summarise(group: list[dict]) -> dict[str, Any]:
                users = sum(r.get("distinct_users", 0) for r in group)
                out: dict[str, Any] = {"user_days": users}
                for k in rate_keys:
                    out[k] = (sum(r.get(k, 0) * r.get("distinct_users", 0) for r in group) / users
                              if users else 0)
                return out

            data: dict[str, Any] = {"app": package, "kind": kind, "start": start.isoformat(),
                                    "end": end.isoformat(), "summary": summarise(rows) if rows else None}
            if not rows:
                data["note"] = ("Google Play shows no vitals for this period: the app has too few "
                                "users (or none) for Android vitals to report them. This is not a 0% rate.")
                return data
            if dimension:
                groups: dict[str, list[dict]] = {}
                for r in rows:
                    groups.setdefault(r.get(dimension), []).append(r)
                breakdown = [{dimension: value, **summarise(g)} for value, g in groups.items()]
                breakdown.sort(key=lambda b: -b["user_days"])
                data[f"by_{dimension}"] = breakdown
            else:
                data["rows"] = sorted(rows, key=lambda r: r["date"])
            return data

        return await run(fn)

    @mcp.tool
    async def list_error_issues(app: str, type: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        """List an app's crash, ANR and non-fatal error clusters from Android vitals,
        most reported first: cause, where it happens, reports, affected users, last
        report and app versions. type: crash, anr or non_fatal (default all)."""
        error_type = type.strip().upper() if type else None
        if error_type and error_type not in ERROR_TYPES:
            raise ToolError("type must be crash, anr or non_fatal")

        def fn():
            package = client.resolve(app)
            params: dict[str, Any] = {"pageSize": 100}
            if error_type:
                params["filter"] = f"errorIssueType = {error_type}"
            res = client.request("GET", f"{REPORTING_BASE}/apps/{_quote(package)}/errorIssues:search",
                                 params=params)
            issues = []
            for i in res.get("errorIssues", []):
                first = (i.get("firstAppVersion") or {}).get("versionCode")
                last = (i.get("lastAppVersion") or {}).get("versionCode")
                item = {
                    "type": i.get("type"),
                    "cause": i.get("cause"),
                    "location": i.get("location"),
                    "reports": _num(i.get("errorReportCount")),
                    "users": _num(i.get("distinctUsers")),
                    "last_report": i.get("lastErrorReportTime"),
                    "versions": (f"{first}-{last}" if first and last and first != last
                                 else first or last),
                    "link": i.get("issueUri"),
                }
                issues.append({k: v for k, v in item.items() if v is not None})
            issues.sort(key=lambda i: -i.get("reports", 0))
            return issues[:max(1, limit)]

        return await run(fn)

    @mcp.tool
    async def list_releases(app: str) -> list[dict[str, Any]]:
        """List an app's release tracks (production, beta, alpha, internal...) and
        their releases: version name and codes, status, rollout fraction and release
        notes. Read through a temporary edit that is discarded: nothing is changed."""

        def fn():
            package = client.resolve(app)
            path = f"/applications/{_quote(package)}/edits"
            edit = client.request("POST", path, body={})["id"]
            try:
                res = client.request("GET", f"{path}/{_quote(edit)}/tracks")
            finally:
                try:
                    client.request("DELETE", f"{path}/{_quote(edit)}")
                except ToolError:
                    log.warning("Could not discard Play edit %s of %s", edit, package)
            tracks = []
            for t in res.get("tracks", []):
                releases = []
                for r in t.get("releases", []):
                    item = {"name": r.get("name"), "version_codes": r.get("versionCodes", []),
                            "status": r.get("status")}
                    if r.get("userFraction") is not None:
                        item["user_fraction"] = r["userFraction"]
                    if r.get("releaseNotes"):
                        item["notes"] = {n.get("language"): n.get("text") for n in r["releaseNotes"]}
                    releases.append(item)
                tracks.append({"track": t.get("track"), "releases": releases})
            return tracks

        return await run(fn)


INSTRUCTIONS = (
    "Also access to the user's Google Play apps: reviews (and replying to them, only "
    "after the user approves the exact text), Android vitals (crash and ANR rates, "
    "error clusters) and release tracks."
)


REPORTS_INSTRUCTIONS = (
    " Also Google Play installs, ratings and the full review history, from Play's "
    "exported reports."
)


def setup(mcp: FastMCP) -> str | None:
    """Module entry point: add the Google Play tools if they are configured."""
    refresh = env("GOOGLE_PLAY_REFRESH_TOKEN").strip()
    client_id = env("GOOGLE_OAUTH_CLIENT_ID").strip()
    client_secret = env("GOOGLE_OAUTH_CLIENT_SECRET").strip()
    if not (refresh and client_id and client_secret):
        log.info("Google Play not configured: play tools disabled")
        return None
    bucket = env("GOOGLE_PLAY_REPORTS_BUCKET").strip().removeprefix("gs://").split("/")[0]
    register_play(mcp, PlayClient(client_id, client_secret, refresh), reports_bucket=bucket or None)
    return INSTRUCTIONS + (REPORTS_INSTRUCTIONS if bucket else "")
