# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a queue line is refused for by the lines its brief declares itself by (OMN-26673).

A pr cell the brief's ``continues-pr=`` or ``second-lane-pr=`` does not match, a code line that creates a file and
carries no search verdict, and a code line whose site is a loose script.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import PurePosixPath

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.gone_pr import (
    second_lane_prs,
    unfenced,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_brief_lines import (
    CONTINUES_PR,
    SITE_LINE,
    ModelQueueBriefLinesRequest,
    ModelQueueBriefLinesResult,
)

_SEARCH_LINE = re.compile(r"^[ \t]*(?:[-*][ \t]*)*Search:(.*)$", re.MULTILINE)
_VERDICT = re.compile(r"\b(?:REUSE|COMPOSE|EXTEND|NEW)\b")
#: Words that name no part beside a verdict.
_NO_PART = frozenset({"verdict", "na", "n", "a", "nil", "none", "nothing", "tbd"})
_SCRIPT_SUFFIXES = frozenset({".py", ".sh", ".bash", ".zsh"})
#: Top-level directories whose files stand outside every package and node.
_SCRIPT_ROOTS = frozenset({"scripts", "bin", "tools"})


def is_loose_script(path: str) -> bool:
    """Whether a repository-relative path is a loose script: a script outside every package, node and test tree."""
    pure_path = PurePosixPath(path)
    parts = pure_path.parts
    at_root = len(parts) == 1
    under_script_root = len(parts) >= 2 and parts[0] in _SCRIPT_ROOTS
    if not at_root and not under_script_root:
        return False
    if pure_path.name == "conftest.py":
        return False
    if pure_path.suffix in _SCRIPT_SUFFIXES:
        return True
    if under_script_root and not pure_path.suffix:
        return True
    return False


def search_line_fault(search_lines: Sequence[str]) -> str:
    """Why the texts after each `Search:` of a brief do not give its search verdict; "" when they do."""
    if not search_lines:
        return "it carries no `Search:` line"
    if len(search_lines) > 1:
        return f"it carries {len(search_lines)} `Search:` lines, not one"
    text = search_lines[0]
    if not _VERDICT.search(text):
        return "its `Search:` line names no verdict"
    cleaned = _VERDICT.sub("", text)
    tokens = [token.lower() for token in re.findall(r"[A-Za-z0-9_]+", cleaned)]
    if not any(token not in _NO_PART for token in tokens):
        return "its `Search:` line names no part found"
    return ""


class HandlerQueueBriefLines:
    """Read the brief's declaring lines and refuse what they show; it reads nothing else and keeps nothing."""

    def handle(
        self, request: ModelQueueBriefLinesRequest
    ) -> ModelQueueBriefLinesResult:
        declared = unfenced(request.brief)
        refusals = [
            f"the brief declares continues-pr={named} but the pr cell is {request.pr}; fix: put {named} in the pr "
            "cell, so the runner writes the pr= cell of the CLAIM"
            for named in dict.fromkeys(CONTINUES_PR.findall(declared))
            if named != request.pr
        ]
        refusals.extend(
            f"the brief declares second-lane-pr={named} but the pr cell is {request.pr}; fix: put {named} in the pr "
            "cell, so the runner writes the pr= cell of the CLAIM, by which the next second lane of it is held"
            for named in second_lane_prs(declared)
            if named != request.pr
        )
        if not request.read_only:
            sites = list(SITE_LINE.finditer(request.own))
            if any(found["kind"] == "creates" for found in sites) and (
                fault := search_line_fault(_SEARCH_LINE.findall(request.own))
            ):
                refusals.append(
                    f"SEARCH-UNDECLARED: the line creates a file and {fault}; fix: search for an existing part, then "
                    "carry one line `Search: <parts found>; REUSE|COMPOSE|EXTEND|NEW`"
                )
            refusals.extend(
                f"LOOSE-SCRIPT: the site {path} is a loose script; fix: name the node that does the work, or the "
                "handler to add under it, as the site"
                for path in dict.fromkeys(found["path"] for found in sites)
                if is_loose_script(path)
            )
        return ModelQueueBriefLinesResult(refusals=tuple(refusals))


__all__ = ["HandlerQueueBriefLines", "is_loose_script", "search_line_fault"]
