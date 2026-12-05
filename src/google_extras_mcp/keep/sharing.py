# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Marín Carreño

"""Note sharing (Keep collaborators), including the Google family group.

gkeepapi keeps, per note, a map email -> RoleValue (Owner / User) for current
collaborators, or ShareRequestValue (Add / Remove) for changes not yet
confirmed by the server.

The Keep API sends collaborators in ``roleInfo`` entries such as
``{"email": ..., "role": "W", "type": "GROUP", "auxiliary_type": "FAMILY"}``;
the family group is a collaborator with its own group address. gkeepapi 0.17
has two problems with this, patched here until fixed upstream:

* it drops ``type`` / ``auxiliary_type``, so a family group looks like a user;
* it dumps collaborators as ``collaborators`` but loads them from ``roleInfo``,
  so collaborators vanish after restoring a saved state (restore_role_info).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

import gkeepapi
from fastmcp.exceptions import ToolError

RoleValue = gkeepapi.node.RoleValue
ShareRequestValue = gkeepapi.node.ShareRequestValue
NodeCollaborators = gkeepapi.node.NodeCollaborators

FAMILY = "FAMILY"

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

_ROLE_NAMES = {
    RoleValue.Owner: "owner",
    RoleValue.User: "collaborator",
    ShareRequestValue.Add: "pending",
}

# Group addresses seen in roleInfo -> auxiliary_type (e.g. FAMILY). Group
# addresses are unique, so one registry serves every note.
_GROUPS: dict[str, str] = {}


# --------------------------------------------------------------------------
# gkeepapi patches
# --------------------------------------------------------------------------


def _install_patches() -> None:
    if getattr(NodeCollaborators, "_keep_mcp_patched", False):
        return
    original_load = NodeCollaborators.load
    original_save = NodeCollaborators.save

    def load(self, collaborators_raw: list, requests_raw: list) -> None:
        for entry in collaborators_raw or []:
            if isinstance(entry, dict) and entry.get("type") == "GROUP" and entry.get("email"):
                _GROUPS[entry["email"].lower()] = entry.get("auxiliary_type") or "NONE"
        original_load(self, collaborators_raw, requests_raw)

    def save(self, clean: bool = True) -> tuple[list, list]:
        collaborators, requests = original_save(self, clean)
        for entry in collaborators:
            aux = _GROUPS.get(entry.get("email", "").lower())
            if aux is not None:
                entry["type"] = "GROUP"
                entry["auxiliary_type"] = aux
        return collaborators, requests

    NodeCollaborators.load = load
    NodeCollaborators.save = save
    NodeCollaborators._keep_mcp_patched = True  # noqa: SLF001


_install_patches()


def restore_role_info(state: dict | None) -> None:
    """Make a gkeepapi state dump loadable with its collaborators (in place)."""
    if not state:
        return
    for node in state.get("nodes") or []:
        if isinstance(node, dict) and node.get("collaborators") and not node.get("roleInfo"):
            node["roleInfo"] = node["collaborators"]


# --------------------------------------------------------------------------
# Reading
# --------------------------------------------------------------------------


def _entries(note: Any) -> dict[str, Any]:
    # gkeepapi exposes only the emails (all()); the roles live in this dict.
    return note.collaborators._collaborators  # noqa: SLF001


def _kind(email: str) -> str:
    aux = _GROUPS.get(email.lower())
    if aux is None:
        return "user"
    return "family_group" if aux == FAMILY else "group"


def collaborators(note: Any) -> list[dict[str, str]]:
    """Current collaborators (and pending invitations), owner included."""
    return [
        {"email": email, "role": _ROLE_NAMES[role], "kind": _kind(email)}
        for email, role in _entries(note).items()
        if role in _ROLE_NAMES
    ]


def is_shared(note: Any) -> bool:
    """True when anyone besides the owner has (or is being given) access."""
    return any(c["role"] != "owner" for c in collaborators(note))


def is_shared_with_family(note: Any) -> bool:
    return any(c["kind"] == "family_group" and c["role"] != "owner" for c in collaborators(note))


def family_group_email(notes: Iterable[Any], configured: str | None = None) -> str | None:
    """The family group's address: the configured one, or one seen on a shared note."""
    if configured:
        return configured.strip().lower()
    for note in notes:
        for email in _entries(note):
            if _kind(email) == "family_group":
                return email.lower()
    return None


# --------------------------------------------------------------------------
# Changing
# --------------------------------------------------------------------------


def _normalize(email: str) -> str:
    value = email.strip().lower()
    if not _EMAIL.match(value):
        raise ToolError(f"Invalid email address: '{email}'")
    return value


def update_sharing(
    note: Any,
    add: list[str] | None = None,
    remove: list[str] | None = None,
    *,
    family: bool | None = None,
    family_email: str | None = None,
) -> None:
    """Share the note with `add`, stop sharing it with `remove`, and share it with the
    family group (family=True) or stop (family=False). Validates everything first."""
    add_emails = [_normalize(e) for e in add or []]
    remove_emails = [_normalize(e) for e in remove or []]
    if family is not None:
        if not family_email:
            raise ToolError(
                "The family group address is unknown: share one note with the family group "
                "from Google Keep once, or set KEEP_FAMILY_GROUP_EMAIL on the server."
            )
        family_email = _normalize(family_email)
        _GROUPS.setdefault(family_email, FAMILY)
        (add_emails if family else remove_emails).append(family_email)
    if not add_emails and not remove_emails:
        raise ToolError("Nothing to change: give add_emails, remove_emails or family_group")

    current = {e.lower(): (e, role) for e, role in _entries(note).items()}
    for email in remove_emails:
        entry = current.get(email)
        if entry is None or entry[1] == ShareRequestValue.Remove:
            raise ToolError(f"The note is not shared with {email}")
        if entry[1] == RoleValue.Owner:
            raise ToolError(f"{email} is the owner of the note and cannot be removed")

    for email in add_emails:
        if email in current and current[email][1] != ShareRequestValue.Remove:
            continue  # already shared
        if email in current:
            _entries(note).pop(current[email][0])  # undo a pending removal
        note.collaborators.add(email)
    for email in remove_emails:
        note.collaborators.remove(current[email][0])
