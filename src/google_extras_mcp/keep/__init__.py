# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Marín Carreño

"""Google Keep module, through gkeepapi (Keep's unofficial, internal API).

Turned on by GOOGLE_EMAIL + GOOGLE_MASTER_TOKEN. Notes created through the
server get a label (KEEP_LABEL, default 'keep-mcp'); in safe mode, the default,
only notes with that label can be changed.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

import anyio
import gkeepapi
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from ..config import caller, env, env_bool
from .list_order import insert_items, move_item, reorder_items, set_parent
from .sharing import (
    collaborators,
    family_group_email,
    is_shared,
    is_shared_with_family,
    restore_role_info,
    update_sharing,
)

log = logging.getLogger("google_extras_mcp.keep")


class KeepClient:
    """Thread-safe wrapper around a single gkeepapi session."""

    SYNC_INTERVAL = 30  # seconds between background re-syncs on reads

    def __init__(self, email: str, master_token: str, state_file: Path, label: str, unsafe: bool,
                 family_email: str | None = None):
        self.email = email
        self.family_email = family_email or None
        self.master_token = master_token
        self.state_file = state_file
        self.label_name = label
        self.unsafe = unsafe
        self._keep: gkeepapi.Keep | None = None
        self._lock = threading.Lock()
        self._last_sync = 0.0

    # -- session -----------------------------------------------------------

    def _ensure(self) -> gkeepapi.Keep:
        if self._keep is None:
            state = None
            if self.state_file.exists():
                try:
                    state = json.loads(self.state_file.read_text())
                except (OSError, ValueError):
                    log.warning("Ignoring unreadable Keep state cache")
            restore_role_info(state)
            keep = gkeepapi.Keep()
            keep.authenticate(self.email, self.master_token, state=state, sync=True)
            self._keep = keep
            self._persist()
            self._last_sync = time.monotonic()
        return self._keep

    def _persist(self) -> None:
        if self._keep is None:
            return
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._keep.dump()))
        tmp.chmod(0o600)
        tmp.replace(self.state_file)

    def _sync(self, force: bool = False) -> gkeepapi.Keep:
        keep = self._ensure()
        if force or time.monotonic() - self._last_sync > self.SYNC_INTERVAL:
            keep.sync()
            self._persist()
            self._last_sync = time.monotonic()
        return keep

    def run(self, fn, *, write: bool = False):
        """Run fn(keep) under the lock, syncing before and (for writes) after."""
        with self._lock:
            keep = self._sync()
            result = fn(keep)
            if write:
                self._sync(force=True)
            return result

    # -- helpers -----------------------------------------------------------

    def label(self, keep: gkeepapi.Keep, name: str) -> Any:
        return keep.findLabel(name, create=True)

    def get_note(self, keep: gkeepapi.Keep, note_id: str) -> Any:
        note = keep.get(note_id)
        if note is None or note.deleted:
            raise ToolError(f"Note not found: {note_id}")
        return note

    def check_writable(self, keep: gkeepapi.Keep, note: Any) -> None:
        if self.unsafe:
            return
        own = keep.findLabel(self.label_name)
        if own is None or not note.labels.get(own.id):
            raise ToolError(
                f"Safe mode: only notes with the '{self.label_name}' label can be modified. "
                "Add that label to the note in Google Keep, or enable UNSAFE_MODE on the server."
            )


def serialize(note: Any, *, full: bool = True) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": note.id,
        "type": "list" if isinstance(note, gkeepapi.node.List) else "note",
        "title": note.title,
        "pinned": note.pinned,
        "archived": note.archived,
        "trashed": note.trashed,
        "color": note.color.value,
        "labels": [label.name for label in note.labels.all()],
        "shared": is_shared(note),
        "shared_with_family": is_shared_with_family(note),
        "collaborators": collaborators(note),
        "updated": note.timestamps.updated.isoformat() if note.timestamps.updated else None,
        "url": note.url,
    }
    if isinstance(note, gkeepapi.node.List):
        items = [
            {
                "id": i.id,
                "text": i.text,
                "checked": i.checked,
                "parent_id": i.parent_item.id if i.indented else None,
            }
            for i in note.items
        ]
        data["items"] = items if full else items[:10]
    else:
        text = note.text or ""
        data["text"] = text if full or len(text) <= 500 else text[:500] + "…"
    return data


def parse_color(color: str | None) -> Any:
    if color is None:
        return None
    value = color.strip().upper()
    if value == "WHITE":
        value = "DEFAULT"
    try:
        return gkeepapi.node.ColorValue(value)
    except ValueError:
        valid = ", ".join(c.value for c in gkeepapi.node.ColorValue)
        raise ToolError(f"Invalid color '{color}'. Valid colors: {valid}") from None


# --------------------------------------------------------------------------
# MCP server
# --------------------------------------------------------------------------


def register(mcp: FastMCP, keep_client: KeepClient) -> str:
    """Add the Keep tools to the server and return their instructions."""

    async def call(fn, *, write: bool = False, action: str):
        log.info("%s by %s", action, caller())
        return await anyio.to_thread.run_sync(lambda: keep_client.run(fn, write=write))

    @mcp.tool
    async def search_notes(
        query: str = "",
        label: str | None = None,
        pinned: bool | None = None,
        include_archived: bool = False,
        include_trashed: bool = False,
        shared: bool | None = None,
        limit: int = 25,
    ) -> list[dict[str, Any]]:
        """Search notes by text in title/body. Empty query lists recent notes.
        `shared`: true = only notes shared with someone (or the family group), false =
        only unshared notes. Long note bodies are truncated; use get_note for the full content."""

        def fn(keep: gkeepapi.Keep):
            labels = None
            if label:
                found = keep.findLabel(label)
                if found is None:
                    return []
                labels = [found]
            notes = keep.find(
                query=query or None,
                labels=labels,
                pinned=pinned,
                archived=None if include_archived else False,
                trashed=include_trashed,
            )
            if shared is not None:
                notes = [n for n in notes if is_shared(n) == shared]
            notes = sorted(notes, key=lambda n: n.timestamps.updated, reverse=True)
            return [serialize(n, full=False) for n in notes[: max(1, min(limit, 100))]]

        return await call(fn, action="search_notes")

    @mcp.tool
    async def get_note(note_id: str) -> dict[str, Any]:
        """Get the full content of a note or checklist by its id."""
        return await call(lambda keep: serialize(keep_client.get_note(keep, note_id)), action="get_note")

    @mcp.tool
    async def list_labels() -> list[str]:
        """List all label names."""
        return await call(lambda keep: sorted(lbl.name for lbl in keep.labels()), action="list_labels")

    @mcp.tool
    async def create_note(
        title: str = "",
        text: str = "",
        labels: list[str] | None = None,
        pinned: bool = False,
        color: str | None = None,
    ) -> dict[str, Any]:
        """Create a text note. Color is one of WHITE, RED, ORANGE, YELLOW, GREEN, TEAL,
        BLUE, CERULEAN, PURPLE, PINK, BROWN, GRAY."""
        color_value = parse_color(color)

        def fn(keep: gkeepapi.Keep):
            note = keep.createNote(title, text)
            note.labels.add(keep_client.label(keep, keep_client.label_name))
            for name in labels or []:
                note.labels.add(keep_client.label(keep, name))
            note.pinned = pinned
            if color_value is not None:
                note.color = color_value
            return note

        note = await call(fn, write=True, action="create_note")
        return serialize(note)

    @mcp.tool
    async def create_list(
        title: str,
        items: list[str],
        labels: list[str] | None = None,
        pinned: bool = False,
    ) -> dict[str, Any]:
        """Create a checklist with the given unchecked items."""

        def fn(keep: gkeepapi.Keep):
            note = keep.createList(title, [(item, False) for item in items])
            note.labels.add(keep_client.label(keep, keep_client.label_name))
            for name in labels or []:
                note.labels.add(keep_client.label(keep, name))
            note.pinned = pinned
            return note

        note = await call(fn, write=True, action="create_list")
        return serialize(note)

    @mcp.tool
    async def update_note(
        note_id: str,
        title: str | None = None,
        text: str | None = None,
        pinned: bool | None = None,
        archived: bool | None = None,
        color: str | None = None,
        add_labels: list[str] | None = None,
        remove_labels: list[str] | None = None,
    ) -> dict[str, Any]:
        """Update a note. Only the given fields change. `text` replaces the whole body
        and is not allowed for checklists (use add_list_items / set_list_item instead)."""
        color_value = parse_color(color)

        def fn(keep: gkeepapi.Keep):
            note = keep_client.get_note(keep, note_id)
            keep_client.check_writable(keep, note)
            if title is not None:
                note.title = title
            if text is not None:
                if isinstance(note, gkeepapi.node.List):
                    raise ToolError("Cannot set text on a checklist")
                note.text = text
            if pinned is not None:
                note.pinned = pinned
            if archived is not None:
                note.archived = archived
            if color_value is not None:
                note.color = color_value
            for name in add_labels or []:
                note.labels.add(keep_client.label(keep, name))
            for name in remove_labels or []:
                if name == keep_client.label_name and not keep_client.unsafe:
                    raise ToolError(f"Cannot remove the '{name}' label in safe mode")
                found = keep.findLabel(name)
                if found is not None:
                    note.labels.remove(found)
            return note

        note = await call(fn, write=True, action=f"update_note {note_id}")
        return serialize(note)

    def writable_list(keep: gkeepapi.Keep, note_id: str) -> Any:
        note = keep_client.get_note(keep, note_id)
        if not isinstance(note, gkeepapi.node.List):
            raise ToolError("Note is not a checklist")
        keep_client.check_writable(keep, note)
        return note

    @mcp.tool
    async def add_list_items(
        note_id: str,
        items: list[str],
        position: int | None = None,
        parent_id: str | None = None,
    ) -> dict[str, Any]:
        """Add unchecked items to a checklist, keeping their given order.
        With `parent_id` they become subitems of that (top-level) item; Keep allows
        only one level of nesting. `position` is the 0-based index among the new items'
        siblings (the top-level items, or the parent's subitems) where the first one
        goes: 0 = first. Omit it to add them last."""

        def fn(keep: gkeepapi.Keep):
            note = writable_list(keep, note_id)
            insert_items(note, items, position, parent_id)
            return note

        note = await call(fn, write=True, action=f"add_list_items {note_id}")
        return serialize(note)

    @mcp.tool
    async def move_list_item(note_id: str, item_id: str, position: int) -> dict[str, Any]:
        """Move one checklist item to a 0-based position among its siblings: the
        top-level items, or the subitems of its parent (0 = first; past the end = last).
        A top-level item moves together with its subitems. Ids come from get_note."""

        def fn(keep: gkeepapi.Keep):
            note = writable_list(keep, note_id)
            move_item(note, item_id, position)
            return note

        note = await call(fn, write=True, action=f"move_list_item {note_id}")
        return serialize(note)

    @mcp.tool
    async def reorder_list_items(note_id: str, item_ids: list[str]) -> dict[str, Any]:
        """Reorder a checklist. The items in `item_ids` go first in that order; their
        siblings not listed keep their relative order after them. All ids must share
        the same parent: reorder the top-level items (each keeps its subitems) and the
        subitems of a parent in separate calls. Ids come from get_note."""

        def fn(keep: gkeepapi.Keep):
            note = writable_list(keep, note_id)
            reorder_items(note, item_ids)
            return note

        note = await call(fn, write=True, action=f"reorder_list_items {note_id}")
        return serialize(note)

    @mcp.tool
    async def set_list_item_parent(
        note_id: str,
        item_id: str,
        parent_id: str | None = None,
    ) -> dict[str, Any]:
        """Nest a checklist item under another (top-level) item, placing it last among
        that item's subitems, or with parent_id null make it a top-level item again,
        right after its old parent and that parent's subitems. Keep allows only one
        level: the parent cannot be a subitem, and an item with subitems cannot be
        nested. Ids come from get_note."""

        def fn(keep: gkeepapi.Keep):
            note = writable_list(keep, note_id)
            set_parent(note, item_id, parent_id)
            return note

        note = await call(fn, write=True, action=f"set_list_item_parent {note_id}")
        return serialize(note)

    @mcp.tool
    async def set_list_item(
        note_id: str,
        item_id: str,
        checked: bool | None = None,
        text: str | None = None,
        delete: bool = False,
    ) -> dict[str, Any]:
        """Check/uncheck, rename or delete one checklist item (ids come from get_note)."""

        def fn(keep: gkeepapi.Keep):
            note = keep_client.get_note(keep, note_id)
            if not isinstance(note, gkeepapi.node.List):
                raise ToolError("Note is not a checklist")
            keep_client.check_writable(keep, note)
            item = next((i for i in note.items if i.id == item_id), None)
            if item is None:
                raise ToolError(f"List item not found: {item_id}")
            if delete:
                item.delete()
            else:
                if checked is not None:
                    item.checked = checked
                if text is not None:
                    item.text = text
            return note

        note = await call(fn, write=True, action=f"set_list_item {note_id}")
        return serialize(note)

    @mcp.tool
    async def share_note(
        note_id: str,
        add_emails: list[str] | None = None,
        remove_emails: list[str] | None = None,
        family_group: bool | None = None,
    ) -> dict[str, Any]:
        """Share a note or stop sharing it. `add_emails` / `remove_emails` are Google
        accounts; `family_group` true shares the note with the user's Google family group,
        false stops sharing it with the family group. Collaborators can read and edit the
        note. New invitations show as role 'pending' until Google confirms them."""

        def fn(keep: gkeepapi.Keep):
            note = keep_client.get_note(keep, note_id)
            keep_client.check_writable(keep, note)
            family_email = None
            if family_group is not None:
                family_email = family_group_email(keep.all(), keep_client.family_email)
            update_sharing(note, add_emails, remove_emails,
                           family=family_group, family_email=family_email)
            return note

        note = await call(fn, write=True, action=f"share_note {note_id}")
        return serialize(note)

    @mcp.tool
    async def trash_note(note_id: str) -> dict[str, Any]:
        """Move a note to the trash (recoverable from Google Keep for 7 days)."""

        def fn(keep: gkeepapi.Keep):
            note = keep_client.get_note(keep, note_id)
            keep_client.check_writable(keep, note)
            note.trash()
            return note

        note = await call(fn, write=True, action=f"trash_note {note_id}")
        return serialize(note, full=False)

    return (
        "Access to the user's Google Keep notes. Notes created through this server get the "
        f"'{keep_client.label_name}' label. Unless the server runs in unsafe mode, only notes "
        "with that label can be modified or trashed; every note can be read."
    )


def setup(mcp: FastMCP) -> str | None:
    """Module entry point: Keep is on when GOOGLE_EMAIL and GOOGLE_MASTER_TOKEN are set."""
    email = env("GOOGLE_EMAIL")
    master_token = env("GOOGLE_MASTER_TOKEN")
    if not (email and master_token):
        log.info("Google Keep not configured: Keep tools disabled")
        return None
    data_dir = Path(env("DATA_DIR", "/var/lib/google-extras-mcp"))
    data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    keep_client = KeepClient(
        email=email,
        master_token=master_token,
        state_file=data_dir / "keep_state.json",
        label=env("KEEP_LABEL", "keep-mcp"),
        unsafe=env_bool("UNSAFE_MODE"),
        family_email=env("KEEP_FAMILY_GROUP_EMAIL"),
    )
    if keep_client.unsafe:
        log.warning("UNSAFE_MODE enabled: every note can be modified or trashed")
    return register(mcp, keep_client)
