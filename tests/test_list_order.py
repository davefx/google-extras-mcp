"""Tests for list item ordering: inserting at a position, moving and reordering."""

from __future__ import annotations

import gkeepapi
import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from fastmcp import FastMCP

from google_extras_mcp.keep import KeepClient, register
from google_extras_mcp.keep.list_order import insert_items, move_item, reorder_items


def build_server(_auth, client):
    mcp = FastMCP("test")
    register(mcp, client)
    return mcp


def make_list(*texts: str) -> gkeepapi.node.List:
    note = gkeepapi.node.List()
    for text in texts:
        note.add(text, False, gkeepapi.node.NewListItemPlacementValue.Bottom)
    return note


def texts(note: gkeepapi.node.List) -> list[str]:
    return [item.text for item in note.items]


def ids(note: gkeepapi.node.List, *wanted: str) -> list[str]:
    by_text = {item.text: item.id for item in note.items}
    return [by_text[t] for t in wanted]


# --------------------------------------------------------------------------
# insert_items
# --------------------------------------------------------------------------


class TestInsertItems:
    def test_default_appends_at_the_end(self):
        note = make_list("a", "b")
        insert_items(note, ["c", "d"])
        assert texts(note) == ["a", "b", "c", "d"]

    def test_position_zero_inserts_at_the_top_keeping_order(self):
        note = make_list("a", "b")
        insert_items(note, ["x", "y"], position=0)
        assert texts(note) == ["x", "y", "a", "b"]

    def test_position_in_the_middle(self):
        note = make_list("a", "b", "c")
        insert_items(note, ["x", "y"], position=2)
        assert texts(note) == ["a", "b", "x", "y", "c"]

    def test_position_past_the_end_appends(self):
        note = make_list("a", "b")
        insert_items(note, ["x"], position=99)
        assert texts(note) == ["a", "b", "x"]

    def test_empty_list(self):
        note = make_list()
        insert_items(note, ["x", "y"], position=0)
        assert texts(note) == ["x", "y"]

    def test_negative_position_is_rejected(self):
        note = make_list("a")
        with pytest.raises(ToolError):
            insert_items(note, ["x"], position=-1)

    def test_no_gap_between_neighbours_renumbers(self):
        note = make_list("a", "b")
        a, b = note.items
        a.sort, b.sort = 101, 100  # adjacent: no integer fits between them
        insert_items(note, ["x", "y"], position=1)
        assert texts(note) == ["a", "x", "y", "b"]

    def test_returns_new_items(self):
        note = make_list("a")
        new = insert_items(note, ["x", "y"], position=0)
        assert [i.text for i in new] == ["x", "y"]
        assert all(not i.checked for i in new)


# --------------------------------------------------------------------------
# move_item
# --------------------------------------------------------------------------


class TestMoveItem:
    def test_move_to_top(self):
        note = make_list("a", "b", "c")
        move_item(note, ids(note, "c")[0], 0)
        assert texts(note) == ["c", "a", "b"]

    def test_move_to_bottom(self):
        note = make_list("a", "b", "c")
        move_item(note, ids(note, "a")[0], 2)
        assert texts(note) == ["b", "c", "a"]

    def test_move_down_into_the_middle(self):
        note = make_list("a", "b", "c", "d")
        move_item(note, ids(note, "a")[0], 2)
        assert texts(note) == ["b", "c", "a", "d"]

    def test_move_up_into_the_middle(self):
        note = make_list("a", "b", "c", "d")
        move_item(note, ids(note, "d")[0], 1)
        assert texts(note) == ["a", "d", "b", "c"]

    def test_position_past_the_end_moves_to_bottom(self):
        note = make_list("a", "b", "c")
        move_item(note, ids(note, "a")[0], 50)
        assert texts(note) == ["b", "c", "a"]

    def test_same_position_changes_nothing(self):
        note = make_list("a", "b", "c")
        before = [i.sort for i in note.items]
        move_item(note, ids(note, "b")[0], 1)
        assert texts(note) == ["a", "b", "c"]
        assert [i.sort for i in note.items] == before

    def test_only_the_moved_item_changes_when_there_is_a_gap(self):
        note = make_list("a", "b", "c")
        a_sort, b_sort = note.items[0].sort, note.items[1].sort
        move_item(note, ids(note, "c")[0], 0)
        by_text = {i.text: i.sort for i in note.items}
        assert (by_text["a"], by_text["b"]) == (a_sort, b_sort)

    def test_no_gap_renumbers(self):
        note = make_list("a", "b", "c")
        for item, value in zip(note.items, (102, 101, 100)):
            item.sort = value
        move_item(note, ids(note, "c")[0], 1)
        assert texts(note) == ["a", "c", "b"]

    def test_unknown_item(self):
        note = make_list("a")
        with pytest.raises(ToolError, match="not found"):
            move_item(note, "nope", 0)

    def test_negative_position_is_rejected(self):
        note = make_list("a", "b")
        with pytest.raises(ToolError):
            move_item(note, ids(note, "a")[0], -1)


# --------------------------------------------------------------------------
# reorder_items
# --------------------------------------------------------------------------


class TestReorderItems:
    def test_full_order(self):
        note = make_list("a", "b", "c")
        reorder_items(note, ids(note, "c", "a", "b"))
        assert texts(note) == ["c", "a", "b"]

    def test_partial_order_puts_given_items_first(self):
        note = make_list("a", "b", "c", "d")
        reorder_items(note, ids(note, "d", "b"))
        assert texts(note) == ["d", "b", "a", "c"]

    def test_unknown_id_is_rejected(self):
        note = make_list("a", "b")
        with pytest.raises(ToolError, match="not found"):
            reorder_items(note, ["nope"])
        assert texts(note) == ["a", "b"]

    def test_duplicate_id_is_rejected(self):
        note = make_list("a", "b")
        a = ids(note, "a")[0]
        with pytest.raises(ToolError, match="more than once"):
            reorder_items(note, [a, a])

    def test_empty_order_is_rejected(self):
        note = make_list("a")
        with pytest.raises(ToolError):
            reorder_items(note, [])

    def test_survives_save_and_reload(self):
        note = make_list("a", "b", "c")
        reorder_items(note, ids(note, "b", "c", "a"))
        raw = note.save(False)
        children = [child.save(False) for child in note.children]
        clone = gkeepapi.node.List()
        clone.load(raw)
        for child_raw in children:
            item = gkeepapi.node.ListItem()
            item.load(child_raw)
            clone.append(item)
        assert texts(clone) == ["b", "c", "a"]


# --------------------------------------------------------------------------
# MCP tools (integration through the FastMCP client, Keep faked in memory)
# --------------------------------------------------------------------------


class FakeKeep:
    def __init__(self):
        self.notes: dict[str, object] = {}
        self._labels: dict[str, gkeepapi.node.Label] = {}

    def get(self, note_id):
        return self.notes.get(note_id)

    def findLabel(self, name, create=False):  # noqa: N802 - mirrors gkeepapi
        if name not in self._labels and create:
            label = gkeepapi.node.Label()
            label.name = name
            self._labels[name] = label
        return self._labels.get(name)

    def labels(self):
        return list(self._labels.values())


class FakeKeepClient(KeepClient):
    def __init__(self, keep: FakeKeep, unsafe: bool = False):
        super().__init__("me@example.com", "token", None, "keep-mcp", unsafe)
        self.keep = keep

    def run(self, fn, *, write: bool = False):
        return fn(self.keep)


@pytest.fixture
def env():
    keep = FakeKeep()
    client = FakeKeepClient(keep)
    mine = make_list("a", "b", "c")
    mine.labels.add(keep.findLabel("keep-mcp", create=True))
    foreign = make_list("x", "y")
    keep.notes[mine.id] = mine
    keep.notes[foreign.id] = foreign
    return build_server(None, client), mine, foreign


async def call(server, tool, **args):
    async with Client(server) as client:
        return (await client.call_tool(tool, args)).data


async def test_add_list_items_at_position(env):
    server, mine, _ = env
    data = await call(server, "add_list_items", note_id=mine.id, items=["n1", "n2"], position=1)
    assert [i["text"] for i in data["items"]] == ["a", "n1", "n2", "b", "c"]


async def test_add_list_items_default_still_appends(env):
    server, mine, _ = env
    data = await call(server, "add_list_items", note_id=mine.id, items=["n"])
    assert [i["text"] for i in data["items"]] == ["a", "b", "c", "n"]


async def test_move_list_item_tool(env):
    server, mine, _ = env
    data = await call(server, "move_list_item", note_id=mine.id, item_id=ids(mine, "c")[0], position=0)
    assert [i["text"] for i in data["items"]] == ["c", "a", "b"]


async def test_reorder_list_items_tool(env):
    server, mine, _ = env
    data = await call(server, "reorder_list_items", note_id=mine.id, item_ids=ids(mine, "b", "a"))
    assert [i["text"] for i in data["items"]] == ["b", "a", "c"]


async def test_reorder_respects_safe_mode(env):
    server, _, foreign = env
    async with Client(server) as client:
        with pytest.raises(Exception, match="Safe mode"):
            await client.call_tool("reorder_list_items", {"note_id": foreign.id, "item_ids": ids(foreign, "y")})
    assert texts(foreign) == ["x", "y"]


async def test_move_respects_safe_mode(env):
    server, _, foreign = env
    async with Client(server) as client:
        with pytest.raises(Exception, match="Safe mode"):
            await client.call_tool("move_list_item", {"note_id": foreign.id, "item_id": ids(foreign, "y")[0], "position": 0})
    assert texts(foreign) == ["x", "y"]


# --------------------------------------------------------------------------
# Hierarchy (subitems). Keep allows one level: a subitem has no subitems.
# --------------------------------------------------------------------------

from google_extras_mcp.keep import serialize  # noqa: E402
from google_extras_mcp.keep.list_order import set_parent  # noqa: E402


def make_tree():
    """a (a1, a2), b, c"""
    note = make_list("a", "a1", "a2", "b", "c")
    a, a1, a2 = note.items[:3]
    a.indent(a1)
    a.indent(a2)
    return note


def by_text(note, text):
    return next(i for i in note.items if i.text == text)


def tree(note):
    """Flat order with subitems marked by '-'."""
    return [("-" if i.indented else "") + i.text for i in note.items]


class TestHierarchy:
    def test_make_tree(self):
        assert tree(make_tree()) == ["a", "-a1", "-a2", "b", "c"]

    def test_serialize_reports_parent(self):
        note = make_tree()
        items = {i["text"]: i for i in serialize(note)["items"]}
        assert items["a1"]["parent_id"] == by_text(note, "a").id
        assert items["a"]["parent_id"] is None

    # insert -----------------------------------------------------------

    def test_insert_under_parent_appends_to_its_subitems(self):
        note = make_tree()
        insert_items(note, ["x", "y"], parent_id=by_text(note, "a").id)
        assert tree(note) == ["a", "-a1", "-a2", "-x", "-y", "b", "c"]

    def test_insert_under_parent_at_position(self):
        note = make_tree()
        insert_items(note, ["x"], position=0, parent_id=by_text(note, "a").id)
        assert tree(note) == ["a", "-x", "-a1", "-a2", "b", "c"]

    def test_insert_under_childless_item(self):
        note = make_tree()
        insert_items(note, ["x"], parent_id=by_text(note, "b").id)
        assert tree(note) == ["a", "-a1", "-a2", "b", "-x", "c"]

    def test_insert_top_level_position_counts_top_level_items(self):
        note = make_tree()
        insert_items(note, ["x"], position=1)
        assert tree(note) == ["a", "-a1", "-a2", "x", "b", "c"]

    def test_insert_top_level_at_the_end(self):
        note = make_tree()
        insert_items(note, ["x"])
        assert tree(note) == ["a", "-a1", "-a2", "b", "c", "x"]

    def test_insert_under_a_subitem_is_rejected(self):
        note = make_tree()
        with pytest.raises(ToolError, match="one level"):
            insert_items(note, ["x"], parent_id=by_text(note, "a1").id)
        assert tree(note) == ["a", "-a1", "-a2", "b", "c"]

    def test_insert_under_unknown_parent(self):
        note = make_tree()
        with pytest.raises(ToolError, match="not found"):
            insert_items(note, ["x"], parent_id="nope")
        assert tree(note) == ["a", "-a1", "-a2", "b", "c"]

    # move -------------------------------------------------------------

    def test_moving_a_parent_takes_its_subitems(self):
        note = make_tree()
        move_item(note, by_text(note, "a").id, 2)
        assert tree(note) == ["b", "c", "a", "-a1", "-a2"]

    def test_top_level_position_ignores_subitems(self):
        note = make_tree()
        move_item(note, by_text(note, "c").id, 1)
        assert tree(note) == ["a", "-a1", "-a2", "c", "b"]

    def test_move_subitem_among_siblings(self):
        note = make_tree()
        move_item(note, by_text(note, "a2").id, 0)
        assert tree(note) == ["a", "-a2", "-a1", "b", "c"]

    # reorder ----------------------------------------------------------

    def test_reorder_subitems(self):
        note = make_tree()
        reorder_items(note, ids(note, "a2", "a1"))
        assert tree(note) == ["a", "-a2", "-a1", "b", "c"]

    def test_reorder_top_level_keeps_blocks(self):
        note = make_tree()
        reorder_items(note, ids(note, "c", "b", "a"))
        assert tree(note) == ["c", "b", "a", "-a1", "-a2"]

    def test_reorder_mixing_levels_is_rejected(self):
        note = make_tree()
        with pytest.raises(ToolError, match="same parent"):
            reorder_items(note, ids(note, "b", "a1"))

    # set_parent -------------------------------------------------------

    def test_indent_goes_last_under_the_new_parent(self):
        note = make_tree()
        set_parent(note, by_text(note, "c").id, by_text(note, "a").id)
        assert tree(note) == ["a", "-a1", "-a2", "-c", "b"]
        assert by_text(note, "c").super_list_item_id == by_text(note, "a").id

    def test_dedent_goes_right_after_the_old_parent_block(self):
        note = make_tree()
        set_parent(note, by_text(note, "a1").id, None)
        assert tree(note) == ["a", "-a2", "a1", "b", "c"]

    def test_move_to_another_parent(self):
        note = make_tree()
        set_parent(note, by_text(note, "a1").id, by_text(note, "b").id)
        assert tree(note) == ["a", "-a2", "b", "-a1", "c"]

    def test_same_parent_changes_nothing(self):
        note = make_tree()
        set_parent(note, by_text(note, "a1").id, by_text(note, "a").id)
        assert tree(note) == ["a", "-a1", "-a2", "b", "c"]

    def test_dedent_top_level_item_changes_nothing(self):
        note = make_tree()
        set_parent(note, by_text(note, "b").id, None)
        assert tree(note) == ["a", "-a1", "-a2", "b", "c"]

    def test_item_with_subitems_cannot_be_indented(self):
        note = make_tree()
        with pytest.raises(ToolError, match="one level"):
            set_parent(note, by_text(note, "a").id, by_text(note, "b").id)

    def test_parent_must_be_top_level(self):
        note = make_tree()
        with pytest.raises(ToolError, match="one level"):
            set_parent(note, by_text(note, "c").id, by_text(note, "a1").id)

    def test_item_cannot_be_its_own_parent(self):
        note = make_tree()
        with pytest.raises(ToolError, match="itself"):
            set_parent(note, by_text(note, "b").id, by_text(note, "b").id)

    def test_unknown_parent(self):
        note = make_tree()
        with pytest.raises(ToolError, match="not found"):
            set_parent(note, by_text(note, "b").id, "nope")


@pytest.fixture
def tree_env():
    keep = FakeKeep()
    note = make_tree()
    note.labels.add(keep.findLabel("keep-mcp", create=True))
    keep.notes[note.id] = note
    return build_server(None, FakeKeepClient(keep)), note


async def test_add_list_items_under_parent_tool(tree_env):
    server, note = tree_env
    data = await call(server, "add_list_items", note_id=note.id, items=["x"],
                      parent_id=by_text(note, "b").id)
    x = next(i for i in data["items"] if i["text"] == "x")
    assert x["parent_id"] == by_text(note, "b").id


async def test_set_list_item_parent_tool(tree_env):
    server, note = tree_env
    data = await call(server, "set_list_item_parent", note_id=note.id,
                      item_id=by_text(note, "a1").id, parent_id=None)
    assert [("-" if i["parent_id"] else "") + i["text"] for i in data["items"]] == \
        ["a", "-a2", "a1", "b", "c"]
