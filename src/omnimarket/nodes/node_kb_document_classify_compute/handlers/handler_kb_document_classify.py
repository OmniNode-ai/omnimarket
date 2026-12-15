# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Classify knowledge base documents and decide the hygiene refresh pull request.

A document is RETIRED when its front matter says `status: retired`. Otherwise
every line naming a retired name (case-insensitive) outside a History section is
a current reference; one or more makes the document OUTDATED, none makes it
CURRENT. The refresh opens its pull request unless a pull request is genuinely
open on the automation branch: an old branch whose pull request is closed does
not stop it. Pure: no I/O.
"""

from __future__ import annotations

import re

from omnimarket.nodes.node_kb_document_classify_compute.models import (
    EnumKbDocumentVerdict,
    EnumKbRefreshDecision,
    ModelKbDocument,
    ModelKbDocumentClassification,
    ModelKbDocumentClassifyRequest,
    ModelKbDocumentClassifyResult,
)

_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_HISTORY = re.compile(r"\bhistory\b", re.IGNORECASE)
_FENCE = re.compile(r"^\s*(```|~~~)")
_STATUS_RETIRED = re.compile(r"^status:\s*retired\s*$", re.IGNORECASE)


def _is_retired(text: str) -> bool:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return False
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if _STATUS_RETIRED.match(line.strip()):
            return True
    return False


def _body_after_front_matter(text: str) -> list[str]:
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        for index in range(1, len(lines)):
            if lines[index].strip() == "---":
                return lines[index + 1 :]
    return lines


def _count_current_references(text: str, retired_names: tuple[str, ...]) -> int:
    names = tuple(n.lower() for n in retired_names if n)
    history_level: int | None = None
    in_fence = False
    count = 0
    for line in _body_after_front_matter(text):
        if _FENCE.match(line):
            in_fence = not in_fence
        heading = None if in_fence else _HEADING.match(line)
        if heading:
            level = len(heading.group(1))
            if history_level is not None and level <= history_level:
                history_level = None
            if history_level is None and _HISTORY.search(heading.group(2)):
                history_level = level
                continue
        if history_level is None and any(n in line.lower() for n in names):
            count += 1
    return count


def _classify(
    document: ModelKbDocument, retired_names: tuple[str, ...]
) -> ModelKbDocumentClassification:
    if _is_retired(document.text):
        return ModelKbDocumentClassification(
            path=document.path,
            verdict=EnumKbDocumentVerdict.RETIRED,
            current_reference_count=0,
        )
    count = _count_current_references(document.text, retired_names)
    return ModelKbDocumentClassification(
        path=document.path,
        verdict=EnumKbDocumentVerdict.OUTDATED
        if count
        else EnumKbDocumentVerdict.CURRENT,
        current_reference_count=count,
    )


class HandlerKbDocumentClassify:
    def handle(
        self, request: ModelKbDocumentClassifyRequest
    ) -> ModelKbDocumentClassifyResult:
        classifications = tuple(
            _classify(d, request.retired_names) for d in request.documents
        )
        total = sum(c.current_reference_count for c in classifications)
        decision = (
            EnumKbRefreshDecision.ALREADY_OPEN
            if request.refresh.open_pr_numbers
            else EnumKbRefreshDecision.OPEN_PR
        )
        counts = dict.fromkeys(EnumKbDocumentVerdict, 0)
        for c in classifications:
            counts[c.verdict] += 1
        body = "\n".join(
            [
                "Knowledge base hygiene refresh.",
                "",
                f"Documents: {len(classifications)} "
                f"(current {counts[EnumKbDocumentVerdict.CURRENT]}, "
                f"outdated {counts[EnumKbDocumentVerdict.OUTDATED]}, "
                f"retired {counts[EnumKbDocumentVerdict.RETIRED]})",
                f"Current references to retired names outside History: {total}",
                "",
            ]
        )
        return ModelKbDocumentClassifyResult(
            classifications=classifications,
            current_reference_count=total,
            refresh_decision=decision,
            pr_body=body,
        )
