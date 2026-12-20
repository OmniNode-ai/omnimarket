# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Accepted criterion labels shared by the closeout and sprint decisions."""

from __future__ import annotations

import re
from collections.abc import Mapping

_BINDING_LABEL = re.compile(r"(AC|DOD)[-_ .]?(\d+)([a-zA-Z]?)", re.IGNORECASE)


def binding_label(raw: object) -> str:
    if not isinstance(raw, str):
        return ""
    match = _BINDING_LABEL.fullmatch(raw.strip())
    return (
        f"{match.group(1).upper()}{int(match.group(2))}{match.group(3)}"
        if match
        else ""
    )


def accepted_bindings(check: Mapping[str, object]) -> tuple[str, ...]:
    """A draft or an unreadable proposal list provides no independent approval."""
    evidence = check.get("evidence_id")
    binds = check.get("binds_ac")
    drafts = check.get("draft_binds_ac", [])
    if not isinstance(evidence, str) or not evidence.strip():
        return ()
    if not isinstance(binds, list) or not isinstance(drafts, list):
        return ()
    proposed = {binding_label(item) for item in drafts}
    if "" in proposed:
        return ()
    return tuple(
        label
        for raw in binds
        if (label := binding_label(raw)) and label not in proposed
    )
