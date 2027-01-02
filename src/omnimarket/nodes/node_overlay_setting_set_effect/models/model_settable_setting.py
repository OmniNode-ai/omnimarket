# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One setting the contract declares settable through the store."""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from omnimarket.models.overlay_store.model_overlay_store import OverlayId

_PLACEHOLDER = re.compile(r"^\{([a-z_]+)\}$")
# A path segment that addresses a list item by its identifier may carry the placeholder inside the brackets:
# ``[backend_id={backend}]`` stands for the backend the key names.
_ITEM_PLACEHOLDER = re.compile(r"^\[(name|backend_id|id|check_id)=\{([a-z_]+)\}\]$")


def _placeholder_name(segment: str) -> str | None:
    """The placeholder a path segment carries, whole or inside a list item's brackets, or None."""
    for pattern, group in ((_PLACEHOLDER, 1), (_ITEM_PLACEHOLDER, 2)):
        match = pattern.match(segment)
        if match is not None:
            return match.group(group)
    return None


def _escape(name: str) -> str:
    return name.replace("~", "~0").replace("/", "~1")


class ModelSettableSetting(BaseModel):
    """``key`` is what an operator names (dotted, a whole segment may be a ``{name}`` placeholder that stands for any one
    name, such as a lane), ``path`` is where it sits in the document (the refresh's setting path, ``/``-joined, with the
    same placeholders; a segment ``[name={name}]`` addresses the row of a list by its ``name``), and ``document_model`` is the model the whole overlay must still satisfy once the value is set."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    overlay_id: OverlayId
    key: str = Field(min_length=1)
    path: str = Field(min_length=1)
    document_model: str = Field(min_length=1)
    # The document a first record starts from when the store holds none of this overlay. Absent: the overlay's first
    # record is not created through the store and a set on an empty store is refused.
    first_document: dict[str, JsonValue] | None = None
    # True: the value is the whole document (a mapping), not one key of it; each top-level key is marked as set.
    whole_document: bool = False
    # True: the row only begins a record. With one there the set is refused, because a whole write drops every entry it does
    # not name; the overlay's key rows edit it. Absent is what the setter's live read answers with no record at all.
    begins_record: bool = False
    # OMN-20636: the record is a generated copy of a source file. These keys of the file, unchanged, and the hash of the
    # file's bytes under ``source_digest_key`` are the whole document; a typed value is refused.
    source_file_keys: tuple[str, ...] = ()
    source_digest_key: str | None = None
    # True: node_overlay_store_load_effect lists this overlay and asserts it each hour, so a live record older than the contract's
    # max_live_age_s means the read missed the newest one. False: only a set writes it, so its record is as old as the last set and
    # the age bound does not apply (the store's revision check still refuses a write built on a replaced record). Every row of one
    # overlay id carries the same value.
    loader_asserted: bool = True
    # OMN-28968: the value is an entry with its own revision. A set carries the held entry's value of this key plus one
    # (1 for a new entry), so a writer that read an older entry is refused even after the document is read again; the
    # entry is never removed. ``entry_history_key`` names a list in the entry that a set may only append to.
    entry_revision_key: str | None = None
    entry_history_key: str | None = None

    @model_validator(mode="after")
    def _placeholders_agree(self) -> ModelSettableSetting:
        key_names = [
            m.group(1) for s in self.key.split(".") if (m := _PLACEHOLDER.match(s))
        ]
        path_names = [
            _placeholder_name(s)
            for s in self.path.split("/")
            if _placeholder_name(s) is not None
        ]
        if key_names != path_names:
            raise ValueError(
                f"{self.key}: the key and the path name different placeholders"
            )
        return self

    @model_validator(mode="after")
    def _source_declaration_is_whole(self) -> ModelSettableSetting:
        declared = bool(self.source_file_keys)
        if declared != (self.source_digest_key is not None) or (
            declared and not self.whole_document
        ):
            raise ValueError(
                f"{self.key}: source_file_keys and source_digest_key go together, on a whole_document setting"
            )
        return self

    def resolve(self, key: str) -> str | None:
        """The setting path ``key`` names under this declaration, or ``None`` when the key is not of this declaration."""
        declared = self.key.split(".")
        given = key.split(".")
        if len(declared) != len(given) or any(not part for part in given):
            return None
        names: dict[str, str] = {}
        for want, got in zip(declared, given, strict=True):
            placeholder = _PLACEHOLDER.match(want)
            if placeholder is not None:
                names[placeholder.group(1)] = got
            elif want != got:
                return None
        segments: list[str] = []
        for segment in self.path.split("/"):
            name = _placeholder_name(segment)
            if name is None:
                segments.append(segment)
            elif _PLACEHOLDER.match(segment):
                segments.append(_escape(names[name]))
            else:
                item = _ITEM_PLACEHOLDER.match(segment)
                assert item is not None
                segments.append(f"[{item.group(1)}={_escape(names[name])}]")
        return "/".join(segments)


__all__ = ["ModelSettableSetting"]
