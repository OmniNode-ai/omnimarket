# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the ``write_guard_allowed_roots`` overlay document through (OMN-27798).

The document is the four root lists the approved-folder write guard (operator RULING 2026-12-10T14:20:16Z) admits a Write, Edit or NotebookEdit under: folders under the registry root, folders
beside it, folders under the home directory and absolute paths. A set is validated against the whole document, so a list
that is missing, an entry that is blank, a relative path that leaves its base, or an absolute path that is not absolute is
refused with nothing written. An entry that names its own base (``.``, ``/``) would admit the whole base and is refused.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, field_validator


def _entry_problem(entry: str, *, absolute: bool) -> str | None:
    if entry != entry.strip() or not entry:
        return "an entry is blank or has surrounding whitespace"
    parts = entry.split("/")
    if ".." in parts or "." in parts:
        return f"{entry!r} names a parent or the base itself"
    if absolute:
        return (
            None
            if entry.startswith("/") and entry != "/"
            else f"{entry!r} is not an absolute path below /"
        )
    return (
        f"{entry!r} is not relative to its base"
        if entry.startswith("/") or "" in parts
        else None
    )


class ModelWriteGuardAllowedRootsOverlay(BaseModel):
    """The ``write_guard_allowed_roots`` overlay document: four lists, none defaulted."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    registry_roots: tuple[str, ...]
    parent_roots: tuple[str, ...]
    home_roots: tuple[str, ...]
    absolute_roots: tuple[str, ...]

    @field_validator("registry_roots", "parent_roots", "home_roots")
    @classmethod
    def _relative(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for entry in value:
            problem = _entry_problem(entry, absolute=False)
            if problem:
                raise ValueError(problem)
        return value

    @field_validator("absolute_roots")
    @classmethod
    def _absolute(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for entry in value:
            problem = _entry_problem(entry, absolute=True)
            if problem:
                raise ValueError(problem)
        return value


__all__ = ["ModelWriteGuardAllowedRootsOverlay"]
