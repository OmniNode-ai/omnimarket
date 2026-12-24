# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The section of a review prompt that says who calls what a diff changes (OMN-21054).

Pure: the diff and the code graph reading are both data the caller passes in.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import NamedTuple

from omnimarket.models.model_enola_graph_result import (
    ModelEnolaCallers,
    ModelEnolaGraphResult,
)
from omnimarket.nodes.node_review_prompt_builder_compute.models.model_caller_listing_limits import (
    ModelCallerListingLimits,
)

_HEADING = "## Callers outside this diff\n\n"
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@ ?(.*)$")
_DEFINITION = re.compile(r"^\s*(?:async\s+def|def|class)\s+([A-Za-z_]\w*)")
_ASSIGNMENT = re.compile(r"^([A-Za-z_]\w*)\s*(?::[^=]+)?=(?!=)")


class _Changed(NamedTuple):
    """One added or removed line, and the name its text puts it under."""

    path: str
    old_line: int
    new_line: int
    removed: bool
    name: str


class _Diff(NamedTuple):
    changed: list[_Changed]
    old: dict[str, list[range]]
    new: dict[str, list[range]]


def _read_diff(diff: str) -> _Diff:
    """Changed lines and the line ranges each hunk shows, for Python files."""
    found = _Diff([], {}, {})
    old_path = path = ""
    old_left = new_left = old_line = new_line = 0
    scope: list[tuple[int, str]] = []
    for line in diff.splitlines():
        if old_left <= 0 and new_left <= 0:
            hunk = _HUNK.match(line)
            if line.startswith("--- "):
                old_path = line[4:].split("\t")[0].removeprefix("a/")
            elif line.startswith("+++ "):
                path = line[4:].split("\t")[0].removeprefix("b/")
                path = old_path if path == "/dev/null" else path
            elif hunk and path.endswith(".py"):
                old_line, new_line = int(hunk[1]), int(hunk[3])
                old_left = int(hunk[2] if hunk[2] is not None else 1)
                new_left = int(hunk[4] if hunk[4] is not None else 1)
                found.old.setdefault(path, []).append(
                    range(old_line, old_line + old_left)
                )
                found.new.setdefault(path, []).append(
                    range(new_line, new_line + new_left)
                )
                header = _DEFINITION.match(hunk[5])
                scope = [(0, header[1])] if header else []
            continue
        mark, body = line[:1], line[1:]
        if mark == "\\":
            continue
        text = body.strip()
        name = ""
        if text and not text.startswith(("#", "@")):
            indent = len(body) - len(body.lstrip())
            # A closing bracket of a signature belongs to the definition above it.
            indent += text.startswith(")")
            while scope and scope[-1][0] >= indent:
                scope.pop()
            definition = _DEFINITION.match(body)
            if definition:
                scope.append((indent, definition[1]))
            assigned = _ASSIGNMENT.match(body)
            name = scope[-1][1] if scope else assigned[1] if assigned else ""
        if mark in {"+", "-"} and text and not text.startswith("#"):
            found.changed.append(_Changed(path, old_line, new_line, mark == "-", name))
        if mark != "+":
            old_line, old_left = old_line + 1, old_left - 1
        if mark != "-":
            new_line, new_left = new_line + 1, new_left - 1
    return found


def _names(
    diff: _Diff, entries: tuple[ModelEnolaCallers, ...]
) -> Iterator[tuple[str, str, ModelEnolaCallers | None]]:
    """Each changed name once: its entry in the reading, or None when it has none."""
    seen: set[tuple[str, str]] = set()
    for change in diff.changed:
        covering = [
            e
            for e in entries
            if e.path == change.path
            # A removed name is numbered as at the base, the others as at the head.
            and (e.change != "removed" or change.removed)
            and e.line
            <= (change.old_line if e.change == "removed" else change.new_line)
            <= e.end_line
        ]
        if covering:
            matched = [min(covering, key=lambda e: e.end_line - e.line)]
        else:
            matched = [
                e
                for e in entries
                if e.path == change.path and e.symbol.rsplit(".", 1)[-1] == change.name
            ]
        if not matched and change.name and (change.path, change.name) not in seen:
            seen.add((change.path, change.name))
            yield change.name, change.path, None
        for entry in matched:
            if (entry.path, entry.symbol) not in seen:
                seen.add((entry.path, entry.symbol))
                yield entry.symbol, entry.path, entry


def _listing(
    name: str,
    path: str,
    entry: ModelEnolaCallers | None,
    diff: _Diff,
    limits: ModelCallerListingLimits,
) -> list[str]:
    if entry is None:
        return [f"- `{name}` ({path}): unknown, the reading has no entry for this name"]
    shown = diff.old if entry.change == "removed" else diff.new
    outside = [
        site
        for site in entry.sites
        if not any(site.line in lines for lines in shown.get(site.path, ()))
    ]
    uncarried = max(0, entry.total - len(entry.sites))
    head = f"- `{name}` ({path}, {entry.change})"
    if not outside and not uncarried:
        return [f"{head}: the reading shows no caller outside the diff"]
    lines = [f"{head}: {len(outside)} listed by the reading outside the diff"]
    lines += [
        f"  - {s.path}:{s.line} in {s.caller}{' (test)' if s.is_test else ''}"
        for s in outside[: limits.max_callers_per_name]
    ]
    if len(outside) > limits.max_callers_per_name:
        cut = len(outside) - limits.max_callers_per_name
        lines.append(f"  - {cut} more not shown here")
    if uncarried:
        lines.append(f"  - {uncarried} more call sites were cut from the reading")
    return lines


def callers_section(
    diff_text: str,
    reading: ModelEnolaGraphResult | None,
    limits: ModelCallerListingLimits,
) -> str:
    """The prompt section; it says so when there is no reading to list from."""
    missing = ""
    if reading is None:
        missing = "no code graph reading was passed in"
    elif reading.status != "completed":
        missing = f"the code graph reading {reading.status}: {reading.reason}"
    elif reading.base_sha is None:
        missing = "the code graph reading had no base commit, so it lists no callers"
    if reading is None or reading.base_sha is None or missing:
        return (
            f"{_HEADING}No reading is available ({missing}). Callers of the changed "
            "names are not listed; do not take that to mean there are none."
        )
    diff = _read_diff(diff_text)
    names = list(_names(diff, reading.callers))
    lines = [
        f"Enola code graph reading of {reading.repo} at {reading.sha[:12]} against "
        f"{reading.base_sha[:12]}. The graph can miss callers. Use this list to judge "
        "whether a change in the diff breaks a caller.",
        "",
    ]
    if not names:
        lines.append("No changed Python name was found in the diff.")
    for name, path, entry in names[: limits.max_names]:
        lines += _listing(name, path, entry, diff, limits)
    if len(names) > limits.max_names:
        lines.append(f"- {len(names) - limits.max_names} more changed names not listed")
    return _HEADING + "\n".join(lines)


__all__: list[str] = ["callers_section"]
