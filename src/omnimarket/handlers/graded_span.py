# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""First-parse graded span location (OMN-27778).

One scan decides the exact graded span and refuses an ambiguous answer: a
duplicate key at any depth, or a conforming nested alternative inside a
conforming parent. The caller never re-scans an accepted object.
"""

from __future__ import annotations

import json
from collections.abc import Callable

from omnimarket.enums.enum_response_ambiguity_kind import EnumResponseAmbiguityKind
from omnimarket.models.model_response_ambiguity_error import ResponseAmbiguityError

_Entry = tuple[object, str, EnumResponseAmbiguityKind | None]


def _pairs_hook_factory(duplicates: list[str]) -> Callable[..., dict[str, object]]:
    def hook(pairs: list[tuple[str, object]]) -> dict[str, object]:
        seen: dict[str, object] = {}
        for key, value in pairs:
            if key in seen:
                duplicates.append(key)
            seen[key] = value
        return seen

    return hook


def parse_json_refusing_duplicate_keys(content: str) -> object:
    """``json.loads`` that refuses a duplicate key at any depth."""
    duplicates: list[str] = []
    value = json.loads(content, object_pairs_hook=_pairs_hook_factory(duplicates))
    if duplicates:
        raise ResponseAmbiguityError(
            EnumResponseAmbiguityKind.DUPLICATE_KEY, content, value
        )
    return value


def locate_graded_span(
    content: str, conforms_to: Callable[[object], bool]
) -> tuple[object, bool] | None:
    """Return ``(value, True)`` for the graded span, ``None`` if nothing parses.

    A conforming value claims its own span: a nested value inside it is an
    alternative to that value, never a replacement found by a second scan.
    The last conforming span wins, else the last span that parsed.
    """
    parsed: list[_Entry] = []
    conforming: list[_Entry] = []
    duplicates: list[str] = []
    decoder = json.JSONDecoder(object_pairs_hook=_pairs_hook_factory(duplicates))
    claimed_until = -1
    claimed: object = None
    nested_ambiguous: set[int] = set()
    for index, character in enumerate(content):
        if character not in "{[":
            continue
        duplicates.clear()
        try:
            candidate, end = decoder.raw_decode(content, index)
        except json.JSONDecodeError:
            continue
        conforms = conforms_to(candidate)
        if index < claimed_until:
            if conforms and candidate != claimed:
                nested_ambiguous.add(len(conforming) - 1)
            continue
        kind = EnumResponseAmbiguityKind.DUPLICATE_KEY if duplicates else None
        entry = (candidate, content[index:end], kind)
        parsed.append(entry)
        if conforms:
            conforming.append(entry)
            claimed_until = end
            claimed = candidate
    if not parsed:
        return None
    value, span, kind = conforming[-1] if conforming else parsed[-1]
    if conforming and kind is None and len(conforming) - 1 in nested_ambiguous:
        kind = EnumResponseAmbiguityKind.NESTED_ALTERNATIVE
    if kind is not None:
        raise ResponseAmbiguityError(kind, span, value)
    return value, True
