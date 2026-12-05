"""Tests for note sharing: reporting collaborators and adding/removing them."""

from __future__ import annotations

import gkeepapi
import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from google_extras_mcp.keep import serialize
from google_extras_mcp.keep.sharing import (
    collaborators,
    family_group_email,
    is_shared,
    restore_role_info,
    update_sharing,
)

from test_list_order import FakeKeep, FakeKeepClient, build_server, make_list

OWNER = "me@example.com"
FAMILY = "family-123@family.example.com"


def family_note(shared_with_family: bool = True) -> gkeepapi.node.Note:
    note = gkeepapi.node.Note()
    raw = [{"email": OWNER, "role": "O", "type": "USER", "auxiliary_type": "NONE"}]
    if shared_with_family:
        raw.append({"email": FAMILY, "role": "W", "type": "GROUP", "auxiliary_type": "FAMILY"})
    note.collaborators.load(raw, [])
    return note


def make_note(*, shared_with: list[str] = (), owner: bool = True) -> gkeepapi.node.Note:
    note = gkeepapi.node.Note()
    note.title = "n"
    raw = ([{"email": OWNER, "role": "O"}] if owner else []) + [
        {"email": e, "role": "W"} for e in shared_with
    ]
    note.collaborators.load(raw, [])
    return note


class TestReporting:
    def test_note_without_collaborators_is_not_shared(self):
        note = make_note(owner=False)
        assert not is_shared(note)
        assert collaborators(note) == []

    def test_owner_alone_is_not_shared(self):
        note = make_note()
        assert not is_shared(note)
        assert collaborators(note) == [{"email": OWNER, "role": "owner", "kind": "user"}]

    def test_note_with_collaborator_is_shared(self):
        note = make_note(shared_with=["ana@example.com"])
        assert is_shared(note)
        assert {"email": "ana@example.com", "role": "collaborator", "kind": "user"} in collaborators(note)

    def test_pending_invitation_counts_as_shared(self):
        note = make_note()
        note.collaborators.add("bob@example.com")
        assert is_shared(note)
        assert {"email": "bob@example.com", "role": "pending", "kind": "user"} in collaborators(note)

    def test_pending_removal_is_not_listed(self):
        note = make_note(shared_with=["ana@example.com"])
        note.collaborators.remove("ana@example.com")
        assert not is_shared(note)
        assert all(c["email"] != "ana@example.com" for c in collaborators(note))

    def test_serialize_includes_sharing(self):
        note = make_note(shared_with=["ana@example.com"])
        data = serialize(note)
        assert data["shared"] is True
        assert {"email": "ana@example.com", "role": "collaborator", "kind": "user"} in data["collaborators"]
        assert serialize(make_note())["shared"] is False


class TestFamilyGroup:
    def test_family_group_is_reported(self):
        note = family_note()
        assert {"email": FAMILY, "role": "collaborator", "kind": "family_group"} in collaborators(note)
        assert is_shared(note)
        data = serialize(note)
        assert data["shared_with_family"] is True

    def test_users_have_kind_user(self):
        note = make_note(shared_with=["ana@example.com"])
        assert {"email": "ana@example.com", "role": "collaborator", "kind": "user"} in collaborators(note)
        assert serialize(note)["shared_with_family"] is False

    def test_family_kind_survives_save(self):
        note = family_note()
        saved = note.save(False)
        entry = next(c for c in saved["collaborators"] if c["email"] == FAMILY)
        assert (entry["type"], entry["auxiliary_type"]) == ("GROUP", "FAMILY")

    def test_discovery_from_notes(self):
        assert family_group_email([make_note(), family_note()]) == FAMILY

    def test_discovery_without_family_notes(self):
        assert family_group_email([make_note()]) is None

    def test_configured_email_wins(self):
        assert family_group_email([family_note()], configured="other@family.example.com") == "other@family.example.com"

    def test_share_with_family(self):
        note = make_note()
        update_sharing(note, family=True, family_email=FAMILY)
        assert {"email": FAMILY, "role": "pending", "kind": "family_group"} in collaborators(note)
        requests = note.save(False)["shareRequests"]
        assert {"email": FAMILY, "type": "WR"} in requests

    def test_stop_sharing_with_family(self):
        note = family_note()
        update_sharing(note, family=False, family_email=FAMILY)
        assert not is_shared(note)

    def test_share_with_family_without_known_group(self):
        with pytest.raises(ToolError, match="family group"):
            update_sharing(make_note(), family=True, family_email=None)

    def test_stop_sharing_with_family_when_not_shared(self):
        with pytest.raises(ToolError, match="not shared"):
            update_sharing(make_note(), family=False, family_email=FAMILY)


class TestStateRoundTrip:
    """gkeepapi dumps collaborators as 'collaborators' but loads them from 'roleInfo'."""

    def test_collaborators_survive_dump_and_reload(self):
        note = family_note()
        note.collaborators.load(
            note.save(False)["collaborators"] + [{"email": "ana@example.com", "role": "W"}], []
        )
        state = {"nodes": [note.save(False)], "labels": []}
        restore_role_info(state)
        clone = gkeepapi.node.Note()
        clone.load(state["nodes"][0])
        assert is_shared(clone)
        kinds = {c["email"]: c["kind"] for c in collaborators(clone)}
        assert kinds == {OWNER: "user", FAMILY: "family_group", "ana@example.com": "user"}

    def test_existing_role_info_is_kept(self):
        state = {"nodes": [{"roleInfo": [{"email": "x@y.z", "role": "W"}], "collaborators": []}]}
        restore_role_info(state)
        assert state["nodes"][0]["roleInfo"] == [{"email": "x@y.z", "role": "W"}]

    def test_state_without_nodes(self):
        restore_role_info({})
        restore_role_info(None)


class TestUpdateSharing:
    def test_add(self):
        note = make_note()
        update_sharing(note, add=["Ana@Example.com "])
        assert "ana@example.com" in note.collaborators.all()

    def test_remove(self):
        note = make_note(shared_with=["ana@example.com"])
        update_sharing(note, remove=["ana@example.com"])
        assert not is_shared(note)

    def test_cannot_remove_owner(self):
        note = make_note()
        with pytest.raises(ToolError, match="owner"):
            update_sharing(note, remove=[OWNER])

    def test_invalid_email(self):
        note = make_note()
        with pytest.raises(ToolError, match="email"):
            update_sharing(note, add=["not-an-email"])
        assert not is_shared(note)

    def test_pending_entry_keeps_raw_type_out_of_requests(self):
        note = make_note()
        update_sharing(note, add=["bob@example.com"])
        assert {"email": "bob@example.com", "type": "WR"} in note.save(False)["shareRequests"]

    def test_nothing_to_do(self):
        with pytest.raises(ToolError):
            update_sharing(make_note())

    def test_removing_someone_not_shared_is_an_error(self):
        with pytest.raises(ToolError, match="not shared"):
            update_sharing(make_note(), remove=["ana@example.com"])


# --------------------------------------------------------------------------
# MCP tools
# --------------------------------------------------------------------------


@pytest.fixture
def env():
    keep = FakeKeep()
    mine = make_note(shared_with=["ana@example.com"])
    mine.labels.add(keep.findLabel("keep-mcp", create=True))
    foreign = make_note()
    mine_family = family_note(shared_with_family=False)
    mine_family.labels.add(keep.findLabel("keep-mcp", create=True))
    other_family = family_note()  # lets the server discover the family group address
    keep.notes = {n.id: n for n in (mine, foreign, mine_family, other_family)}
    keep.all = lambda: list(keep.notes.values())
    keep.find = lambda **kwargs: list(keep.notes.values())
    return build_server(None, FakeKeepClient(keep)), mine, foreign, mine_family


async def test_get_note_reports_sharing(env):
    server, mine, _, _ = env
    async with Client(server) as client:
        data = (await client.call_tool("get_note", {"note_id": mine.id})).data
    assert data["shared"] is True


async def test_share_note_tool(env):
    server, mine, _, _ = env
    async with Client(server) as client:
        data = (await client.call_tool(
            "share_note",
            {"note_id": mine.id, "add_emails": ["bob@example.com"], "remove_emails": ["ana@example.com"]},
        )).data
    emails = {c["email"]: c["role"] for c in data["collaborators"]}
    assert emails.get("bob@example.com") == "pending"
    assert "ana@example.com" not in emails


async def test_share_note_respects_safe_mode(env):
    server, _, foreign, _ = env
    async with Client(server) as client:
        with pytest.raises(Exception, match="Safe mode"):
            await client.call_tool("share_note", {"note_id": foreign.id, "add_emails": ["bob@example.com"]})
    assert not is_shared(foreign)


async def test_share_note_with_family_tool(env):
    server, _, _, note = env
    async with Client(server) as client:
        data = (await client.call_tool("share_note", {"note_id": note.id, "family_group": True})).data
    assert data["shared_with_family"] is True


async def test_search_notes_shared_filter(env):
    server, mine, foreign, _ = env
    async with Client(server) as client:
        shared = (await client.call_tool("search_notes", {"shared": True})).data
        not_shared = (await client.call_tool("search_notes", {"shared": False})).data
    shared_ids = {n["id"] for n in shared}
    assert mine.id in shared_ids and foreign.id not in shared_ids
    assert foreign.id in {n["id"] for n in not_shared}
