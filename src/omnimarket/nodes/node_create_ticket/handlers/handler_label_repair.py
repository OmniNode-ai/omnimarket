# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Plan repair of labels carried by more than one criterion line.

Pure text. A label whose copies say the same sentence may be reduced to one
line; a label whose copies differ is left for the owner, and a label that
cannot be reduced safely is held.
"""

from __future__ import annotations

import re

from omnimarket.models.model_ticket_io import CRITERION_LINE_RE
from omnimarket.nodes.node_create_ticket.models.model_label_repair import (
    ModelLabelRepairPlan,
    ModelLabelRepairRequest,
)
from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    doubled_labels,
    requirements_by_label,
)
from omnimarket.occ_contract_pin import canonical_ac_label, criterion_hash, item_text

_FALSIFIER_CLAUSE_RE = re.compile(
    r"(?:--|\u2014|\u2013|[.;])\s*falsifier\s*:", re.IGNORECASE
)
_FALSIFIER_RE = re.compile(r"falsifier\s*:", re.IGNORECASE)
_LEADING_LABEL_RE = re.compile(r"^\s*[A-Za-z]+\d+[A-Za-z]?\s*[:.\-\u2013\u2014]*\s*")
_HEADING_RE = re.compile(r"^\s*#{1,6}\s")
_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+]\s|\d+[.)]\s)")
_TICKED_RE = re.compile(r"^\s*[-*] \[[xX]\]")


class HandlerLabelRepair:
    """Plan repair of labels carried by more than one criterion line."""

    @staticmethod
    def _clean(text: str) -> str:
        cleaned = text.replace("**", "").replace("`", "")
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        return cleaned.rstrip(".;").strip()

    @staticmethod
    def _sentence(text: str) -> str:
        """The criterion sentence, without its label or falsifier clause."""
        cleaned = text.replace("**", "").replace("`", "")
        cleaned = _LEADING_LABEL_RE.sub("", cleaned, count=1)
        cut = _FALSIFIER_CLAUSE_RE.search(cleaned)
        if cut:
            cleaned = cleaned[: cut.start()]
        cleaned = HandlerLabelRepair._clean(cleaned)
        # A capital on the first word is how the sentence was typed, not what it asks.
        return cleaned[:1].lower() + cleaned[1:]

    @staticmethod
    def _falsifier(text: str) -> str:
        """The falsifier clause text, normalised, or ``""`` when there is none."""
        match = _FALSIFIER_RE.search(text)
        if not match:
            return ""
        return HandlerLabelRepair._clean(text[match.end() :])

    @staticmethod
    def _indent(line: str) -> int:
        return len(line) - len(line.lstrip())

    @staticmethod
    def _is_continuation(next_line: str, criterion_line: str) -> bool:
        if not next_line.strip():
            return False
        if HandlerLabelRepair._indent(next_line) > HandlerLabelRepair._indent(
            criterion_line
        ):
            return True
        if _HEADING_RE.match(next_line) or _LIST_ITEM_RE.match(next_line):
            return False
        if CRITERION_LINE_RE.match(next_line):
            return False
        return True

    @staticmethod
    def _label_of_line(line: str) -> str:
        text = item_text(line)
        if text:
            label = canonical_ac_label(text)
            if label:
                return label
        match = CRITERION_LINE_RE.match(line)
        return match.group("label") if match else ""

    @staticmethod
    def _restated_line(
        lines: list[str], label: str, checkbox_index: int, pinned_hashes: frozenset[str]
    ) -> str | None:
        """The checkbox line rewritten to the text of its plain-line restatement, or None.

        A plain line cannot be named by ``remove_criterion``, and dropping the checkbox
        would take the criterion out of the first section. So the checkbox takes the
        restated text, and every copy of the label then carries one text.
        """
        old = lines[checkbox_index]
        if _TICKED_RE.match(old) or criterion_hash(item_text(old)) in pinned_hashes:
            return None
        copies: list[str] = []
        for index, line in enumerate(lines):
            if index == checkbox_index or canonical_ac_label(item_text(line)) != label:
                continue
            following = lines[index + 1] if index + 1 < len(lines) else ""
            wraps = bool(following.strip()) and not (
                canonical_ac_label(item_text(following))
                or _HEADING_RE.match(following)
                or _LIST_ITEM_RE.match(following)
            )
            if wraps:
                return None
            copies.append(line.strip())
        if not copies:
            return None
        if HandlerLabelRepair._falsifier(
            item_text(old)
        ) and not HandlerLabelRepair._falsifier(copies[-1]):
            return None
        new = old[: old.index("]") + 2] + copies[-1]
        return new if CRITERION_LINE_RE.match(new) else None

    def handle(self, request: ModelLabelRepairRequest) -> ModelLabelRepairPlan:
        """The lines to remove or replace through the ticket node, and the labels to leave.

        ``pinned_hashes`` are the criterion hashes a ticket's contracts bind; a
        pinned line is never removed.
        """
        description = request.description
        pinned_hashes = request.pinned_hashes
        lines = description.split("\n")
        requirements = requirements_by_label(description)
        checkbox: list[tuple[int, str, str]] = []
        for index, line in enumerate(lines):
            if CRITERION_LINE_RE.match(line):
                label = HandlerLabelRepair._label_of_line(line)
                if label:
                    checkbox.append((index, line, label))
        order: list[str] = []
        for line in lines:
            label = HandlerLabelRepair._label_of_line(line)
            if label and label not in order:
                order.append(label)
        for label in requirements:
            if label not in order:
                order.append(label)
        by_label: dict[str, list[tuple[int, str]]] = {}
        for index, line, label in checkbox:
            by_label.setdefault(label, []).append((index, line))
        remove: list[str] = []
        replace: list[tuple[str, str]] = []
        differing: list[str] = []
        held: list[str] = []
        falsifier_differs: list[str] = []
        for label in order:
            entries = by_label.get(label, [])
            req_texts = requirements.get(label, [])
            if len(entries) < 2 and len(req_texts) < 2:
                continue
            all_texts = [*req_texts, *(item_text(line) for _, line in entries)]
            if len({HandlerLabelRepair._sentence(text) for text in all_texts}) != 1:
                differing.append(label)
                continue
            if len(entries) == 1 and not HandlerLabelRepair._is_continuation(
                lines[entries[0][0] + 1] if entries[0][0] + 1 < len(lines) else "",
                entries[0][1],
            ):
                index, old = entries[0]
                new = HandlerLabelRepair._restated_line(
                    lines, label, index, pinned_hashes
                )
                if new is not None and label not in doubled_labels(
                    "\n".join([*lines[:index], new, *lines[index + 1 :]])
                ):
                    replace.append((old, new))
                    if HandlerLabelRepair._falsifier(
                        item_text(old)
                    ) != HandlerLabelRepair._falsifier(item_text(new)):
                        falsifier_differs.append(label)
                    continue
            if len(entries) < 2:
                held.append(label)
                continue
            if any(
                index + 1 < len(lines)
                and HandlerLabelRepair._is_continuation(lines[index + 1], line)
                for index, line in entries
            ):
                held.append(label)
                continue
            hashes = [criterion_hash(item_text(line)) for _, line in entries]
            pinned = [
                entry
                for entry, h in zip(entries, hashes, strict=True)
                if h in pinned_hashes
            ]
            if len({criterion_hash(item_text(line)) for _, line in pinned}) >= 2:
                held.append(label)
                continue
            if pinned:
                keep = pinned[-1]
                ticked = any(_TICKED_RE.match(line) for _, line in entries)
                if ticked and not _TICKED_RE.match(keep[1]):
                    held.append(label)
                    continue
            else:

                def _rank(entry: tuple[int, str]) -> tuple[bool, bool]:
                    return (
                        bool(_TICKED_RE.match(entry[1])),
                        bool(HandlerLabelRepair._falsifier(item_text(entry[1]))),
                    )

                best = max(_rank(entry) for entry in entries)
                keep = max(
                    (entry for entry in entries if _rank(entry) == best),
                    key=lambda e: e[0],
                )
            kept_text = item_text(keep[1])
            kept_falsifier = HandlerLabelRepair._falsifier(kept_text)
            removed = [line for index, line in entries if index != keep[0]]
            dropped = {index for index, _ in entries if index != keep[0]}
            left = "\n".join(line for i, line in enumerate(lines) if i not in dropped)
            if label in doubled_labels(left):
                held.append(label)
                continue
            remove.extend(removed)
            if any(
                HandlerLabelRepair._falsifier(item_text(line))
                and HandlerLabelRepair._falsifier(item_text(line)) != kept_falsifier
                for line in removed
            ):
                falsifier_differs.append(label)
        return ModelLabelRepairPlan(
            remove=tuple(remove),
            replace=tuple(replace),
            differing=tuple(differing),
            held=tuple(held),
            falsifier_differs=tuple(falsifier_differs),
        )
