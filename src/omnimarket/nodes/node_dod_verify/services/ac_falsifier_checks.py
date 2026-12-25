# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Turn a ticket's accepted acceptance-criteria falsifiers into evidence checks.

OMN-20153. The quality-evidence audit of 2026-09-30 measured that 1 of 41
tickets carried a check written from its own acceptance criteria; every other
verdict rested on machine-made PR-exists (90), grep (91) and diff-derived test
runs (63). The author's falsifiers were already in the contract, transcribed by
``occ-autobind`` from the ticket's creation revision
(:mod:`omnimarket.occ_ac_transcription`), and bound to whichever item the
companion happened to carry. Nothing ran them.

This module is the pure half of the fix. It reads a loaded contract and returns
one ``dod_evidence`` item per ACCEPTED criterion whose falsifier names a test
selector, in the same dict shape the collector executes for a hand-authored
item. The collector runs them through the ordinary item path, so they are
classified, budgeted and receipted exactly like every other check, and a
failing or zero-test falsifier makes the verdict FAILED.

What it refuses to do, on purpose:

* **It never runs prose.** A falsifier that is a lab query, a readback or a
  sentence yields no item and is counted in ``unrunnable_labels``, so the gap is
  reported rather than papered over.
* **It never trusts a draft.** Only a label whose ``ac_bindings`` record carries
  ``accepted_by`` is read. A draft is a machine's proposal.
  OMN-17427: a self-accepted record (``accepted_by`` equal to its ``proposed_by``)
  is not an acceptance.
* **It never carries the author's text into a command.** The command is rebuilt
  from allowlisted tokens, so a falsifier cannot smuggle a shell metacharacter
  into the runner.
* **It never guesses a runner.** A repository that declares none is reported
  per label and the collector fails it by name (OMN-20332).
* **It never hides a missing test.** A selector whose path exists in no
  candidate clone is still minted, against the first candidate, so pytest exits
  non-zero and the item reads FAILED (the OMN-19533 class).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from string import punctuation
from typing import Any, Final

from omnimarket.models.model_criteria_pins import bare_criterion_digest
from omnimarket.nodes.node_dod_verify.models.model_ac_falsifier_command import (
    ModelAcFalsifierCommand,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_acceptance_summary import (
    ModelDodAcceptanceSummary,
)
from omnimarket.nodes.node_dod_verify.services.ac_delivered_by import (
    contract_delivers,
    delivered_by_entries,
)

__all__ = [
    "DERIVED_ITEM_ID_PREFIX",
    "actor_identities",
    "derive_falsifier_items",
    "is_accepted_binding",
    "parse_falsifier_command",
    "self_accepted_bindings",
    "self_accepting_actor",
    "unique_derived_id",
]

#: Prefix of every derived evidence id. The label is appended lowercased.
DERIVED_ITEM_ID_PREFIX: Final[str] = "ac-falsifier-"

_FALSIFIER_MARKER = re.compile(r"(?is).*(?:\bfalsifier\s*:|\bfalsified by\b)")
_PYTEST_HEAD = re.compile(r"(?:\buv run\s+)?\bpytest\b")
_JS_TEST_HEAD = re.compile(
    r"\b(?:pnpm\s+(?:test\b|(?:exec\s+)?vitest\s+run\b)"
    r"|(?:npx\s+)?vitest\s+run\b|npm\s+test\b)"
)
_REPO_HINT = re.compile(r"\bin (omni[a-z_]+|onex_change_control)\b")
_PATH_TOKEN = re.compile(r"^[A-Za-z0-9_./-]+(::[A-Za-z0-9_\[\]-]+)?$")
_K_EXPR = re.compile(r"^[A-Za-z0-9_ ()]+$")
_TRAILING_PUNCT = "`,.;:)'\""
_SAFE_FLAGS: Final[frozenset[str]] = frozenset({"-q", "-v", "-vv", "-x"})
_EXPR_FLAGS: Final[frozenset[str]] = frozenset({"-k", "-m"})


def _strip(token: str) -> str:
    return token.strip("`").rstrip(_TRAILING_PUNCT).lstrip("`")


def _is_test_path(token: str) -> bool:
    if not _PATH_TOKEN.match(token):
        return False
    bare = token.split("::", 1)[0]
    if bare.startswith("/") or ".." in bare.split("/"):
        return False
    return "/" in bare or bare.endswith(
        (".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")
    )


def parse_falsifier_command(text: str) -> ModelAcFalsifierCommand | None:
    """The test selector after the first pytest or JS test head, or None.

    Under pytest, consumes tokens while they are a test path, an allowlisted
    flag, or ``-k``/``-m`` with a plain expression. Under a JS head, only test
    paths are consumed; any flag or other token ends the selector (OMN-20332).
    The first token that is none of those ends the selector, which is how
    ``... -v selects no test`` and ``... -q in omnibase_internal`` parse to the
    selector without the prose after it. A selector with no test path is
    unrunnable: ``uv run pytest over the verifier tests`` names nothing.
    """
    # OMN-20332: the earliest head that names a path wins, so a JS mention in
    # prose ahead of a pytest command never hides the Python check.
    heads = sorted(
        (
            (match, is_pytest)
            for match, is_pytest in (
                (_PYTEST_HEAD.search(text), True),
                (_JS_TEST_HEAD.search(text), False),
            )
            if match is not None
        ),
        key=lambda pair: pair[0].start(),
    )
    for head, is_pytest in heads:
        parsed = _selector_after(text, head, is_pytest=is_pytest)
        if parsed is not None:
            return parsed
    return None


def _selector_after(
    text: str, head: re.Match[str], *, is_pytest: bool
) -> ModelAcFalsifierCommand | None:
    tokens = text[head.end() :].split()
    kept: list[str] = []
    paths: list[str] = []
    index = 0
    while index < len(tokens):
        raw = tokens[index]
        token = _strip(raw)
        if not is_pytest and token.startswith("-"):
            break
        if is_pytest and token in _SAFE_FLAGS:
            kept.append(token)
        elif is_pytest and token in _EXPR_FLAGS and index + 1 < len(tokens):
            value = tokens[index + 1]
            consumed = 1
            if value[:1] in "\"'" and not (len(value) > 1 and value[-1] == value[0]):
                closing = value[0]
                parts = [value]
                probe = index + 2
                while probe < len(tokens) and not parts[-1].endswith(closing):
                    parts.append(tokens[probe])
                    probe += 1
                value = " ".join(parts)
                consumed = probe - (index + 1)
            expr = value.strip("`").strip("\"'").rstrip(_TRAILING_PUNCT)
            if not _K_EXPR.match(expr):
                break
            kept.extend([token, expr if " " not in expr else f'"{expr}"'])
            index += consumed
        elif _is_test_path(token):
            paths.append(token)
            kept.append(token)
        else:
            break
        index += 1
        # a token that ended with sentence punctuation ends the selector
        if raw.rstrip("`") != token and raw.rstrip("`")[-1:] in ",.;:":
            break
    if not paths:
        return None
    hint = _REPO_HINT.search(text[head.end() :])
    return ModelAcFalsifierCommand(
        selector=" ".join(kept),
        first_path=paths[0].split("::", 1)[0],
        repo_hint=hint.group(1) if hint else None,
    )


def _falsifier_text(statement: str) -> str | None:
    match = _FALSIFIER_MARKER.match(statement)
    if match is None:
        return None
    text = statement[match.end() :].strip()
    return text or None


def actor_identities(actor: str) -> frozenset[str]:
    """OMN-17427: actor identities, including hostless names and lane tokens."""
    folded = actor.casefold().strip()
    if not folded:
        return frozenset()
    identities = {folded}
    if "@" in folded:
        identities.add(folded.rsplit("@", 1)[0].strip())
    identities.update(
        match.group(1).rstrip(punctuation)
        for match in re.finditer(r"\blane=(\S+)", folded)
    )
    identities.discard("")
    return frozenset(identities)


def self_accepting_actor(record: Mapping[str, Any]) -> str | None:
    """OMN-17427: name the accepting actor when it authored the binding."""
    accepted_by = str(record.get("accepted_by") or "").strip()
    proposed_by = str(record.get("proposed_by") or "").strip()
    if accepted_by and actor_identities(accepted_by) & actor_identities(proposed_by):
        return accepted_by
    return None


def is_accepted_binding(record: Mapping[str, Any]) -> bool:
    """OMN-17427: only an acceptance by another lane decides a binding."""
    return bool(str(record.get("accepted_by") or "").strip()) and (
        self_accepting_actor(record) is None
    )


def _accepted_labels(dod_items: Sequence[Any]) -> frozenset[str]:
    accepted: set[str] = set()
    for item in dod_items:
        if not isinstance(item, Mapping):
            continue
        records = item.get("ac_bindings")
        if not isinstance(records, list):
            continue
        for record in records:
            if (
                isinstance(record, Mapping)
                and is_accepted_binding(record)
                and isinstance(record.get("label"), str)
            ):
                accepted.add(str(record["label"]))
    return frozenset(accepted)


def _canonical_label(label: str) -> str:
    return label.strip().upper().replace("-", "").replace("_", "")


def _same_binding(
    independent: Mapping[str, Any], binding: Mapping[str, Any], label: str
) -> bool:
    """OMN-17427: does ``independent`` re-accept the very binding ``binding`` is?

    The same label, proposed by the same author, over the same criterion text.
    A record another author proposed on the label (the original ``occ-autobind``
    one) accepts that author's binding and nothing else.
    """
    other = independent.get("label")
    if not isinstance(other, str) or _canonical_label(other) != label:
        return False
    proposer = actor_identities(str(binding.get("proposed_by") or ""))
    if not proposer & actor_identities(str(independent.get("proposed_by") or "")):
        return False
    hashes = {
        bare_criterion_digest(record.get("criterion_hash"))
        for record in (independent, binding)
    }
    hashes.discard("")
    return len(hashes) <= 1


def self_accepted_bindings(
    dod_items: Sequence[Any], *, retired: frozenset[tuple[str, str]] = frozenset()
) -> tuple[str, ...]:
    """OMN-17427: every binding no second lane accepted, whatever else shares its label.

    A record whose ``accepted_by`` is its own author, or is absent, is reported
    unless another record re-accepts that same binding (same label, author and
    criterion text) by a different actor. Another record on the label, such as
    the original ``occ-autobind`` one, does not stand in for that acceptance.
    """
    return tuple(
        f"{item_id}:{label} accepted_by={shown}"
        for item_id, label, shown in _self_accepted_binding_records(dod_items)
        if (item_id, _canonical_label(label)) not in retired
    )


def _self_accepted_binding_records(
    dod_items: Sequence[Any],
) -> tuple[tuple[str, str, str], ...]:
    """Structured pre-retirement bindings, preserving display spelling and order."""
    records: list[tuple[str, str, Mapping[str, Any]]] = []
    for index, item in enumerate(dod_items):
        if not isinstance(item, Mapping):
            continue
        raw = item.get("ac_bindings")
        if not isinstance(raw, list):
            continue
        item_id = str(item.get("id") or f"dod_evidence[{index}]")
        records.extend(
            (item_id, label, record)
            for record in raw
            if isinstance(record, Mapping)
            and isinstance(label := record.get("label"), str)
        )
    independent = [record for _, _, record in records if is_accepted_binding(record)]
    bindings: list[tuple[str, str, str]] = []
    for item_id, label, record in records:
        accepted_by = self_accepting_actor(record)
        if accepted_by is None and str(record.get("accepted_by") or "").strip():
            continue
        canonical = _canonical_label(label)
        if any(_same_binding(other, record, canonical) for other in independent):
            continue
        shown = accepted_by or "<none>"
        bindings.append((item_id, label, shown))
    return tuple(bindings)


def _declared_criteria(contract: Mapping[str, Any]) -> list[tuple[str, str]]:
    requirements = contract.get("requirements")
    if not isinstance(requirements, list):
        return []
    found: list[tuple[str, str]] = []
    for requirement in requirements:
        if not isinstance(requirement, Mapping):
            continue
        acceptance = requirement.get("acceptance")
        if not isinstance(acceptance, list):
            continue
        for criterion in acceptance:
            if (
                isinstance(criterion, Mapping)
                and isinstance(criterion.get("id"), str)
                and isinstance(criterion.get("statement"), str)
            ):
                found.append((criterion["id"], criterion["statement"]))
    return found


def _declared_criterion_ids(contract: Mapping[str, Any]) -> list[str]:
    """OMN-20070: declared ids, including criteria without a string statement."""
    requirements = contract.get("requirements")
    if not isinstance(requirements, list):
        return []
    found: list[str] = []
    for requirement in requirements:
        if not isinstance(requirement, Mapping):
            continue
        acceptance = requirement.get("acceptance")
        if not isinstance(acceptance, list):
            continue
        for criterion in acceptance:
            if isinstance(criterion, Mapping) and isinstance(criterion.get("id"), str):
                found.append(criterion["id"])
    return found


def _declared_item_ids(dod_items: Sequence[Any]) -> set[str]:
    return {
        item["id"]
        for item in dod_items
        if isinstance(item, Mapping) and isinstance(item.get("id"), str)
    }


def unique_derived_id(label: str, taken: set[str]) -> str:
    """OMN-19267: a derived id no declared item carries.

    ``ac-falsifier-<label>`` unless the contract already declares that id, in
    which case ``-derived`` (then a counter) is appended. A derived item that
    shared a declared id was retired by any ``supersedes_dod_evidence`` marker
    aimed at the declared one, and a VERIFIED declared item answered for it in
    the verdict's id-keyed falsifier check. Neither may happen: the derived
    falsifier is the author's own check and its own result decides.
    """
    base = f"{DERIVED_ITEM_ID_PREFIX}{label.lower()}"
    if base not in taken:
        return base
    candidate = f"{base}-derived"
    counter = 2
    while candidate in taken:
        candidate = f"{base}-derived-{counter}"
        counter += 1
    return candidate


def derive_falsifier_items(
    contract: Mapping[str, Any],
    dod_items: Sequence[Any],
    *,
    repo_candidates: Sequence[str],
    path_exists: Callable[[str, str], bool],
    declared_runner: Callable[[str, str], str | None],
) -> tuple[list[dict[str, Any]], ModelDodAcceptanceSummary]:
    """One executable evidence item per accepted, runnable criterion falsifier.

    ``repo_candidates`` are the repository directory names the contract's own
    PR-bound items name, in contract order. ``path_exists(repo, path)`` says
    whether a clone holds the selector's first path; the repo that holds it
    runs it, and when none does the first candidate runs it and fails visibly.
    ``declared_runner(repo, first_path)`` supplies that repository's test runner
    prefix for the selector's first path (a bare Python form depends on it);
    a repository that declares none is reported for the collector to fail.
    """
    # Lazy import: the resolver uses the structured pre-retirement helpers here.
    from omnimarket.nodes.node_dod_verify.services.ac_binding_retirements import (
        resolve_retirements,
    )

    resolution = resolve_retirements(dod_items)
    retired = resolution.pairs
    accepted = _accepted_labels(dod_items)
    taken_ids = _declared_item_ids(dod_items)
    items: list[dict[str, Any]] = []
    unrunnable: list[str] = []
    undeclared_runner: list[tuple[str, str]] = []
    declared = 0
    for label, statement in _declared_criteria(contract):
        if label not in accepted:
            continue
        falsifier = _falsifier_text(statement)
        if falsifier is None:
            continue
        declared += 1
        parsed = parse_falsifier_command(falsifier)
        if parsed is None:
            unrunnable.append(label)
            continue
        # The repository the author named ('... in omnibase_internal') is tried
        # first, but only a repository whose clone actually holds the selector's
        # path can win on the strength of that name: a hint at a repository the
        # verifier cannot reach (one cloned outside $OMNI_HOME) must not turn a
        # reachable-only-by-the-author test into a spurious FAILED.
        searched = list(repo_candidates)
        if parsed.repo_hint is not None:
            searched = [
                parsed.repo_hint,
                *(r for r in searched if r != parsed.repo_hint),
            ]
        holder = next((r for r in searched if path_exists(r, parsed.first_path)), None)
        if holder is not None:
            repo = holder
        elif parsed.repo_hint is None and repo_candidates:
            # No hint and no clone holds the path: mint against the first
            # repository the contract names so the missing test FAILS visibly.
            repo = repo_candidates[0]
        else:
            unrunnable.append(label)
            continue
        runner = declared_runner(repo, parsed.first_path)
        if runner is None:
            # OMN-20332: no declared runner means a named failure, never a guess.
            undeclared_runner.append((label, repo))
            continue
        command = f"{runner} {parsed.selector}"
        item_id = unique_derived_id(label, taken_ids)
        taken_ids.add(item_id)
        items.append(
            {
                "id": item_id,
                "description": (
                    f"{label} falsifier, run from the ticket's own accepted "
                    f"criterion: {command}"
                ),
                "source": "generated",
                "checks": [
                    {
                        "check_type": "test_passes",
                        "check_value": command,
                        "cwd": "${OMNI_HOME}/" + repo,
                    }
                ],
                "binds_ac": [label],
            }
        )
    bound_labels: set[str] = set()
    for item in [*dod_items, *items]:
        if not isinstance(item, Mapping):
            continue
        binds_ac = item.get("binds_ac")
        if isinstance(binds_ac, list):
            bound_labels.update(
                _canonical_label(label)
                for label in binds_ac
                if isinstance(label, str)
                and (item.get("id"), _canonical_label(label)) not in retired
            )
    # OMN-26934: a criterion bound as delivered by another change is bound here;
    # the Done write holds the ticket until that change merges.
    bound_labels.update(
        _canonical_label(entry.label) for entry in delivered_by_entries(dod_items)
    )
    # OMN-26963: a contract whose ``delivers`` names criteria is held to those
    # only; the ticket closer still needs every criterion bound before Done.
    delivered = {_canonical_label(label) for label in contract_delivers(contract)}
    unbound_criteria = tuple(
        label
        for label in dict.fromkeys(_declared_criterion_ids(contract))
        if _canonical_label(label) not in bound_labels
        and (not delivered or _canonical_label(label) in delivered)
    )
    summary = ModelDodAcceptanceSummary(
        declared_falsifier_count=declared,
        runnable_count=len(items),
        unrunnable_labels=tuple(unrunnable),
        undeclared_runner=tuple(undeclared_runner),
        derived_item_ids=tuple(str(item["id"]) for item in items),
        self_accepted_bindings=self_accepted_bindings(dod_items, retired=retired),
        retired_bindings=resolution.applied_summaries,
        refused_retirements=resolution.refused,
        unbound_criteria=unbound_criteria,
        declared_criteria=tuple(dict.fromkeys(_declared_criterion_ids(contract))),
    )
    return items, summary
