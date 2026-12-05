"""People API client and MCP tools, against a fake People API."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from google_extras_mcp import google_api
from google_extras_mcp.contacts import PEOPLE_BASE, TOKEN_URL, ContactsClient, register_contacts, serialize, setup
from fastmcp import FastMCP

ANA = {
    "resourceName": "people/c1",
    "etag": "etag-ana",
    "names": [{"displayName": "Ana López", "givenName": "Ana", "familyName": "López"}],
    "emailAddresses": [{"value": "ana@example.com"}],
    "phoneNumbers": [{"value": "+34 600 000 001"}],
    "organizations": [{"name": "Acme"}],
    "addresses": [{"formattedValue": "Calle Mayor 1, Madrid"}],
    "urls": [{"value": "https://ana.example.com"}],
    "biographies": [{"value": "Amiga del colegio"}],
}
BOB = {
    "resourceName": "people/c2",
    "etag": "etag-bob",
    "names": [{"displayName": "Bob Smith"}],
    "emailAddresses": [{"value": "bob@work.example.org"}],
}


class FakeResponse(io.BytesIO):
    pass


class FakePeopleApi:
    """Routes urlopen calls; records them as (method, path, query, body)."""

    def __init__(self, connections_pages=None):
        self.calls: list[tuple[str, str, dict, dict | None]] = []
        self.token_requests = 0
        self.token_error: int | None = None
        self.pages = connections_pages or [[ANA, BOB]]
        self.persons = {p["resourceName"]: p for page in self.pages for p in page}

    def __call__(self, req, data=None, timeout=None):
        if isinstance(req, str):  # token endpoint: urlopen(url, data=...)
            assert req == TOKEN_URL
            self.token_requests += 1
            if self.token_error:
                raise urllib.error.HTTPError(req, self.token_error, "err", {}, io.BytesIO(b"invalid_grant"))
            form = urllib.parse.parse_qs(data.decode())
            assert form["grant_type"] == ["refresh_token"]
            return FakeResponse(json.dumps({"access_token": f"at{self.token_requests}", "expires_in": 3600}).encode())

        assert req.get_header("Authorization", "").startswith("Bearer at")
        url = urllib.parse.urlparse(req.full_url)
        path = url.path.removeprefix(urllib.parse.urlparse(PEOPLE_BASE).path)
        query = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        body = json.loads(req.data) if req.data else None
        method = req.get_method()
        self.calls.append((method, path, query, body))

        if method == "GET" and path == "/people/me/connections":
            index = int(query.get("pageToken", "0"))
            result = {"connections": self.pages[index]}
            if index + 1 < len(self.pages):
                result["nextPageToken"] = str(index + 1)
            return FakeResponse(json.dumps(result).encode())
        if method == "GET" and path[1:] in self.persons:
            return FakeResponse(json.dumps(self.persons[path[1:]]).encode())
        if method == "POST" and path == "/people:createContact":
            return FakeResponse(json.dumps({"resourceName": "people/c9", **body}).encode())
        if method == "PATCH" and path.endswith(":updateContact"):
            return FakeResponse(json.dumps({"resourceName": path[1:].split(":")[0], **body}).encode())
        raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, io.BytesIO(b"not found"))


@pytest.fixture
def api(monkeypatch):
    fake = FakePeopleApi()
    monkeypatch.setattr(google_api.urllib.request, "urlopen", fake)
    return fake


@pytest.fixture
def client(api):
    return ContactsClient("cid", "secret", "refresh")


# --------------------------------------------------------------------------
# Client
# --------------------------------------------------------------------------


def test_access_token_is_cached(client, api):
    client._request("GET", "/people/c1")
    client._request("GET", "/people/c1")
    assert api.token_requests == 1


def test_revoked_refresh_token_is_reported(client, api):
    api.token_error = 400
    with pytest.raises(ToolError, match="revoked"):
        client._request("GET", "/people/c1")


def test_api_errors_become_tool_errors(client, api):
    with pytest.raises(ToolError, match="404"):
        client._request("GET", "/people/c404")


def test_connections_are_paginated(monkeypatch):
    fake = FakePeopleApi(connections_pages=[[ANA], [BOB]])
    monkeypatch.setattr(google_api.urllib.request, "urlopen", fake)
    everyone = ContactsClient("cid", "secret", "refresh")._all_connections()
    assert [p["resourceName"] for p in everyone] == ["people/c1", "people/c2"]


def test_connections_are_cached_until_invalidated(client, api):
    client._all_connections()
    client._all_connections()
    assert sum(1 for c in api.calls if c[1] == "/people/me/connections") == 1
    client._invalidate()
    client._all_connections()
    assert sum(1 for c in api.calls if c[1] == "/people/me/connections") == 2


def test_serialize_short_and_full():
    short = serialize(ANA, full=False)
    assert short == {
        "resourceName": "people/c1",
        "name": "Ana López",
        "emails": ["ana@example.com"],
        "phones": ["+34 600 000 001"],
        "organizations": ["Acme"],
    }
    full = serialize(ANA)
    assert full["addresses"] == ["Calle Mayor 1, Madrid"]
    assert full["urls"] == ["https://ana.example.com"]
    assert full["notes"] == ["Amiga del colegio"]
    assert full["etag"] == "etag-ana"


# --------------------------------------------------------------------------
# Tools
# --------------------------------------------------------------------------


@pytest.fixture
def server(client):
    mcp = FastMCP("test")
    register_contacts(mcp, client)
    return mcp


async def call(server, tool, **args):
    async with Client(server) as c:
        return (await c.call_tool(tool, args)).data


async def test_tool_list(server):
    async with Client(server) as c:
        names = {t.name for t in await c.list_tools()}
    assert names == {"search_contacts", "list_contacts", "get_contact", "create_contact", "update_contact"}


async def test_search_by_email_is_case_insensitive(server):
    hits = await call(server, "search_contacts", query="WORK.example")
    assert [h["name"] for h in hits] == ["Bob Smith"]


async def test_search_by_name(server):
    hits = await call(server, "search_contacts", query="ana")
    assert [h["resourceName"] for h in hits] == ["people/c1"]


async def test_list_contacts_limit(server):
    assert len(await call(server, "list_contacts", limit=1)) == 1


async def test_get_contact(server):
    data = await call(server, "get_contact", resource_name="people/c1")
    assert data["name"] == "Ana López" and data["etag"] == "etag-ana"


async def test_create_contact(server, api):
    data = await call(server, "create_contact", given_name="Carla", email="carla@example.com")
    method, path, _, body = api.calls[-1]
    assert (method, path) == ("POST", "/people:createContact")
    assert body == {"names": [{"givenName": "Carla"}], "emailAddresses": [{"value": "carla@example.com"}]}
    assert data["resourceName"] == "people/c9"


async def test_create_contact_needs_something(server):
    async with Client(server) as c:
        with pytest.raises(Exception, match="Nothing to create"):
            await c.call_tool("create_contact", {})


async def test_update_contact_sends_etag_and_fields(server, api):
    await call(server, "update_contact", resource_name="people/c1", phone="+34 600 000 002")
    method, path, query, body = api.calls[-1]
    assert (method, path) == ("PATCH", "/people/c1:updateContact")
    assert query == {"updatePersonFields": "phoneNumbers"}
    assert body == {"phoneNumbers": [{"value": "+34 600 000 002"}], "etag": "etag-ana"}


async def test_update_contact_needs_something(server):
    async with Client(server) as c:
        with pytest.raises(Exception, match="Nothing to update"):
            await c.call_tool("update_contact", {"resource_name": "people/c1"})


async def test_update_invalidates_cache(server, client, api):
    await call(server, "list_contacts")
    await call(server, "update_contact", resource_name="people/c1", organization="Initech")
    await call(server, "list_contacts")
    assert sum(1 for c in api.calls if c[1] == "/people/me/connections") == 2


# --------------------------------------------------------------------------
# Extension entry point
# --------------------------------------------------------------------------


def configure(monkeypatch, refresh="refresh"):
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "cid")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "secret")
    if refresh:
        monkeypatch.setenv("GOOGLE_CONTACTS_REFRESH_TOKEN", refresh)
    else:
        monkeypatch.delenv("GOOGLE_CONTACTS_REFRESH_TOKEN", raising=False)


async def test_setup_adds_tools_when_configured(monkeypatch, api):
    configure(monkeypatch)
    mcp = FastMCP("test")
    assert "Google Contacts" in setup(mcp)
    async with Client(mcp) as c:
        assert "search_contacts" in {t.name for t in await c.list_tools()}
        await c.call_tool("list_contacts", {})
    assert api.token_requests == 1


async def test_setup_without_refresh_token_adds_nothing(monkeypatch):
    configure(monkeypatch, refresh=None)
    mcp = FastMCP("test")
    assert setup(mcp) is None
    async with Client(mcp) as c:
        assert await c.list_tools() == []
