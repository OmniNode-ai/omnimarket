# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

# Copyright (c) 2026 OmniNode Team
"""Contract-declared number grounding and name resolution for the quality gate.

OMN-19529. Two checks that compare a response with the input it was derived
from, the way OMN-18297's identifier grounding does for citations:

* ``numbers_grounded`` (prose classes): every number the answer states, in
  digits or spelled out, must occur in the grounding source. The delegation
  capability matrix of 2026-09-25 recorded the gate accepting "Nine classes"
  over a table of eight and an added derived count, each at 1.0.
* ``names_resolve`` (code classes): every name the answer's Python reads must be
  bound by that code, be a builtin, or occur in the grounding source. It is the
  static half of "imports in isolation": a pure reducer must never execute
  model-written code, so a NameError is found by reading, not by running.

Both read their declaration from the gate node's ``contract.yaml`` and
hardcode no pattern or word. Both are UNEVALUATED without a grounding source;
number grounding is also UNEVALUATED when its source states no number. The
caller records them as skipped, never as passed.
"""

from __future__ import annotations

import builtins
import re
import symtable
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path

import yaml
from omnibase_infra.errors import ProtocolConfigurationError

from omnimarket.delegation.identifier_grounding import (
    answer_segment,
    resolve_identifier_grounding_policy,
)
from omnimarket.inference.delegation_config_provenance import resolve_path_config
from omnimarket.inference.request_instruction import instruction_text, is_negated
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_cause_grounding import (
    ModelCauseGroundingPolicy,
    ModelCauseGroundingVerdict,
    ModelUngroundedCause,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_claim_grounding import (
    ModelClaimGroundingPolicy,
    ModelClaimGroundingVerdict,
    ModelUngroundedClaim,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_evidence_comment import (
    ModelEvidenceCommentPolicy,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_numeric_grounding import (
    ModelNameResolutionPolicy,
    ModelNameResolutionVerdict,
    ModelNumericGroundingPolicy,
    ModelNumericGroundingVerdict,
    ModelUngroundedNumber,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_required_input_content import (
    ModelRequiredInputContentPolicy,
)

_CONTRACT_PATH_CONFIG_KEY = "QUALITY_GATE_CONTRACT_PATH"
# Same file identifier grounding reads, resolved the same way and for the same
# reason: reading a file is I/O, which the node-purity gate keeps out of nodes.
_DEFAULT_CONTRACT_PATH = (
    Path(__file__).parent.parent
    / "nodes"
    / "node_delegation_quality_gate_reducer"
    / "contract.yaml"
)
_NUMERIC_SECTION = "numeric_grounding"
# The named group the contract's claim_pattern must declare.
_CLAIM_GROUP = "token"
_NAME_SECTION = "name_resolution"
_CLAIM_SECTION = "claim_grounding"
_CAUSE_SECTION = "cause_grounding"
_EVIDENCE_SECTION = "evidence_comment"

_FENCE_WITH_LANG_RE = re.compile(r"```([^\r\n]*)\r?\n(.*?)```", re.DOTALL)
_FENCE_RE = re.compile(r"```")
_STAR_IMPORT_RE = re.compile(r"^\s*from\s+\S+\s+import\s+\*", re.MULTILINE)
_BUILTIN_NAMES: frozenset[str] = frozenset(dir(builtins))


def _contract_section(section: str) -> dict[str, object]:
    contract_path, _ = resolve_path_config(
        _CONTRACT_PATH_CONFIG_KEY,
        _DEFAULT_CONTRACT_PATH,
    )
    if not contract_path.exists():
        raise ProtocolConfigurationError(
            f"quality gate contract not found at {contract_path}; "
            f"{section} policy cannot be resolved"
        )
    try:
        raw = yaml.safe_load(contract_path.read_text())
    except yaml.YAMLError as exc:  # pragma: no cover - defensive parse guard
        raise ProtocolConfigurationError(
            f"quality gate contract at {contract_path} is not valid YAML: {exc}"
        ) from exc
    if not isinstance(raw, dict) or not isinstance(raw.get(section), dict):
        raise ProtocolConfigurationError(
            f"quality gate contract at {contract_path} declares no {section} section"
        )
    block: dict[str, object] = raw[section]
    return block


@lru_cache(maxsize=1)
def resolve_numeric_grounding_policy() -> ModelNumericGroundingPolicy:
    """Load the contract's ``numeric_grounding`` block. Fail-closed."""
    return ModelNumericGroundingPolicy.model_validate(
        _contract_section(_NUMERIC_SECTION)
    )


@lru_cache(maxsize=1)
def resolve_claim_grounding_policy() -> ModelClaimGroundingPolicy:
    """Load the contract's ``claim_grounding`` block. Fail-closed."""
    return ModelClaimGroundingPolicy.model_validate(_contract_section(_CLAIM_SECTION))


@lru_cache(maxsize=1)
def resolve_cause_grounding_policy() -> ModelCauseGroundingPolicy:
    """Load the contract's ``cause_grounding`` block. Fail-closed."""
    return ModelCauseGroundingPolicy.model_validate(_contract_section(_CAUSE_SECTION))


@lru_cache(maxsize=1)
def resolve_name_resolution_policy() -> ModelNameResolutionPolicy:
    """Load the contract's ``name_resolution`` block. Fail-closed."""
    return ModelNameResolutionPolicy.model_validate(_contract_section(_NAME_SECTION))


@lru_cache(maxsize=1)
def resolve_evidence_comment_policy() -> ModelEvidenceCommentPolicy:
    """Load the contract's ``evidence_comment`` block. Fail-closed."""
    return ModelEvidenceCommentPolicy.model_validate(
        _contract_section(_EVIDENCE_SECTION)
    )


@lru_cache(maxsize=1)
def resolve_required_input_content_policy() -> ModelRequiredInputContentPolicy:
    """Load required content at the same declaring place as grounding rules."""
    return ModelRequiredInputContentPolicy.model_validate(
        _contract_section("required_input_content")
    )


def evaluate_required_input_content(
    content: str, grounding_source: str | None
) -> tuple[str | None, bool]:
    """Check only obligations whose complete source selector is satisfied.

    A captured field is required only when the source supplies one unambiguous
    value. No source or no matching obligation is SKIPPED, never a phantom pass.
    This is a reject-only floor, not a semantic correctness proof.
    """
    if grounding_source is None:
        return None, False
    failures: list[str] = []
    evaluated = False
    flags = re.IGNORECASE | re.MULTILINE
    request = instruction_text(grounding_source).casefold()
    # Formatting a field as inline code or bold must not change its identity.
    answer = " ".join(re.sub(r"[`*_]", "", content).casefold().split())
    for rule in resolve_required_input_content_policy().rules:
        if not all(re.search(p, grounding_source, flags) for p in rule.source_patterns):
            continue
        if not all(
            any(
                not is_negated(request, match.start())
                for match in re.finditer(p, request, flags)
            )
            for p in rule.instruction_patterns
        ):
            continue
        if rule.answer_any:
            evaluated = True
            if not any(
                not is_negated(
                    content.casefold(),
                    match.start("claim")
                    if "claim" in match.re.groupindex
                    else match.start(),
                )
                for pattern in rule.answer_any
                for match in re.finditer(pattern, content, flags)
            ):
                failures.append(rule.name)
        for pattern in rule.source_value_patterns:
            values = {
                " ".join(
                    re.sub(r"[`*_]", "", m.group("value"))
                    .strip(" \"'.")
                    .casefold()
                    .split()
                )
                for m in re.finditer(pattern, grounding_source, flags)
            }
            values.discard("")
            if len(values) != 1:
                # Several labelled runs/steps need attribution beyond this
                # mechanical rule; guessing would refuse correct diagnoses.
                continue
            evaluated = True
            value = next(iter(values))
            if re.search(r"(?<!\w)" + re.escape(value) + r"(?!\w)", answer) is None:
                failures.append(f"{rule.name} ({value})")
    if failures:
        return "TASK_MISMATCH: required_input_content missing " + ", ".join(
            failures
        ), True
    return None, evaluated


@lru_cache(maxsize=64)
def _compiled(pattern: str, flags: int = 0) -> re.Pattern[str]:
    return re.compile(pattern, flags)


# ---------------------------------------------------------------------------
# numbers_grounded
# ---------------------------------------------------------------------------


def _canonical(token: str) -> str:
    """``1,735`` -> ``1735``; ``09`` -> ``9``; ``0.50`` stays ``0.50``."""
    plain = token.replace(",", "")
    whole, dot, fraction = plain.partition(".")
    whole = whole.lstrip("0") or "0"
    return f"{whole}{dot}{fraction}"


def _spelled_number_re(words: dict[str, int], separator: str) -> re.Pattern[str]:
    """One spelled number: a tens word with an optional unit word, or any word.

    The tens alternative is tried first, so "twenty-three" is one match of 23,
    while "three four" is two matches, 3 and 4.
    """

    def _alternation(names: Iterable[str]) -> str:
        return "|".join(sorted(names, key=len, reverse=True))

    tens = [w for w, v in words.items() if v >= 20 and v % 10 == 0]
    units = [w for w, v in words.items() if 1 <= v <= 9]
    compound = (
        rf"(?P<tens>{_alternation(tens)})(?:{separator}(?P<unit>{_alternation(units)}))?"
        if tens and units
        else r"(?P<tens>(?!x)x)(?P<unit>(?!x)x)?"
    )
    return _compiled(
        rf"\b(?:{compound}|(?P<word>{_alternation(words)}))\b",
        re.IGNORECASE,
    )


def _spelled_value(match: re.Match[str], words: dict[str, int]) -> tuple[int, str]:
    """The value of one spelled-number match and the text it was read from."""
    if match.group("tens") is not None:
        value = words[match.group("tens").lower()]
        if match.group("unit") is not None:
            value += words[match.group("unit").lower()]
        return value, match.group(0)
    return words[match.group("word").lower()], match.group(0)


def _source_values(source: str, policy: ModelNumericGroundingPolicy) -> set[str]:
    values: set[str] = set()
    splitter = _compiled(policy.source_part_separators)
    for match in _compiled(policy.source_pattern).finditer(source):
        run = match.group(0).rstrip(",")
        values.add(_canonical(run))
        for part in splitter.split(run):
            if part:
                values.add(_canonical(part))
    words = {**policy.number_words, **policy.source_only_words}
    for match in _spelled_number_re(words, policy.compound_separator).finditer(source):
        value, _ = _spelled_value(match, words)
        values.add(str(value))
        # A compound in the source also grounds each of its words on its own.
        if match.group("unit") is not None:
            values.add(str(words[match.group("tens").lower()]))
            values.add(str(words[match.group("unit").lower()]))
    return values


def _is_marked_unverified(
    content: str, *, end: int, policy: ModelNumericGroundingPolicy
) -> bool:
    window = content[end : end + policy.unverified_window]
    return any(
        _compiled(marker, re.IGNORECASE).search(window)
        for marker in policy.unverified_markers
    )


def _claim_text(content: str, policy: ModelNumericGroundingPolicy) -> str:
    """The answer with its declared non-claim spans blanked, offsets kept."""
    for pattern in policy.excluded_answer_spans:
        content = _compiled(pattern, re.DOTALL).sub(
            lambda m: " " * len(m.group(0)), content
        )
    return content


def evaluate_numeric_grounding(
    *,
    content: str,
    grounding_source: str | None,
    policy: ModelNumericGroundingPolicy,
) -> ModelNumericGroundingVerdict:
    """Check every number ``content`` states against ``grounding_source``.

    ``None`` -- a gate input that carried no source -- yields an unevaluated
    verdict. A source that states no number does too when the contract says to
    skip it. The caller records either as a skipped check, never as a pass.
    """
    if grounding_source is None:
        return ModelNumericGroundingVerdict(evaluated=False)

    grounded = _source_values(grounding_source, policy)
    if (
        not grounded
        and policy.failure_policy.on_source_without_numbers == "skip_and_record"
    ):
        return ModelNumericGroundingVerdict(evaluated=False)

    terminator = (
        resolve_identifier_grounding_policy().answer_segment.stray_trace_terminator
    )
    answer = _claim_text(answer_segment(content, terminator=terminator), policy)
    checked = 0
    seen: set[str] = set()
    ungrounded: list[ModelUngroundedNumber] = []

    def _consider(value: str, as_written: str, end: int) -> None:
        nonlocal checked
        checked += 1
        if value in grounded or value in seen:
            return
        if _is_marked_unverified(answer, end=end, policy=policy):
            return
        seen.add(value)
        ungrounded.append(ModelUngroundedNumber(value=value, as_written=as_written))

    for match in _compiled(policy.claim_pattern).finditer(answer):
        digits = match.group(_CLAIM_GROUP)
        _consider(_canonical(digits), digits, match.end())

    for match in _spelled_number_re(
        policy.number_words, policy.compound_separator
    ).finditer(answer):
        if _compiled(policy.spelled_modifier_follower).match(answer, match.end()):
            continue
        value, as_written = _spelled_value(match, policy.number_words)
        _consider(str(value), as_written, match.end())

    return ModelNumericGroundingVerdict(
        evaluated=True,
        checked_count=checked,
        ungrounded=tuple(ungrounded[: policy.failure_policy.max_reported]),
    )


# ---------------------------------------------------------------------------
# claims_grounded (OMN-19199)
# ---------------------------------------------------------------------------

_MARKUP_RE = re.compile(r"[*_`]+")


def _term_re(term: str) -> re.Pattern[str]:
    """A declared term as a word-start pattern; spaces match any whitespace run."""
    body = r"\s+".join(re.escape(part) for part in term.split())
    return _compiled(rf"(?<![a-z0-9]){body}", re.IGNORECASE)


def _blank_verb(match: re.Match[str]) -> str:
    """The matched text with its ``verb`` group blanked, every other char kept."""
    start, end = match.span("verb")
    text = match.group(0)
    offset = match.start()
    return text[: start - offset] + " " * (end - start) + text[end - offset :]


def _clauses(answer: str, policy: ModelClaimGroundingPolicy) -> list[list[str]]:
    """Statements, each cut into clauses. An anchor never crosses a statement."""
    for pattern in policy.excluded_answer_spans:
        answer = _compiled(pattern, re.DOTALL).sub(" ", answer)
    answer = _MARKUP_RE.sub("", answer)
    for pattern in policy.imperative_subject_patterns:
        answer = _compiled(pattern, re.IGNORECASE | re.MULTILINE).sub(
            _blank_verb, answer
        )
    statements: list[list[str]] = []
    for statement in _compiled(policy.clause_split, re.IGNORECASE).split(answer):
        if not statement or not statement.strip():
            continue
        clauses = [
            clause.strip()
            for clause in _compiled(policy.subclause_split, re.IGNORECASE).split(
                statement
            )
            if clause and clause.strip()
        ]
        if clauses:
            statements.append(clauses)
    return statements


def _anchors(clause: str, policy: ModelClaimGroundingPolicy) -> list[str]:
    found: list[str] = []
    for pattern in policy.anchor_patterns:
        for match in _compiled(pattern).finditer(clause):
            if match.group(0) not in found:
                found.append(match.group(0))
    return found


def _asserts(text: str, terms: Iterable[str]) -> str | None:
    """The first declared term ``text`` uses, as the text wrote it."""
    for term in terms:
        match = _term_re(term).search(text)
        if match:
            return text[match.start() : match.end()]
    return None


def _source_units(source: str, policy: ModelClaimGroundingPolicy) -> list[str]:
    """Keep rows independent, except within explicitly delimited reports."""
    units: list[str] = []
    report: list[str] | None = None
    for line in source.splitlines():
        if any(
            _compiled(pattern).fullmatch(line)
            for pattern in policy.source_section_start_patterns
        ):
            if report is not None:
                units.append("\n".join(report))
            report = [line]
        elif report is not None:
            report.append(line)
        else:
            units.append(line)
    if report is not None:
        units.append("\n".join(report))
    return units


def evaluate_claim_grounding(
    *,
    content: str,
    grounding_source: str | None,
    policy: ModelClaimGroundingPolicy,
) -> ModelClaimGroundingVerdict:
    """Check every state the answer asserts about a thing against the source.

    OMN-19199. Identifier grounding proves a cited identifier exists in the
    input; it cannot see what the answer says ABOUT it. Each clause of the
    answer that uses a word from a declared state group ("deprioritized",
    "completed", "blocked", ...) asserts that state. When the clause cites an
    identifier that occurs in the source, the state must occur, in any wording
    of its group, in the source units that hold that identifier. A unit is a
    row unless the contract declares an explicit report boundary; then every
    line until the next boundary belongs to that report. A clause with
    no such identifier is not checked: a state word in free prose ("the app is
    closed") is ordinary English, and refusing it costs more than it catches.
    A state the response marks unverified is disclosed and not held against it.

    ``None`` -- a gate input with no source -- yields an unevaluated verdict,
    recorded by the caller as skipped, never as a pass.
    """
    if grounding_source is None:
        return ModelClaimGroundingVerdict(evaluated=False)

    terminator = (
        resolve_identifier_grounding_policy().answer_segment.stray_trace_terminator
    )
    answer = answer_segment(content, terminator=terminator)
    source_units = _source_units(grounding_source, policy)
    checked = 0
    seen: set[tuple[str, str | None]] = set()
    ungrounded: list[ModelUngroundedClaim] = []

    def _clause_stream() -> Iterable[tuple[str, list[str]]]:
        for statement in _clauses(answer, policy):
            carried: list[str] = []
            for text in statement:
                own = [a for a in _anchors(text, policy) if a in grounding_source]
                if own:
                    carried = own
                yield text, own or carried

    for clause, anchors in _clause_stream():
        if not anchors:
            continue
        scope = "\n".join(
            unit for unit in source_units if any(a in unit for a in anchors)
        )
        for group, terms in policy.state_groups.items():
            used = _asserts(clause, terms)
            if used is None:
                continue
            checked += 1
            if _asserts(scope, terms) is not None:
                continue
            after = clause[clause.lower().find(used.lower()) + len(used) :]
            if any(
                _compiled(marker, re.IGNORECASE).search(
                    after[: policy.unverified_window]
                )
                for marker in policy.unverified_markers
            ):
                continue
            anchor = anchors[0]
            key = (group, anchor)
            if key in seen:
                continue
            seen.add(key)
            ungrounded.append(
                ModelUngroundedClaim(
                    group=group, term=used, anchor=anchor, clause=clause[:200]
                )
            )

    return ModelClaimGroundingVerdict(
        evaluated=True,
        checked_count=checked,
        ungrounded=tuple(ungrounded[: policy.failure_policy.max_reported]),
    )


# ---------------------------------------------------------------------------
# causes_grounded (OMN-26777)
# ---------------------------------------------------------------------------

_WORD_RE = re.compile(r"[a-z][a-z0-9]*")


def _cause_stems(text: str, policy: ModelCauseGroundingPolicy) -> list[str]:
    """The content words of ``text``, each cut to its declared stem length."""
    stop = set(policy.stop_words)
    return [
        word[: policy.stem_length]
        for word in _WORD_RE.findall(text.lower())
        if len(word) >= policy.min_word_length and word not in stop
    ]


def evaluate_cause_grounding(
    *,
    content: str,
    grounding_source: str | None,
    policy: ModelCauseGroundingPolicy,
) -> ModelCauseGroundingVerdict:
    """Check every cause the answer states against the source.

    OMN-26777. Identifier, number and claim grounding all anchor on a token the
    answer repeats from the input. A cause is a sentence about no identifier at
    all ("it is a theme setting"), so none of them sees an invented one. Each
    cause the answer states ("because ...", "due to ...", "probably ...") must
    be taken from the input: at least the declared share of its content words
    must occur in the source. A statement that discloses the cause is not known
    or not given, or marks it unverified, states no cause and is not held to
    this. ``None`` -- a gate input with no source -- and an input that does not
    ask for a cause yield an unevaluated verdict, recorded by the caller as
    skipped, never as a pass.
    """
    if grounding_source is None or not any(
        _compiled(pattern, re.IGNORECASE).search(grounding_source)
        for pattern in policy.applies_when_source_matches
    ):
        return ModelCauseGroundingVerdict(evaluated=False)

    terminator = (
        resolve_identifier_grounding_policy().answer_segment.stray_trace_terminator
    )
    answer = answer_segment(content, terminator=terminator)
    for pattern in policy.excluded_answer_spans:
        answer = _compiled(pattern, re.DOTALL).sub(" ", answer)
    answer = _MARKUP_RE.sub("", answer)
    source_stems = set(_cause_stems(grounding_source, policy))
    checked = 0
    ungrounded: list[ModelUngroundedCause] = []
    seen: set[str] = set()
    for statement in _compiled(policy.statement_split, re.IGNORECASE).split(answer):
        if not statement or not statement.strip():
            continue
        if any(
            _compiled(marker, re.IGNORECASE).search(statement)
            for marker in policy.disclosure_markers
        ):
            continue
        for pattern in policy.cause_patterns:
            for match in _compiled(pattern, re.IGNORECASE).finditer(statement):
                cause = match.group("cause").strip()
                stems = _cause_stems(cause, policy)
                if not stems:
                    continue
                checked += 1
                held = sum(1 for stem in stems if stem in source_stems)
                if held / len(stems) >= policy.min_grounded_fraction:
                    continue
                key = cause.lower()
                if key in seen:
                    continue
                seen.add(key)
                ungrounded.append(
                    ModelUngroundedCause(
                        cause=cause,
                        grounded_words=held,
                        content_words=len(stems),
                        statement=statement.strip()[:200],
                    )
                )

    return ModelCauseGroundingVerdict(
        evaluated=True,
        checked_count=checked,
        ungrounded=tuple(ungrounded[: policy.failure_policy.max_reported]),
    )


# ---------------------------------------------------------------------------
# names_resolve
# ---------------------------------------------------------------------------


def _python_blocks(content: str, policy: ModelNameResolutionPolicy) -> list[str]:
    """The Python the answer ships, read the way compiles_without_errors reads it."""
    fenced = _FENCE_WITH_LANG_RE.findall(content)
    if not fenced:
        return [_FENCE_RE.sub("", content)]
    tags = {tag.lower() for tag in policy.python_fence_tags}
    return [body for lang, body in fenced if lang.strip().lower() in tags]


def _bound_and_read(code: str) -> tuple[set[str], set[str]] | None:
    """The module-scope names the code binds, and those it reads. None if unparseable.

    A module-scope symbol that is assigned, imported or defined is bound.
    Inside a function or class, a symbol the compiler resolved to the global
    scope is read from the module, as is any symbol read at module scope.
    """
    try:
        top = symtable.symtable(code, "<delegated-answer>", "exec")
    except SyntaxError:
        return None
    bound = {
        symbol.get_name()
        for symbol in top.get_symbols()
        if symbol.is_assigned() or symbol.is_imported() or symbol.is_namespace()
    }
    referenced: set[str] = set()

    def _walk(table: symtable.SymbolTable) -> None:
        for symbol in table.get_symbols():
            if symbol.is_declared_global() and symbol.is_assigned():
                # ``global x`` then ``x = ...`` inside a function binds x.
                bound.add(symbol.get_name())
            if not symbol.is_referenced():
                continue
            if table.get_type() == "module" or symbol.is_global():
                referenced.add(symbol.get_name())
        for child in table.get_children():
            _walk(child)

    _walk(top)
    return bound, referenced


def _free_names(blocks: list[str]) -> set[str]:
    """Names the answer's Python reads that none of its blocks binds.

    OMN-21258: the blocks of one answer are one program, the way a reader runs
    them. A function defined in one block and called in a usage block below it
    is bound, so the module scope is the union of every block's. A block that
    does not parse binds and reads nothing here (compiles_without_errors owns
    that failure). A star import makes every name potentially bound, so the
    answer is then unresolvable and yields no finding rather than a guess.
    """
    bound: set[str] = set()
    referenced: set[str] = set()
    for block in blocks:
        if _STAR_IMPORT_RE.search(block):
            return set()
        names = _bound_and_read(block)
        if names is None:
            continue
        bound |= names[0]
        referenced |= names[1]
    return referenced - bound


def evaluate_name_resolution(
    *,
    content: str,
    grounding_source: str | None,
    policy: ModelNameResolutionPolicy,
) -> ModelNameResolutionVerdict:
    """Find names the answer's Python reads that nothing binds or mentions.

    Unparseable code yields no finding here: ``compiles_without_errors`` owns
    that failure, and reporting it twice would double-charge one defect.
    """
    if grounding_source is None:
        return ModelNameResolutionVerdict(evaluated=False)

    terminator = (
        resolve_identifier_grounding_policy().answer_segment.stray_trace_terminator
    )
    answer = answer_segment(content, terminator=terminator)
    source_words = set(_compiled(policy.source_word_pattern).findall(grounding_source))
    known = _BUILTIN_NAMES | set(policy.implicit_module_names) | source_words
    unresolved = sorted(_free_names(_python_blocks(answer, policy)) - known)
    return ModelNameResolutionVerdict(
        evaluated=True,
        unresolved=tuple(unresolved[: policy.failure_policy.max_reported]),
    )


# ---------------------------------------------------------------------------
# criteria_covered / entry_cites_evidence
# ---------------------------------------------------------------------------


def _evidence_layout(
    grounding_source: str, policy: ModelEvidenceCommentPolicy
) -> tuple[dict[str, str], str] | None:
    """The ``(criteria by label, lane report)`` of a draft's input, or None.

    None -- no criteria block, no report block, no criterion, or the report
    before the criteria -- means the input is not an evidence-comment prompt, so
    the caller records the check as skipped.
    """
    criteria_header = _compiled(policy.criteria_header_pattern, re.MULTILINE).search(
        grounding_source
    )
    report_header = _compiled(policy.report_header_pattern, re.MULTILINE).search(
        grounding_source
    )
    if (
        criteria_header is None
        or report_header is None
        or report_header.start() < criteria_header.end()
    ):
        return None
    block = grounding_source[criteria_header.end() : report_header.start()]
    criteria: dict[str, str] = {}
    for match in _compiled(policy.criterion_pattern, re.MULTILINE).finditer(block):
        criteria.setdefault(match.group("label"), match.group("text"))
    if not criteria:
        return None
    return criteria, grounding_source[report_header.end() :]


def _evidence_entries(
    content: str, policy: ModelEvidenceCommentPolicy
) -> list[tuple[str, str]]:
    """The draft's ``(label, entry text)`` pairs; an entry runs to the next label."""
    terminator = (
        resolve_identifier_grounding_policy().answer_segment.stray_trace_terminator
    )
    answer = answer_segment(content, terminator=terminator)
    matches = list(_compiled(policy.entry_label_pattern, re.MULTILINE).finditer(answer))
    entries: list[tuple[str, str]] = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(answer)
        entries.append((match.group("label"), answer[match.end() : end].strip()))
    return entries


def evaluate_criteria_covered(
    *,
    content: str,
    grounding_source: str | None,
    policy: ModelEvidenceCommentPolicy,
) -> tuple[str | None, bool]:
    """Every criterion label opens exactly one entry, in order, and no other does.

    Returns ``(failure_reason_or_None, evaluated)``. A gate input with no
    source, or a source that is not an evidence-comment prompt, is unevaluated.
    """
    if grounding_source is None:
        return None, False
    layout = _evidence_layout(grounding_source, policy)
    if layout is None:
        return None, False
    expected = list(layout[0])
    found = [label for label, _ in _evidence_entries(content, policy)]
    if found == expected:
        return None, True
    missing = [label for label in expected if label not in found]
    extra = [label for label in dict.fromkeys(found) if label not in expected]
    repeated = [label for label in dict.fromkeys(found) if found.count(label) > 1]
    detail = [f"expected {', '.join(expected)} once each in that order"]
    if missing:
        detail.append(f"missing {', '.join(missing)}")
    if extra:
        detail.append(f"not criteria {', '.join(extra)}")
    if repeated:
        detail.append(f"repeated {', '.join(repeated)}")
    if not (missing or extra or repeated):
        detail.append(f"found {', '.join(found)}")
    return f"WEAK_OUTPUT: {policy.criteria_check_name}: " + "; ".join(detail), True


def _words(text: str, minimum: int) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9_]+", text.lower()) if len(w) >= minimum}


def evaluate_entry_cites_evidence(
    *,
    content: str,
    grounding_source: str | None,
    policy: ModelEvidenceCommentPolicy,
) -> tuple[str | None, bool]:
    """Each entry cites a token of the lane report or says the report holds none.

    Returns ``(failure_reason_or_None, evaluated)``. An entry that is not the
    no-evidence phrase fails when no evidence token in it occurs in the lane
    report, or when it restates its criterion's own words.
    """
    if grounding_source is None:
        return None, False
    layout = _evidence_layout(grounding_source, policy)
    if layout is None:
        return None, False
    criteria, report = layout
    report_lower = report.lower()
    token_res = [_compiled(p) for p in policy.evidence_token_patterns]
    bare: list[str] = []
    restated: list[str] = []
    for label, text in _evidence_entries(content, policy):
        if policy.no_evidence_phrase in text.lower():
            continue
        cited = any(
            m.group(0).lower() in report_lower
            for token_re in token_res
            for m in token_re.finditer(text)
        )
        if not cited:
            bare.append(label)
        entry_words = _words(text, policy.min_word_length)
        criterion_words = _words(criteria.get(label, ""), policy.min_word_length)
        if (
            entry_words
            and len(entry_words & criterion_words) / len(entry_words)
            >= policy.restatement_overlap
        ):
            restated.append(label)
    if not (bare or restated):
        return None, True
    detail: list[str] = []
    if bare:
        detail.append(
            f"entry cites no identifier, file, test, count or timestamp found in "
            f"the lane report and does not say '{policy.no_evidence_phrase}': "
            + ", ".join(bare[: policy.max_reported])
        )
    if restated:
        detail.append(
            "entry restates its criterion: "
            + ", ".join(restated[: policy.max_reported])
        )
    return f"WEAK_OUTPUT: {policy.evidence_check_name}: " + "; ".join(detail), True


__all__: list[str] = [
    "evaluate_criteria_covered",
    "evaluate_entry_cites_evidence",
    "evaluate_name_resolution",
    "evaluate_numeric_grounding",
    "evaluate_required_input_content",
    "resolve_evidence_comment_policy",
    "resolve_name_resolution_policy",
    "resolve_numeric_grounding_policy",
    "resolve_required_input_content_policy",
]
