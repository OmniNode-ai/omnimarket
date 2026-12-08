# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One setting the contract declares settable through the store."""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from omnimarket.handlers.overlay_store.setting_paths import named_item
from omnimarket.models.overlay_store.model_overlay_store import OverlayId

_PLACEHOLDER = re.compile(r"^\{([a-z_]+)\}$")
# A path segment that addresses the item of a list by its ``name``, with the name left to the key: ``[name={name}]``.
_NAMED_ITEM_PLACEHOLDER = re.compile(r"^\[name=\{([a-z_]+)\}\]$")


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
    # True: node_overlay_store_load_effect lists this overlay and asserts it each hour, so a live record older than the contract's
    # max_live_age_s means the read missed the newest one. False: only a set writes it, so its record is as old as the last set and
    # the age bound does not apply (the store's revision check still refuses a write built on a replaced record). Every row of one
    # overlay id carries the same value.
    loader_asserted: bool = True

    @model_validator(mode="after")
    def _placeholders_agree(self) -> ModelSettableSetting:
        key_names = [
            m.group(1) for s in self.key.split(".") if (m := _PLACEHOLDER.match(s))
        ]
        path_names = [
            m.group(1)
            for s in self.path.split("/")
            if (m := _PLACEHOLDER.match(s) or _NAMED_ITEM_PLACEHOLDER.match(s))
        ]
        if key_names != path_names:
            raise ValueError(
                f"{self.key}: the key and the path name different placeholders"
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
            placeholder = _PLACEHOLDER.match(segment)
            named = _NAMED_ITEM_PLACEHOLDER.match(segment)
            if placeholder:
                segments.append(_escape(names[placeholder.group(1)]))
            elif named:
                segments.append(named_item(names[named.group(1)]))
            else:
                segments.append(segment)
        return "/".join(segments)


__all__ = ["ModelSettableSetting"]
