# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one `rsd-job:` line of a job order, read before placement.

A code job names a repository or a `fix-site:` or `creates:` line, alone or as a list item. It carries one line outside fences and quotes::

    rsd-job: kind=<kind> ticket=OMN-<n> contract=<value> decision=<value> checks=<value>
    rsd-job: none why=<words>
    rsd-job: kind=live-fault ticket=OMN-<n> why=<words>
    rsd-job: kind=reading ticket=OMN-<n> why=<words>

A `reading` changes no code: a reader's or an analysis order. It may name the code file it judges; `none` may not.
"""

from __future__ import annotations

import re

from ..models.model_rsd_job_line import ModelRsdJobLineRequest, ModelRsdJobLineResult

KINDS: tuple[str, ...] = (
    "decision",
    "frame",
    "wiring",
    "effect",
    "repair",
    "test",
    "live-fault",
    "reading",
)
CODE_EXTENSIONS: tuple[str, ...] = (".py", ".ts", ".tsx", ".js", ".sh")
#: The place inside a file that may follow its name, as in `x.py:12` or `x.py:12-20`.
PLACE_RE = re.compile(r"(?::[0-9]+(?:-[0-9]+)?)+$")
TICKET_RE = re.compile(r"^OMN-[0-9]+$")
#: A site line as the order check reads it: alone on its line or as a list item.
SITE_RE = re.compile(r"[ \t]*(?:[-*][ \t]+)?(?:fix-site|creates):", re.IGNORECASE)
EXAMPLE = "rsd-job: kind=decision ticket=OMN-123 contract=contracts/OMN-123.yaml decision=decide checks=pytest"


class HandlerRsdJobLine:
    """Whether the order of a code job carries exactly one complete `rsd-job:` line, and the named reason when not."""

    @staticmethod
    def _is_placeholder(value: str) -> bool:
        stripped = value.strip()
        return (
            len(stripped) >= 2 and stripped.startswith("<") and stripped.endswith(">")
        )

    @staticmethod
    def _is_blank_or_placeholder(value: str | None) -> bool:
        return (
            value is None
            or value.strip() == ""
            or HandlerRsdJobLine._is_placeholder(value)
        )

    @staticmethod
    def _detail(text: str) -> str:
        cleaned = " ".join(text.split())
        return cleaned[:200] if cleaned else "refused"

    @staticmethod
    def _visible_lines(text: str) -> list[str]:
        visible: list[str] = []
        in_fence = False
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("```") or stripped.startswith("~~~"):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            visible.append(line)
        return visible

    @staticmethod
    def _parse_cells(rest: str) -> tuple[dict[str, str], bool]:
        cells: dict[str, str] = {}
        duplicate = False
        tokens = rest.split()
        index = 0
        while index < len(tokens):
            token = tokens[index]
            if "=" not in token:
                index += 1
                continue
            name, _, value = token.partition("=")
            key = name.strip().lower()
            if not key:
                index += 1
                continue
            if key in cells:
                duplicate = True
            if key == "why":
                # why= takes all words to the end of the line.
                start = rest.find("why=")
                if start == -1:
                    start = rest.find("why =")
                if start != -1:
                    eq = rest.find("=", start)
                    value = rest[eq + 1 :].strip() if eq != -1 else ""
                cells[key] = value
                break
            cells[key] = value
            index += 1
        return cells, duplicate

    @staticmethod
    def _kind_from_line(line: str) -> str:
        rest = line.strip()[len("rsd-job:") :]
        cells, _ = HandlerRsdJobLine._parse_cells(rest)
        return cells.get("kind", "")

    @staticmethod
    def _has_code_file(visible: list[str]) -> bool:
        for line in visible:
            if SITE_RE.match(line):
                for token in line.split():
                    cleaned = token.strip(".,;:'\"()[]`")
                    if PLACE_RE.sub("", cleaned).lower().endswith(CODE_EXTENSIONS):
                        return True
        return False

    def handle(self, request: ModelRsdJobLineRequest) -> ModelRsdJobLineResult:
        visible = HandlerRsdJobLine._visible_lines(request.text)
        counting: list[str] = []
        site_lines: list[str] = []
        for line in visible:
            if line.strip().lower().startswith("rsd-job:"):
                counting.append(line)
            elif SITE_RE.match(line):
                site_lines.append(line)
        is_code_job = bool(request.repo and request.repo.strip()) or bool(site_lines)
        if not is_code_job and not counting:
            return ModelRsdJobLineResult(
                applies=False, kind="", reason="", detail="no repository is named"
            )
        if is_code_job and not counting:
            return ModelRsdJobLineResult(
                applies=True,
                kind="",
                reason="rsd-job-missing",
                detail=HandlerRsdJobLine._detail(f"add a line: {EXAMPLE}"),
            )
        if len(counting) > 1:
            return ModelRsdJobLineResult(
                applies=True,
                kind=HandlerRsdJobLine._kind_from_line(counting[0]),
                reason="rsd-job-twice",
                detail=HandlerRsdJobLine._detail("only one rsd-job: line is allowed"),
            )
        line = counting[0]
        rest = line.strip()[len("rsd-job:") :].strip()
        words = rest.split()
        if words and words[0].lower() == "none":
            cells, _ = HandlerRsdJobLine._parse_cells(rest)
            why = cells.get("why")
            if HandlerRsdJobLine._is_blank_or_placeholder(why):
                return ModelRsdJobLineResult(
                    applies=True,
                    kind="none",
                    reason="rsd-job-none-without-reason",
                    detail=HandlerRsdJobLine._detail(
                        "rsd-job: none needs a why= reason"
                    ),
                )
            if HandlerRsdJobLine._has_code_file(visible):
                return ModelRsdJobLineResult(
                    applies=True,
                    kind="none",
                    reason="rsd-job-none-but-code",
                    detail=HandlerRsdJobLine._detail(
                        "rsd-job: none cannot name a code file; an order that only reads it says kind=reading ticket=OMN-<n> why=<words>"
                    ),
                )
            return ModelRsdJobLineResult(
                applies=True,
                kind="none",
                reason="",
                detail=HandlerRsdJobLine._detail("rsd-job: none accepted"),
            )
        cells, duplicate = HandlerRsdJobLine._parse_cells(rest)
        kind = cells.get("kind", "")
        if duplicate:
            return ModelRsdJobLineResult(
                applies=True,
                kind=kind,
                reason="rsd-job-cell-twice",
                detail=HandlerRsdJobLine._detail(
                    "a cell name appears twice on the rsd-job: line"
                ),
            )
        if not kind or kind.lower() not in KINDS:
            return ModelRsdJobLineResult(
                applies=True,
                kind=kind,
                reason="rsd-job-kind",
                detail=HandlerRsdJobLine._detail(
                    "kind must be one of: " + ", ".join(KINDS)
                ),
            )
        ticket = cells.get("ticket", "")
        if not ticket or not TICKET_RE.match(ticket):
            return ModelRsdJobLineResult(
                applies=True,
                kind=kind,
                reason="rsd-job-ticket",
                detail=HandlerRsdJobLine._detail(
                    "ticket must be OMN- followed by digits"
                ),
            )
        if request.ticket and request.ticket != ticket:
            return ModelRsdJobLineResult(
                applies=True,
                kind=kind,
                reason="rsd-job-ticket-differs",
                detail=HandlerRsdJobLine._detail(
                    "the rsd-job: ticket differs from the request ticket"
                ),
            )
        if kind.lower() in ("live-fault", "reading"):
            if HandlerRsdJobLine._is_blank_or_placeholder(cells.get("why")):
                return ModelRsdJobLineResult(
                    applies=True,
                    kind=kind,
                    reason=f"rsd-job-{kind.lower()}-without-reason",
                    detail=HandlerRsdJobLine._detail(
                        f"{kind.lower()} needs a why= reason"
                    ),
                )
            return ModelRsdJobLineResult(
                applies=True,
                kind=kind,
                reason="",
                detail=HandlerRsdJobLine._detail(f"{kind.lower()} accepted"),
                live_fault=kind.lower() == "live-fault",
            )
        missing: list[str] = []
        for name in ("contract", "decision", "checks"):
            value = cells.get(name)
            if HandlerRsdJobLine._is_blank_or_placeholder(value):
                missing.append(name)
            elif (value or "").strip().lower() == "none":
                allowed = (
                    name == "contract" and kind.lower() in ("test", "repair")
                ) or (name == "decision" and kind.lower() != "decision")
                if not allowed:
                    missing.append(name)
        if missing:
            return ModelRsdJobLineResult(
                applies=True,
                kind=kind,
                reason="rsd-job-cell-missing",
                detail=HandlerRsdJobLine._detail(
                    "missing cells: " + ", ".join(missing)
                ),
            )
        return ModelRsdJobLineResult(
            applies=True,
            kind=kind,
            reason="",
            detail=HandlerRsdJobLine._detail("rsd-job: line accepted"),
        )
