# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_lane_declaration_line_compute."""

from __future__ import annotations

from omnimarket.enums.enum_declaration_reading import EnumDeclarationReading
from omnimarket.models.model_declaration_line import (
    ModelDeclarationAnswer,
    ModelLaneDeclarationLineComputeRequest,
    ModelLaneDeclarationLineComputeResult,
)


class HandlerLaneDeclarationLineCompute:
    """Handler of the node."""

    def handle(
        self,
        request: ModelLaneDeclarationLineComputeRequest,
    ) -> ModelLaneDeclarationLineComputeResult:
        read_declaration_value = read_declaration(
            line=request.line,
            markers=request.markers,
            outcome_vocabulary=request.outcome_vocabulary,
        )
        return ModelLaneDeclarationLineComputeResult(
            read_declaration=read_declaration_value,
        )


def read_declaration(
    line: str,
    markers: tuple[str, ...],
    outcome_vocabulary: frozenset[str],
) -> ModelDeclarationAnswer:
    """Answer read_declaration."""
    matched_marker: str | None = None
    if markers:
        for marker in markers:
            if line.startswith(marker) and (
                len(line) == len(marker) or line[len(marker)] in " \t"
            ):
                matched_marker = marker
                break

    # Replace paired code spans (left to right) with same number of spaces.
    transformed_chars: list[str] = []
    broken_quoting = False
    i = 0
    while i < len(line):
        if line[i] == "`":
            closing = line.find("`", i + 1)
            if closing == -1:
                broken_quoting = True
                transformed_chars.append(line[i])
                i += 1
            else:
                transformed_chars.append(" " * (closing - i + 1))
                i = closing + 1
        else:
            transformed_chars.append(line[i])
            i += 1
    transformed = "".join(transformed_chars)

    # Find assignments in the transformed line.
    name_chars = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")
    assignments: list[tuple[str, str]] = []
    stray_equals = False
    idx = 0
    while idx < len(transformed):
        char = transformed[idx]
        at_boundary = idx == 0 or transformed[idx - 1] in " \t|"
        if at_boundary and char in name_chars:
            end_name = idx
            while end_name < len(transformed) and transformed[end_name] in name_chars:
                end_name += 1
            if end_name < len(transformed) and transformed[end_name] == "=":
                value_start = end_name + 1
                value_end = value_start
                while (
                    value_end < len(transformed)
                    and transformed[value_end] not in " \t|"
                ):
                    value_end += 1
                assignments.append(
                    (transformed[idx:end_name], transformed[value_start:value_end])
                )
                idx = value_end
                continue
        if char == "=":
            stray_equals = True
        idx += 1

    citation_candidates = tuple(
        value for name, value in assignments if name == "withdrawn-by"
    )
    outcome_cells = [value for name, value in assignments if name == "outcome"]

    def make_result(
        reading: EnumDeclarationReading,
        outcome: str | None = None,
    ) -> ModelDeclarationAnswer:
        return ModelDeclarationAnswer(
            reading=reading,
            outcome=outcome,
            citation_candidates=citation_candidates,
        )

    if matched_marker is None:
        return make_result(EnumDeclarationReading.NONE)
    if broken_quoting:
        return make_result(EnumDeclarationReading.MALFORMED)
    if stray_equals:
        return make_result(EnumDeclarationReading.MALFORMED)
    if len(outcome_cells) > 1:
        return make_result(EnumDeclarationReading.MALFORMED)
    if len(outcome_cells) == 1:
        stripped = outcome_cells[0].rstrip(".,;")
        if stripped in outcome_vocabulary:
            return make_result(EnumDeclarationReading.DECLARED, stripped)
        return make_result(EnumDeclarationReading.MALFORMED)

    rest = transformed[len(matched_marker) :].strip(" \t").rstrip(".,;").strip(" \t")
    if matched_marker == markers[0] or rest == "" or "|" in transformed or assignments:
        return make_result(EnumDeclarationReading.MALFORMED)
    if (
        " " not in rest
        and "\t" not in rest
        and (rest in outcome_vocabulary or rest == "unknown")
    ):
        return make_result(EnumDeclarationReading.MALFORMED)
    return make_result(EnumDeclarationReading.NONE)
