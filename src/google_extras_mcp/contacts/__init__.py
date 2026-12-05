# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Marín Carreño

"""Google Contacts module, through the official People API.

Turned on by GOOGLE_CONTACTS_REFRESH_TOKEN (see get_token.py), with the same
OAuth client the server uses for logging in.

Keep has no official API, so it is reached with a gpsoauth master token. Contacts
is different: the People API is official OAuth2, and a first-party master-token
flow is rejected (the token is billed to Google's own GMS project). So this module
uses a stored refresh token for the owner's account (obtained once, offline) to
mint short-lived access tokens and call the People API.

Tools: search_contacts, list_contacts, get_contact, create_contact, update_contact.
Deleting contacts is intentionally not exposed.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

import anyio
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from ..config import env

log = logging.getLogger("google_extras_mcp.contacts")

TOKEN_URL = "https://oauth2.googleapis.com/token"
PEOPLE_BASE = "https://people.googleapis.com/v1"

# Fields read back for every contact.
READ_FIELDS = (
    "names,emailAddresses,phoneNumbers,organizations,addresses,"
    "biographies,urls,birthdays,metadata"
)


class ContactsClient:
    """Owner-scoped People API client backed by a stored refresh token."""

    LIST_TTL = 60  # seconds the full connections list is cached for

    def __init__(self, client_id: str, client_secret: str, refresh_token: str):
        self.client_id = client_id
        self.client_secret = client_secret
        self.refresh_token = refresh_token
        self._lock = threading.Lock()
        self._access = ""
        self._access_exp = 0.0
        self._cache: list[dict[str, Any]] | None = None
        self._cache_at = 0.0

    # -- auth --------------------------------------------------------------

    def _access_token(self) -> str:
        now = time.monotonic()
        if self._access and now < self._access_exp - 60:
            return self._access
        data = urllib.parse.urlencode({
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "refresh_token": self.refresh_token,
            "grant_type": "refresh_token",
        }).encode()
        try:
            resp = urllib.request.urlopen(TOKEN_URL, data=data, timeout=30)
            tok = json.loads(resp.read())
        except urllib.error.HTTPError as e:
            body = e.read()[:300].decode("utf-8", "replace")
            raise ToolError(
                f"Could not renew access to Google Contacts ({e.code}): "
                f"the refresh token may have been revoked. {body}"
            ) from None
        self._access = tok["access_token"]
        self._access_exp = now + int(tok.get("expires_in", 3600))
        return self._access

    # -- HTTP --------------------------------------------------------------

    def _request(self, method: str, path: str, params: dict | None = None,
                 body: dict | None = None) -> dict[str, Any]:
        url = PEOPLE_BASE + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", "Bearer " + self._access_token())
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            resp = urllib.request.urlopen(req, timeout=30)
            raw = resp.read()
            return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            detail = e.read()[:300].decode("utf-8", "replace")
            raise ToolError(f"People API {method} {path}: {e.code} {detail}") from None

    # -- connections cache -------------------------------------------------

    def _all_connections(self, force: bool = False) -> list[dict[str, Any]]:
        now = time.monotonic()
        if not force and self._cache is not None and now - self._cache_at < self.LIST_TTL:
            return self._cache
        people: list[dict[str, Any]] = []
        token = None
        while True:
            params = {
                "personFields": READ_FIELDS,
                "pageSize": 1000,
                "sortOrder": "LAST_MODIFIED_DESCENDING",
            }
            if token:
                params["pageToken"] = token
            res = self._request("GET", "/people/me/connections", params=params)
            people.extend(res.get("connections", []))
            token = res.get("nextPageToken")
            if not token:
                break
        self._cache = people
        self._cache_at = now
        return people

    def _invalidate(self) -> None:
        self._cache = None


def _vals(person: dict, key: str, sub: str = "value") -> list[str]:
    return [x.get(sub) for x in person.get(key, []) if x.get(sub)]


def serialize(person: dict, *, full: bool = True) -> dict[str, Any]:
    names = person.get("names", [])
    data: dict[str, Any] = {
        "resourceName": person.get("resourceName"),
        "name": names[0].get("displayName") if names else None,
        "emails": _vals(person, "emailAddresses"),
        "phones": _vals(person, "phoneNumbers"),
        "organizations": [o.get("name") for o in person.get("organizations", []) if o.get("name")],
    }
    if full:
        data["addresses"] = [a.get("formattedValue") for a in person.get("addresses", []) if a.get("formattedValue")]
        data["urls"] = _vals(person, "urls")
        data["notes"] = _vals(person, "biographies")
        data["etag"] = person.get("etag")
    return data


def _matches(person: dict, q: str) -> bool:
    hay = " ".join(
        [n.get("displayName", "") for n in person.get("names", [])]
        + _vals(person, "emailAddresses")
        + _vals(person, "phoneNumbers")
        + [o.get("name", "") for o in person.get("organizations", [])]
    ).lower()
    return q in hay


def _person_body(given_name, family_name, email, phone, organization, notes,
                 urls=None) -> dict[str, Any]:
    body: dict[str, Any] = {}
    if given_name is not None or family_name is not None:
        name: dict[str, str] = {}
        if given_name is not None:
            name["givenName"] = given_name
        if family_name is not None:
            name["familyName"] = family_name
        body["names"] = [name]
    if email is not None:
        body["emailAddresses"] = [{"value": email}]
    if phone is not None:
        body["phoneNumbers"] = [{"value": phone}]
    if organization is not None:
        body["organizations"] = [{"name": organization}]
    if notes is not None:
        body["biographies"] = [{"value": notes, "contentType": "TEXT_PLAIN"}]
    if urls:
        body["urls"] = [{"value": u} for u in urls]
    return body


def register_contacts(mcp: FastMCP, client: ContactsClient) -> None:
    """Register the contacts tools on the given FastMCP server."""

    async def run(fn):
        return await anyio.to_thread.run_sync(fn)

    @mcp.tool
    async def search_contacts(query: str, limit: int = 25) -> list[dict[str, Any]]:
        """Search the user's Google contacts by name, email, phone or organization.
        Case-insensitive substring match. Use get_contact for the full record."""
        q = query.strip().lower()

        def fn():
            people = client._all_connections()
            hits = [p for p in people if not q or _matches(p, q)]
            return [serialize(p, full=False) for p in hits[: max(1, min(limit, 100))]]

        return await run(fn)

    @mcp.tool
    async def list_contacts(limit: int = 25) -> list[dict[str, Any]]:
        """List the user's most recently modified Google contacts."""

        def fn():
            people = client._all_connections()
            return [serialize(p, full=False) for p in people[: max(1, min(limit, 200))]]

        return await run(fn)

    @mcp.tool
    async def get_contact(resource_name: str) -> dict[str, Any]:
        """Get one contact's full details by its resourceName (e.g. 'people/c12345')."""

        def fn():
            p = client._request("GET", "/" + resource_name.lstrip("/"),
                                params={"personFields": READ_FIELDS})
            return serialize(p)

        return await run(fn)

    @mcp.tool
    async def create_contact(
        given_name: str | None = None,
        family_name: str | None = None,
        email: str | None = None,
        phone: str | None = None,
        organization: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Create a new contact. Provide at least a name or an email."""
        body = _person_body(given_name, family_name, email, phone, organization, notes)
        if not body:
            raise ToolError("Nothing to create: give at least a name or an email.")

        def fn():
            p = client._request("POST", "/people:createContact", body=body)
            client._invalidate()
            return serialize(p)

        return await run(fn)

    @mcp.tool
    async def update_contact(
        resource_name: str,
        given_name: str | None = None,
        family_name: str | None = None,
        email: str | None = None,
        phone: str | None = None,
        organization: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Update a contact. Only the field groups you pass are replaced; the rest
        are left untouched. For names, pass given_name and/or family_name together."""
        body = _person_body(given_name, family_name, email, phone, organization, notes)
        if not body:
            raise ToolError("Nothing to update: pass at least one field.")
        fields = ",".join(body.keys())

        def fn():
            current = client._request(
                "GET", "/" + resource_name.lstrip("/"),
                params={"personFields": "metadata"})
            etag = current.get("etag")
            if not etag:
                raise ToolError("Could not read the contact's etag; aborting update.")
            payload = dict(body)
            payload["etag"] = etag
            p = client._request(
                "PATCH", "/" + resource_name.lstrip("/") + ":updateContact",
                params={"updatePersonFields": fields}, body=payload)
            client._invalidate()
            return serialize(p)

        return await run(fn)


INSTRUCTIONS = (
    "Also access to the user's Google Contacts (People API): search, list, read, create "
    "and update contacts. Contacts are never deleted through this server."
)


def setup(mcp: FastMCP) -> str | None:
    """Module entry point: add the contacts tools if Contacts is configured.

    Reads GOOGLE_CONTACTS_REFRESH_TOKEN and the OAuth client the server already
    uses (GOOGLE_OAUTH_CLIENT_ID / GOOGLE_OAUTH_CLIENT_SECRET)."""
    refresh = env("GOOGLE_CONTACTS_REFRESH_TOKEN").strip()
    client_id = env("GOOGLE_OAUTH_CLIENT_ID").strip()
    client_secret = env("GOOGLE_OAUTH_CLIENT_SECRET").strip()
    if not (refresh and client_id and client_secret):
        log.info("Google Contacts not configured: contacts tools disabled")
        return None
    register_contacts(mcp, ContactsClient(client_id, client_secret, refresh))
    return INSTRUCTIONS
