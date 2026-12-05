# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Marín Carreño

"""Ordering and nesting of checklist items.

Google Keep orders list items by their ``sort`` value, highest first. Keep
allows one level of nesting: a top-level item may have subitems, which are
always shown right under it and ordered among themselves by their own
``sort`` values. So ordering works per group of siblings: the top-level items,
or the subitems of one parent. Positions are 0-based indexes inside that group
(0 = first); moving a parent moves its subitems with it.

When an item is placed between two siblings it gets a ``sort`` value halfway
between theirs, so only that item changes. If there is no free integer between
them, the group is renumbered.
"""

from __future__ import annotations

from typing import Any

import gkeepapi
from fastmcp.exceptions import ToolError

SORT_DELTA = gkeepapi.node.List.SORT_DELTA

ONE_LEVEL = "Google Keep allows only one level of subitems"


def _check_position(position: int) -> None:
    if position < 0:
        raise ToolError("position must be 0 (first) or greater")


def _find(note: Any, item_id: str) -> Any:
    item = next((i for i in note.items if i.id == item_id), None)
    if item is None:
        raise ToolError(f"List item not found: {item_id}")
    return item


def _top_level(note: Any) -> list[Any]:
    return [i for i in note.items if not i.indented]


def _group(note: Any, item: Any) -> list[Any]:
    """The siblings of item (item included), in display order."""
    return item.parent_item.subitems if item.indented else _top_level(note)


def _renumber(order: list[Any]) -> None:
    """Give the items descending sort values in the given order."""
    if not order:
        return
    start = max(int(i.sort) for i in order)
    for k, item in enumerate(order):
        value = start - k * SORT_DELTA
        if int(item.sort) != value:
            item.sort = value


def _place(group: list[Any], item: Any, index: int) -> None:
    """Move item so that it ends up at `index` among the siblings in `group`."""
    others = [i for i in group if i is not item]
    index = min(index, len(others))
    above = others[index - 1] if index > 0 else None
    below = others[index] if index < len(others) else None
    hi = int(above.sort) if above is not None else None
    lo = int(below.sort) if below is not None else None
    current = int(item.sort)

    # Already in place: change nothing.
    if (hi is None or current < hi) and (lo is None or current > lo):
        return

    if hi is None and lo is None:
        return
    if hi is None:
        item.sort = lo + SORT_DELTA
    elif lo is None:
        item.sort = hi - SORT_DELTA
    elif hi - lo >= 2:
        item.sort = (hi + lo) // 2
    else:
        _renumber(others[:index] + [item] + others[index:])


def _parent_for(note: Any, parent_id: str) -> Any:
    parent = _find(note, parent_id)
    if parent.indented:
        raise ToolError(f"{ONE_LEVEL}: {parent_id} is itself a subitem")
    return parent


def insert_items(
    note: Any,
    texts: list[str],
    position: int | None = None,
    parent_id: str | None = None,
) -> list[Any]:
    """Add unchecked items, in the given order, starting at `position` among their
    siblings (None = last). With `parent_id` they become subitems of that item."""
    if position is not None:
        _check_position(position)
    parent = _parent_for(note, parent_id) if parent_id else None

    new = []
    for text in texts:
        item = note.add(text, False, gkeepapi.node.NewListItemPlacementValue.Bottom)
        if parent is not None:
            parent.indent(item)
        new.append(item)
    for k, item in enumerate(new):
        group = _group(note, item)
        _place(group, item, len(group) if position is None else position + k)
    return new


def move_item(note: Any, item_id: str, position: int) -> Any:
    """Move one item to `position` among its siblings (past the end = last)."""
    _check_position(position)
    item = _find(note, item_id)
    _place(_group(note, item), item, position)
    return item


def reorder_items(note: Any, item_ids: list[str]) -> None:
    """Put the given siblings first, in that order; the rest of their group keeps
    its order after them."""
    if not item_ids:
        raise ToolError("item_ids must list at least one item")
    seen: set[str] = set()
    for item_id in item_ids:
        if item_id in seen:
            raise ToolError(f"Item listed more than once: {item_id}")
        seen.add(item_id)
    first = [_find(note, item_id) for item_id in item_ids]
    parents = {i.parent_item.id if i.indented else None for i in first}
    if len(parents) > 1:
        raise ToolError(
            "All items must have the same parent: reorder the top-level items and the "
            "subitems of each parent separately"
        )
    rest = [i for i in _group(note, first[0]) if i.id not in seen]
    _renumber(first + rest)


def set_parent(note: Any, item_id: str, parent_id: str | None) -> Any:
    """Make item a subitem of `parent_id` (placed last among its subitems), or a
    top-level item again with None (placed right after its old parent's block)."""
    item = _find(note, item_id)

    if parent_id is None:
        if not item.indented:
            return item
        old = item.parent_item
        old.dedent(item)
        top = _top_level(note)
        others = [i for i in top if i is not item]
        _place(top, item, others.index(old) + 1)
        return item

    parent = _find(note, parent_id)
    if parent is item:
        raise ToolError("An item cannot be a subitem of itself")
    if parent.indented:
        raise ToolError(f"{ONE_LEVEL}: {parent_id} is itself a subitem")
    if item.subitems:
        raise ToolError(f"{ONE_LEVEL}: {item_id} has subitems of its own")
    if item.parent_item is parent:
        return item
    if item.indented:
        item.parent_item.dedent(item)
    parent.indent(item)
    group = parent.subitems
    _place(group, item, len(group))
    return item
