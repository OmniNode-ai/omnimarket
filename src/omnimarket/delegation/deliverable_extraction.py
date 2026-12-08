# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Extract a customer deliverable from a response under its declared shape."""

from __future__ import annotations

import json
import re
from enum import StrEnum, unique
from hashlib import sha256

import jsonschema
import jsonschema.validators
from omnibase_core.models.delegation.wire import (
    EnumDelegationOutputShape,
    ModelDelegationOutputRefusal,
)
from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.delegation.acceptance_directives import (
    ACCEPTANCE_DIRECTIVES_HEADER,
)
from omnimarket.delegation.response_contract_conformance import (
    schema_violation_reasons,
)
from omnimarket.enums.enum_requested_response_shape import EnumRequestedResponseShape
from omnimarket.inference.task_class_authority import (
    resolve_delegation_output_authority,
    resolve_reasoning_preamble_policy,
    resolve_task_class_output_contract,
)
from omnimarket.models.delegation.wire.model_quality_gate import ModelQualityGateResult


@unique
class EnumDeliverableExtractionRefusal(StrEnum):
    """Why extraction declined to return a deliverable."""

    AMBIGUOUS_UNMARKED = "ambiguous_unmarked_deliverable"
    NO_SCHEMA_CONFORMING_JSON = "no_schema_conforming_json"
    BELOW_SHARE_FLOOR = "deliverable_share_below_floor"
    PLAIN_TEXT_CONSTRAINT_VIOLATION = "plain_text_constraint_violation"


@unique
class EnumDeliverableBoundaryMode(StrEnum):
    """Declared ways to locate a text deliverable without prose guessing."""

    MARKER = "marker"
    FINAL_PARAGRAPH = "final_paragraph"


class ModelPlainTextOutputConstraints(BaseModel):
    """Structural restrictions for an explicitly declared plain-text artifact."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    min_words: int = Field(ge=1)
    max_words: int = Field(ge=1)

    @model_validator(mode="after")
    def _validate_word_range(self) -> ModelPlainTextOutputConstraints:
        if self.min_words > self.max_words:
            raise ValueError("min_words cannot exceed max_words")
        return self


class ModelDeliverableContract(BaseModel):
    """Declared output shape, boundary and minimum answer share."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    output_shape: EnumDelegationOutputShape
    min_deliverable_share: float = Field(gt=0.0, le=1.0)
    markers: tuple[str, ...] = ()
    json_schema: dict[str, object] | None = None
    render_start_marker: str | None = None
    boundary_mode: EnumDeliverableBoundaryMode = EnumDeliverableBoundaryMode.MARKER
    plain_text_constraints: ModelPlainTextOutputConstraints | None = None

    @model_validator(mode="after")
    def _validate_shape_requirements(self) -> ModelDeliverableContract:
        if self.output_shape is EnumDelegationOutputShape.JSON:
            if self.json_schema is None:
                raise ValueError("json output_shape requires json_schema")
            if self.markers:
                raise ValueError("json output_shape must not declare text markers")
        elif self.json_schema is not None:
            raise ValueError("text output shapes must not declare json_schema")
        elif (
            self.boundary_mode is EnumDeliverableBoundaryMode.MARKER
            and not self.markers
        ):
            raise ValueError("text output shapes require at least one declared marker")
        elif self.boundary_mode is EnumDeliverableBoundaryMode.FINAL_PARAGRAPH:
            if self.output_shape is not EnumDelegationOutputShape.PLAIN_TEXT:
                raise ValueError("final_paragraph boundary requires plain_text shape")
            if self.markers:
                raise ValueError("final_paragraph boundary must not declare markers")
            if self.plain_text_constraints is None:
                raise ValueError("final_paragraph boundary requires word constraints")
        if any(not marker or marker != marker.strip() for marker in self.markers):
            raise ValueError("markers must be non-empty trimmed strings")
        if (
            self.render_start_marker is not None
            and self.render_start_marker not in self.markers
        ):
            raise ValueError("render_start_marker must be one declared marker")
        return self


class ModelDeliverableExtraction(BaseModel):
    """Exact extraction evidence. A refused result never carries raw content."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    deliverable: str
    preamble_chars: int = Field(ge=0)
    deliverable_start: int = Field(ge=0)
    deliverable_end: int = Field(ge=0)
    raw_chars: int = Field(ge=0)
    refusal: EnumDeliverableExtractionRefusal | None
    contract_failure_reasons: tuple[str, ...]
    #: Characters of a trailing echo of the request's own acceptance
    #: requirements, cut from the end of a marker-located text deliverable.
    echoed_directive_chars: int = Field(default=0, ge=0)


def extract_deliverable(
    raw_content: str,
    contract: ModelDeliverableContract,
    *,
    requested_shape: EnumRequestedResponseShape = EnumRequestedResponseShape.UNCONSTRAINED,
) -> ModelDeliverableExtraction:
    """Return only a contract-located deliverable, or a typed refusal.

    JSON has a schema-defined boundary: the last JSON value which conforms to
    the declared schema. Markdown and plain text deliberately have no such
    structural proof, so they require a declared marker. This function never
    guesses from prose and never returns raw content after a refusal.
    """
    echoed_directive_chars = 0
    if contract.output_shape is EnumDelegationOutputShape.JSON:
        located, contract_failure_reasons = _last_schema_conforming_json(
            raw_content, contract.json_schema
        )
        if located is None:
            return _refusal(
                raw_content,
                EnumDeliverableExtractionRefusal.NO_SCHEMA_CONFORMING_JSON,
                contract_failure_reasons,
            )
        start, end = located
    else:
        if contract.boundary_mode is EnumDeliverableBoundaryMode.FINAL_PARAGRAPH:
            paragraph_span = _final_paragraph_span(raw_content)
            if paragraph_span is None:
                return _refusal(
                    raw_content,
                    EnumDeliverableExtractionRefusal.AMBIGUOUS_UNMARKED,
                    (),
                )
            start, end = paragraph_span
        else:
            marker_span = _last_marker_span(raw_content, contract.markers)
            if marker_span is None:
                if requested_shape in (
                    EnumRequestedResponseShape.EXACT_LITERAL,
                    EnumRequestedResponseShape.SINGLE_WORD,
                ):
                    stripped = raw_content.strip()
                    if (
                        stripped
                        and "\n" not in stripped
                        and (
                            requested_shape
                            is not EnumRequestedResponseShape.SINGLE_WORD
                            or " " not in stripped
                        )
                    ):
                        start = raw_content.index(stripped)
                        end = start + len(stripped)
                        return ModelDeliverableExtraction(
                            deliverable=stripped,
                            preamble_chars=start,
                            deliverable_start=start,
                            deliverable_end=end,
                            raw_chars=len(raw_content),
                            refusal=None,
                            contract_failure_reasons=(),
                        )
                return _refusal(
                    raw_content,
                    EnumDeliverableExtractionRefusal.AMBIGUOUS_UNMARKED,
                    (),
                )
            marker_start, marker_end = marker_span
            if contract.output_shape is EnumDelegationOutputShape.MARKDOWN and (
                contract.render_start_marker is None
                or _normalize_marker_line(raw_content[marker_start:marker_end])
                != _normalize_marker_line(contract.render_start_marker)
            ):
                start = marker_start
            else:
                start = marker_end
                while start < len(raw_content) and raw_content[start].isspace():
                    start += 1
            end = len(raw_content)
            echo_start = _echoed_directives_start(raw_content, start)
            if echo_start is not None:
                echoed_directive_chars = end - echo_start
                end = echo_start
                while end > start and raw_content[end - 1].isspace():
                    end -= 1

    deliverable = raw_content[start:end]
    if contract.plain_text_constraints is not None:
        words = len(re.findall(r"\S+", deliverable))
        if not (
            contract.plain_text_constraints.min_words
            <= words
            <= contract.plain_text_constraints.max_words
        ):
            return _refusal(
                raw_content,
                EnumDeliverableExtractionRefusal.PLAIN_TEXT_CONSTRAINT_VIOLATION,
                (),
            )
    # The echoed requirements are the request's own text, neither preamble nor
    # answer, so they leave the denominator as well as the deliverable.
    answered_chars = len(raw_content) - echoed_directive_chars
    share = len(deliverable) / answered_chars if answered_chars else 0.0
    refusal = (
        EnumDeliverableExtractionRefusal.BELOW_SHARE_FLOOR
        if share < contract.min_deliverable_share
        else None
    )
    return ModelDeliverableExtraction(
        deliverable=deliverable,
        preamble_chars=start,
        deliverable_start=start,
        deliverable_end=end,
        raw_chars=len(raw_content),
        refusal=refusal,
        contract_failure_reasons=(),
        echoed_directive_chars=echoed_directive_chars,
    )


#: A list item line: ``- x``, ``* x``, ``+ x``, a bullet character, or ``1. x``.
_LIST_ITEM_LINE = re.compile(r"^[ \t]*(?:[-*+\u2022]|\d+[.)])[ \t]+\S")


def _normalize_directives_header(line: str) -> str:
    text = line.strip().strip(_MARKER_DECORATION + "#").strip()
    text = text.rstrip(":").strip(_MARKER_DECORATION)
    return " ".join(text.split()).casefold()


def _echoed_directives_start(raw_content: str, start: int) -> int | None:
    """Offset where a trailing echo of the acceptance requirements begins, or ``None``.

    The request's user turn ends with ``ACCEPTANCE_DIRECTIVES_HEADER`` and one
    list item per blocking rule (``acceptance_directives``). A model sometimes
    copies that block after its answer. The copy is the product's own wording,
    so grading it grades the request: measured 2026-12-08 on the C29 customer
    path (published omnimarket 0.4.335, openrouter, a document task), the echoed
    rule "do not ... tell anyone to go ahead" tripped the operator-voice veto on
    the first attempt of 3 of 6 runs, and on both attempts of the probe run that
    returned the task to the customer unanswered.

    Only a TRAILING block is an echo: the header line, after the deliverable
    start, followed by nothing but blank lines and list items to the end. A
    header followed by any other line is left in the deliverable.
    """
    header = _normalize_directives_header(ACCEPTANCE_DIRECTIVES_HEADER)
    lines = raw_content[start:].splitlines(keepends=True)
    offset = start
    header_at: int | None = None
    for line in lines:
        if header_at is None:
            if _normalize_directives_header(line) == header:
                header_at = offset
        elif line.strip() and _LIST_ITEM_LINE.match(line) is None:
            header_at = None
            if _normalize_directives_header(line) == header:
                header_at = offset
        offset += len(line)
    return header_at


def _last_schema_conforming_json(
    raw_content: str, schema: dict[str, object] | None
) -> tuple[tuple[int, int] | None, tuple[str, ...]]:
    assert schema is not None
    validator_class = jsonschema.validators.validator_for(schema)
    validator_class.check_schema(schema)
    decoder = json.JSONDecoder()
    last: tuple[int, int] | None = None
    last_failure_reasons: tuple[str, ...] = ()
    start = 0
    while start < len(raw_content):
        character = raw_content[start]
        if character not in '{["-0123456789tfn':
            start += 1
            continue
        try:
            candidate, end = decoder.raw_decode(raw_content, start)
        except json.JSONDecodeError:
            start += 1
            continue
        failure_reasons = tuple(schema_violation_reasons(candidate, schema))
        if not failure_reasons:
            last = (start, end)
        else:
            last_failure_reasons = failure_reasons
        # Resume scanning AFTER this candidate's span rather than at the next
        # character. A number embedded inside an already-decoded object (e.g.
        # the ``0.91`` in ``{"score": 0.91}``) is itself a valid, independently
        # parseable JSON value at its own start position; scanning byte-by-byte
        # revisits it as a second, later candidate whose scalar-vs-object
        # mismatch ("0.91 is not of type 'object'") then overwrites the
        # object's own, far more useful violation reasons ("'verdict' is a
        # required property") purely because it was seen last. Skipping past
        # `end` keeps every candidate a genuinely separate top-level value.
        start = end
    return last, last_failure_reasons


def resolve_deliverable_contract(
    response_contract: dict[str, object],
) -> ModelDeliverableContract:
    """Build an extractor contract from a declared response contract.

    A JSON Schema inherently declares JSON. Markdown and plain text must name
    ``x-omninode-output-shape`` because prompt prose cannot safely establish a
    boundary. Marker and floor values come from Market's authority file.
    """
    authority = resolve_delegation_output_authority()
    raw_shape = response_contract.get("x-omninode-output-shape")
    if raw_shape is None:
        output_shape = EnumDelegationOutputShape.JSON
    else:
        try:
            output_shape = EnumDelegationOutputShape(str(raw_shape))
        except ValueError as exc:
            raise ValueError(f"unknown declared output shape: {raw_shape}") from exc
    schema = {
        key: value
        for key, value in response_contract.items()
        if key != "x-omninode-output-shape"
    }
    if output_shape is EnumDelegationOutputShape.JSON:
        return ModelDeliverableContract(
            output_shape=output_shape,
            min_deliverable_share=authority.min_deliverable_share,
            json_schema=schema,
        )
    return ModelDeliverableContract(
        output_shape=output_shape,
        min_deliverable_share=authority.min_deliverable_share,
        markers=authority.markers_for(output_shape),
        render_start_marker=authority.markers_for(output_shape)[0],
    )


def resolve_task_class_deliverable_contract(
    task_class: str,
    response_contract: dict[str, object] | None,
) -> ModelDeliverableContract:
    """Resolve the one effective contract used for rendering, extraction and gate."""
    if response_contract is not None:
        return resolve_deliverable_contract(response_contract)
    output_contract = resolve_task_class_output_contract(task_class)
    if output_contract.output_shape is EnumDelegationOutputShape.JSON:
        raise ValueError("default JSON output contracts require a caller schema")
    authority = resolve_delegation_output_authority()
    return ModelDeliverableContract(
        output_shape=output_contract.output_shape,
        min_deliverable_share=authority.min_deliverable_share,
        markers=authority.markers_for(output_contract.output_shape),
        render_start_marker=output_contract.start_marker,
    )


def canonical_deliverable_contract_sha256(contract: ModelDeliverableContract) -> str:
    """Return the stable receipt identity of one resolved output contract."""
    canonical_bytes = json.dumps(
        contract.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return sha256(canonical_bytes).hexdigest()


# OMN-19432: characters a model wraps around a marker line it was asked to write
# ("**### ANSWER**", "`### ANSWER`"). Stripped from both the line and the declared
# marker before they are compared; never from the middle of either.
_MARKER_DECORATION = "*_` \t"
_HEADING_PREFIX = re.compile(r"^(#{1,6})[ \t]*(.*)$")


def _normalize_marker_line(line: str) -> str:
    """One comparable form of a marker line: case, emphasis, colon and heading level folded.

    ``### Answer``, ``## ANSWER``, ``**### ANSWER**`` and ``### ANSWER:`` all read as
    the declared ``### ANSWER``. Words are never dropped or added, so a line that only
    CONTAINS the marker text ("### ANSWER TO THE QUESTION", "The ANSWER is below")
    stays a different line, and a bare ``ANSWER`` (no heading) stays different from a
    heading marker.
    """
    text = line.strip().strip(_MARKER_DECORATION).rstrip(":").strip(_MARKER_DECORATION)
    heading = _HEADING_PREFIX.match(text)
    if heading is not None:
        text = f"# {heading.group(2)}"
    return " ".join(text.split()).casefold()


def _last_marker_span(
    raw_content: str, markers: tuple[str, ...]
) -> tuple[int, int] | None:
    normalized = {_normalize_marker_line(marker) for marker in markers}
    offset = 0
    last: tuple[int, int] | None = None
    for line in raw_content.splitlines(keepends=True):
        if line.strip() in markers or _normalize_marker_line(line) in normalized:
            last = (offset, offset + len(line))
        offset += len(line)
    return last


def _final_paragraph_span(raw_content: str) -> tuple[int, int] | None:
    """Locate only the final blank-line-separated paragraph when declared."""
    paragraphs = list(re.finditer(r"[^\n](?:.*?)(?=\n[ \t]*\n|\Z)", raw_content, re.S))
    if not paragraphs:
        return None
    paragraph = paragraphs[-1]
    return paragraph.span()


def _refusal(
    raw_content: str,
    reason: EnumDeliverableExtractionRefusal,
    contract_failure_reasons: tuple[str, ...],
) -> ModelDeliverableExtraction:
    return ModelDeliverableExtraction(
        deliverable="",
        preamble_chars=len(raw_content),
        deliverable_start=len(raw_content),
        deliverable_end=len(raw_content),
        raw_chars=len(raw_content),
        refusal=reason,
        contract_failure_reasons=contract_failure_reasons,
    )


#: Leading blank lines. Only whole blank lines go, so a first answer line that
#: is indented code keeps its indentation.
_LEADING_BLANK_LINES_RE = re.compile(r"\A(?:[ \t]*\r?\n)+")


def final_answer_text(content: str) -> tuple[str, str]:
    """The final answer a caller receives, and the reasoning removed from it.

    OMN-21088: ``result.response`` is the final answer only, on every output
    mode and every path. This removes, in order:

    * every paired reasoning block (``<think>...</think>`` and the other
      declared trace tags) wherever it sits, and everything up to an unpaired
      closing trace tag (the model's own terminator for a trace whose opener
      the template ate);
    * one answer-marker line (``### ANSWER``, ``=== ANSWER ===``, ``<answer>``
      and their heading or emphasis variants) when it OPENS what is left, and a
      closing ``</answer>`` that ends it. A marker line inside the answer is
      the answer's own text and stays;
    * leading blank lines and trailing whitespace.

    The removed reasoning is returned beside the answer so a receipt can keep
    it under its own field. A clean answer comes back unchanged with an empty
    reasoning string. Idempotent: the answer it returns is a fixed point.
    """
    policy = resolve_reasoning_preamble_policy()
    closing_tags = policy.closing_trace_tags if policy is not None else ()
    removed: list[str] = []
    text = content
    for closing in closing_tags:
        opening = f"<{closing[2:]}"
        block = re.compile(re.escape(opening) + r".*?" + re.escape(closing), re.DOTALL)
        removed.extend(match.group(0) for match in block.finditer(text))
        text = block.sub("", text)
    for closing in closing_tags:
        index = text.find(closing)
        if index != -1:
            removed.append(text[: index + len(closing)])
            text = text[index + len(closing) :]
    markers = set(policy.answer_markers) if policy is not None else set()
    authority = resolve_delegation_output_authority()
    markers.update(authority.markdown_markers)
    markers.update(authority.plain_text_markers)
    normalized = {_normalize_marker_line(marker) for marker in markers}
    text = _LEADING_BLANK_LINES_RE.sub("", text)
    first, newline, rest = text.partition("\n")
    if first.strip() and _normalize_marker_line(first) in normalized:
        text = _LEADING_BLANK_LINES_RE.sub("", rest if newline else "")
        if first.strip().lower() == "<answer>":
            stripped = text.rstrip()
            if stripped.lower().endswith("</answer>"):
                text = stripped[: -len("</answer>")]
    text = text.rstrip()
    reasoning = "\n\n".join(part.strip() for part in removed if part.strip())
    return text, reasoning


__all__ = [
    "EnumDeliverableBoundaryMode",
    "EnumDeliverableExtractionRefusal",
    "ModelDeliverableContract",
    "ModelDeliverableExtraction",
    "ModelPlainTextOutputConstraints",
    "canonical_deliverable_contract_sha256",
    "extract_deliverable",
    "final_answer_text",
    "resolve_deliverable_contract",
    "resolve_task_class_deliverable_contract",
]


def gate_result_with_output_refusal(
    result: ModelQualityGateResult,
    refusal: ModelDelegationOutputRefusal | None,
    *,
    raw_content: str,
) -> ModelQualityGateResult:
    """Grade real content while keeping its unproven output boundary refused.

    Extraction refusals are deterministic floors on both delegation paths.
    """
    if refusal is None:
        return result
    reasons = tuple(
        reason
        for reason in result.failure_reasons
        if not raw_content.strip()
        or ("empty response" not in reason and "response is empty" not in reason)
    )
    return result.model_copy(
        update={
            "passed": False,
            "fail_category": "fail_deterministic",
            "failure_reasons": (
                f"DELIVERABLE_EXTRACTION: {refusal.reason.value}",
                *refusal.contract_failure_reasons,
                *reasons,
            ),
            "fallback_recommended": True,
        }
    )
