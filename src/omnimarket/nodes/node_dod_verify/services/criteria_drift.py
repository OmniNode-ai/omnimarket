# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Compare a ticket contract's pinned criteria with the live ticket (OMN-20858).

A contract's ``ac_bindings`` pin each binding to the hash of the criterion text it
was accepted against. ``onex_change_control`` refuses a binding whose pin no longer
matches the live text (``ac_binding_stale_hash``, ``validation/ac_binding_acceptance.py``
``_stale_pins`` at lines 696-730, and ``ac_requirements_stale_pin``, ``serialization/
ac_requirements.py`` lines 397-411), so the closer can hold a ticket whose criterion
changed after acceptance (OMN-18330, omnibase_infra#3497). Until this module dod_verify
never read the live ticket, so verify and the closer disagreed.

The hash is the change-control hash, not a second definition: ``criterion_hash`` and
``criteria_by_label`` here are :mod:`omnimarket.occ_contract_pin`, a byte-for-byte port
of ``onex_change_control`` ``src/onex_change_control/validation/ac_criteria.py`` at
``ab4be01b`` (unchanged on its ``dev`` since). Whitespace runs collapse to one space and
nothing else is normalised, so a wording change, a negation or a changed threshold is a
different hash and a re-flowed paragraph is not.

The rules reproduce the change-control gate's, and name where they diverge:

* A binding is stale when its pinned hash is not the live text's hash. A label already
  pinned to the live text by an independently accepted record is re-accepted, and the
  older record beside it (which an append-only contract cannot remove) is not reported
  (``_labels_pinned_to_current_text``). A retired ``(item, label)`` pair is not a pin.
* A record carrying no hash is not comparable and is ignored, where the change-control
  gate reads an absent pin as stale: dod_verify must keep verifying the legacy contracts
  it verified before, so only a pin that exists can drift.
* Two live criteria that resolve to one label with different text are ambiguous and
  refuse. This is stricter than ``ac_requirements_duplicate_label``, where a pin equal to
  the hash of the text the reader resolved arbitrates: here a verdict that rests on one of
  two sentences under one label would not say which, so the ticket must make the label
  unique. Duplicates count only within the reading pass that resolved the label, so a
  verdict line written below the criteria block (the sanctioned place) is not one.
* The pins are hashes, so they do not see the statement a change writes beside them. Where
  the caller holds the base contract, an acceptance statement the change adds or edits under
  a label the ticket carries must hold the ticket's text for it (``restated``): the text
  without its label and its falsifier clause, markdown marks, line breaks and letter case
  aside. A statement the base already wrote, and one under a label the ticket lacks, are not
  judged. The falsifier clause itself is not compared. The local Done gate holds no base
  contract and judges a merged one, so it judges every statement the contract writes (OMN-28633).
* A label the contract claims and the ticket lacks is deleted; a labelled criterion the
  ticket carries and the contract never claimed is added. Both are reported, never
  silently ignored.

Nothing here reads Linear. The reader is injected as :class:`ProtocolDodTicketCriteriaReader`
and the check engages only for a contract that records criteria at all.
"""

from __future__ import annotations

import copy
import hashlib
import re
from collections.abc import Collection, Mapping, Sequence
from typing import Any, Protocol, runtime_checkable

from omnimarket.enums.enum_criteria_drift_kind import EnumCriteriaDriftKind
from omnimarket.models.model_criteria_drift import (
    ModelCriteriaAmendment,
    ModelCriteriaAmendmentEntry,
    ModelCriteriaCheck,
    ModelCriterionDrift,
)
from omnimarket.models.model_criteria_pins import (
    ModelCriteriaPins,
    ModelCriterionClaim,
    ModelCriterionPin,
    ModelCriterionStatement,
    bare_criterion_digest,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_state import (
    EnumEvidenceCheckStatus,
    ModelEvidenceCheckResult,
)
from omnimarket.nodes.node_dod_verify.models.model_ticket_criteria_read import (
    ModelTicketCriteriaRead,
)
from omnimarket.nodes.node_dod_verify.services.ac_binding_retirements import (
    resolve_retirements,
)
from omnimarket.nodes.node_dod_verify.services.ac_delivered_by import (
    contract_delivers,
    delivered_by_entries,
)
from omnimarket.nodes.node_dod_verify.services.ac_falsifier_checks import (
    _canonical_label as _retirement_label,
)
from omnimarket.nodes.node_dod_verify.services.ac_falsifier_checks import (
    is_accepted_binding,
)
from omnimarket.occ_contract_pin import (
    acceptance_criteria_items,
    canonical_ac_label,
    criteria_by_label,
    criterion_hash,
    item_text,
    normalise_criterion,
)

__all__ = [
    "ProtocolDodTicketCriteriaReader",
    "compare_criteria",
    "criteria_revision",
    "doubled_labels",
    "evaluate_criteria",
    "extract_criteria_pins",
    "invalidate_drifted_results",
    "merge_criteria_pins",
    "rebind_command",
    "rebind_contract",
    "requirements_by_label",
]


def rebind_command(ticket_id: str) -> str:
    """The command that rewrites a contract's acceptance ids from the live ticket (OMN-17372)."""
    return (
        "uv run python -m omnimarket.nodes.node_dod_verify rebind-criteria "
        f"--ticket-id {ticket_id} --contract-path <contract.yaml> --write"
    )


def rebind_contract(contract: Mapping[str, Any], description: str) -> dict[str, Any]:
    """A copy of ``contract`` whose requirements' acceptance ids are the live ticket's.

    An id the ticket no longer carries is dropped, an id the ticket carries and the
    contract lacks is added with the live text, and a kept id takes the live text.
    Only ``requirements[].acceptance`` moves: a ``dod_evidence`` binding pins a hash a
    second lane accepted, so it is never rewritten here and stays unproven until
    re-accepted (a binding of a dropped id is retired with ``supersedes_ac_binding``).
    """
    live = criteria_by_label(description)
    order = {label: index for index, label in enumerate(live)}
    rebound = copy.deepcopy(dict(contract))
    requirements = rebound.get("requirements")
    if not isinstance(requirements, list):
        requirements = []
        rebound["requirements"] = requirements
    seen: set[str] = set()
    lists: list[list[Any]] = []
    for requirement in requirements:
        acceptance = (
            requirement.get("acceptance") if isinstance(requirement, dict) else None
        )
        if not isinstance(acceptance, list):
            continue
        kept: list[Any] = []
        for entry in acceptance:
            raw = entry.get("id") if isinstance(entry, dict) else None
            label = canonical_ac_label(raw) if isinstance(raw, str) else ""
            if not label:
                kept.append(entry)
            elif label in live:
                seen.add(label)
                entry["id"] = label
                entry["statement"] = live[label]
                kept.append(entry)
        acceptance[:] = kept
        lists.append(acceptance)
    missing = [label for label in live if label not in seen]
    if missing and not lists:
        block: list[Any] = []
        requirements.append(
            {
                "id": "req-transcribed-acceptance-criteria",
                "statement": "transcribed from the live ticket",
                "acceptance": block,
            }
        )
        lists.append(block)
    for label in missing:
        lists[0].append({"id": label, "statement": live[label]})
    for acceptance in lists:
        acceptance.sort(
            key=lambda e: order.get(
                canonical_ac_label(e["id"])
                if isinstance(e, dict) and isinstance(e.get("id"), str)
                else "",
                len(order),
            )
        )
    return rebound


_LIST_LINE_RE = re.compile(r"^[ \t]*(?:[-*+]|\d+[.)])[ \t]+")
_LABEL_THEN_WORD_RE = re.compile(
    r"^[\s>*_+-]*(?:\*\*)?\s*(?:AC|DOD)[-_ .]?\d+[a-zA-Z]?\b[*_ \t]*[A-Za-z0-9]",
    re.IGNORECASE,
)


def _without_prose_label_lines(description: str) -> str:
    """``description`` with prose lines that merely open with a label blanked (OMN-26992).

    ``AC10 is added. ...`` and ``AC12 narrows AC4. ...`` are amendment sentences, not
    criteria; read as criteria they became a second text under AC10 and AC12. A list item
    is never blanked, and a line that labels itself as a criterion puts a separator right
    after the label (``AC10:``, ``AC10 --``, ``**AC10**``), so a word straight after the
    label marks prose. The ported readers stay byte-identical to upstream; this runs first.
    """
    return "\n".join(
        ""
        if not _LIST_LINE_RE.match(line) and _LABEL_THEN_WORD_RE.match(line)
        else line
        for line in description.splitlines()
    )


_LINK_RE = re.compile(r"\[([^\]]*)\]\((?:<[^>]*>|[^)]*)\)")
_MARK_RE = re.compile(r"[`*\\]")
_OWN_LABEL_RE = re.compile(
    r"^[\s>_+-]*(?:ac|dod)[-_ .]?\d+[a-z]?(?![a-z0-9])[\s_:.)\]\u2013\u2014-]*"
)
_FALSIFIER_RE = re.compile(
    r"(?:\s(?:--|-|\u2013|\u2014)\s*|\s*\(|[.;]\s+)falsifier\s*[:\u2013\u2014].*$"
)


def _comparable(text: str) -> str:
    """``text`` without link targets, markdown marks, line breaks or letter case."""
    return " ".join(_MARK_RE.sub("", _LINK_RE.sub(r"\1", text)).split()).casefold()


def _holds(statement: str, criterion: str) -> bool:
    """True when ``statement`` contains the criterion's text, its label and falsifier aside."""
    whole = _comparable(criterion)
    claim = _FALSIFIER_RE.sub("", _OWN_LABEL_RE.sub("", whole)).rstrip(" .;,")
    return (claim or whole) in _comparable(statement)


@runtime_checkable
class ProtocolDodTicketCriteriaReader(Protocol):
    """Reads the live ticket body; one read, readable or not."""

    def read(self, ticket_id: str) -> ModelTicketCriteriaRead: ...


def extract_criteria_pins(
    contract: Mapping[str, Any], dod_items: Sequence[Any]
) -> ModelCriteriaPins | None:
    """The criteria a ticket contract recorded, or None when it records none.

    A contract that carries neither an ``ac_bindings`` record nor a ``requirements``
    acceptance id has nothing to drift from: its ``binds_ac`` entries alone claim a
    label but record no revision, so reading the ticket for it would refuse every
    legacy contract the verifier verified before this check.
    """
    resolution = resolve_retirements(dod_items)
    retired = resolution.pairs
    retired_if_absent = frozenset(
        (entry.item, _retirement_label(entry.label))
        for entry in resolution.retired_if_absent
    )
    labels: list[str] = []
    declared: list[str] = []
    statements: dict[tuple[str, str], None] = {}
    bindings: list[ModelCriterionPin] = []
    claims: dict[tuple[str, str], str] = {}
    engaged = False

    def note(label: str) -> None:
        if label and label not in labels:
            labels.append(label)

    def claim(item_id: str, raw: str) -> None:
        label = canonical_ac_label(raw)
        if label:
            claims.setdefault((item_id, label), _retirement_label(raw))

    requirements = contract.get("requirements")
    for requirement in requirements if isinstance(requirements, list) else ():
        acceptance = (
            requirement.get("acceptance") if isinstance(requirement, Mapping) else None
        )
        for criterion in acceptance if isinstance(acceptance, list) else ():
            if isinstance(criterion, Mapping) and isinstance(criterion.get("id"), str):
                engaged = True
                note(canonical_ac_label(criterion["id"]))
                if canonical_ac_label(criterion["id"]) not in declared:
                    declared.append(canonical_ac_label(criterion["id"]))
                label = canonical_ac_label(criterion["id"])
                statement = criterion.get("statement")
                if label and isinstance(statement, str) and statement.split():
                    statements[label, " ".join(statement.split())] = None

    for index, item in enumerate(dod_items):
        if not isinstance(item, Mapping):
            continue
        item_id = str(item.get("id") or f"dod_evidence[{index}]")
        binds = item.get("binds_ac")
        for claimed in binds if isinstance(binds, list) else ():
            if isinstance(claimed, str):
                note(canonical_ac_label(claimed))
                claim(item_id, claimed)
        records = item.get("ac_bindings")
        for record in records if isinstance(records, list) else ():
            if not isinstance(record, Mapping) or not isinstance(
                record.get("label"), str
            ):
                continue
            engaged = True
            label = canonical_ac_label(record["label"])
            note(label)
            claim(item_id, record["label"])
            pinned = bare_criterion_digest(record.get("criterion_hash"))
            if (
                not label
                or not pinned
                or (item_id, _retirement_label(record["label"])) in retired
            ):
                continue
            bindings.append(
                ModelCriterionPin(
                    item_id=item_id,
                    label=label,
                    criterion_hash=pinned,
                    accepted=is_accepted_binding(record),
                )
            )
    # OMN-26934: a criterion bound as delivered by another change is claimed, so
    # it is neither ADDED nor DELETED; it carries no pin, so it cannot go stale.
    for entry in delivered_by_entries(dod_items):
        engaged = True
        note(canonical_ac_label(entry.label))
        claim(entry.item_id, entry.label)
    if not engaged:
        return None
    every = tuple(
        ModelCriterionClaim(item_id=item_id, label=label) for item_id, label in claims
    )
    return ModelCriteriaPins(
        bindings=tuple(bindings),
        known_labels=tuple(labels),
        declared_labels=tuple(declared),
        delivers=tuple(
            dict.fromkeys(
                label
                for label in map(canonical_ac_label, contract_delivers(contract))
                if label
            )
        ),
        statements=tuple(
            ModelCriterionStatement(label=label, text=text)
            for label, text in statements
        ),
        claims=every,
        retired=tuple(
            c for c in every if (c.item_id, claims[c.item_id, c.label]) in retired
        ),
        retired_if_absent=tuple(
            c
            for c in every
            if (c.item_id, claims[c.item_id, c.label]) in retired_if_absent
        ),
    )


def merge_criteria_pins(
    parts: Sequence[tuple[str, ModelCriteriaPins]],
) -> ModelCriteriaPins | None:
    """OMN-20886: one set of pins over every contract a ticket engages.

    A ticket whose criteria span repositories has one contract per repository,
    and the live ticket carries the criteria of all of them. Compared with only
    one repository's pins, every criterion another repository declares reads as
    ADDED. The union is taken the way the DurableEvidenceGate unions bindings.

    A single part is returned as it is. With several, each item id is prefixed
    ``<name>:`` so it matches the verdict's repository-qualified evidence ids
    and two contracts that reuse an item id stay apart.
    """
    if not parts:
        return None
    if len(parts) == 1:
        return parts[0][1]

    def qualify(name: str, item_id: str) -> str:
        return f"{name}:{item_id}"

    def claims(
        name: str, items: tuple[ModelCriterionClaim, ...]
    ) -> tuple[ModelCriterionClaim, ...]:
        return tuple(
            ModelCriterionClaim(item_id=qualify(name, c.item_id), label=c.label)
            for c in items
        )

    def labels(selected: Sequence[tuple[str, ...]]) -> tuple[str, ...]:
        return tuple(dict.fromkeys(label for group in selected for label in group))

    return ModelCriteriaPins(
        bindings=tuple(
            ModelCriterionPin(
                item_id=qualify(name, b.item_id),
                label=b.label,
                criterion_hash=b.criterion_hash,
                accepted=b.accepted,
            )
            for name, pins in parts
            for b in pins.bindings
        ),
        known_labels=labels([pins.known_labels for _, pins in parts]),
        declared_labels=labels([pins.declared_labels for _, pins in parts]),
        # OMN-26963: one contract delivering every criterion widens the union.
        delivers=(
            labels([pins.delivers for _, pins in parts])
            if all(pins.delivers for _, pins in parts)
            else ()
        ),
        statements=tuple(
            dict.fromkeys(s for _, pins in parts for s in pins.statements)
        ),
        claims=tuple(c for name, pins in parts for c in claims(name, pins.claims)),
        retired=tuple(c for name, pins in parts for c in claims(name, pins.retired)),
        retired_if_absent=tuple(
            c for name, pins in parts for c in claims(name, pins.retired_if_absent)
        ),
    )


def _unretired_claims(pins: ModelCriteriaPins, label: str) -> tuple[str, ...]:
    """Items that still claim ``label`` once every retirement of it is applied."""
    retired = {*pins.retired, *pins.retired_if_absent}
    return tuple(
        dict.fromkeys(
            c.item_id for c in pins.claims if c.label == label and c not in retired
        )
    )


def _retired_criteria(
    pins: ModelCriteriaPins, live_labels: frozenset[str]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Deleted criteria every claim of which is retired, and the items left claiming
    nothing else (OMN-18406).

    A label the requirements still declare is not retired: that block is editable,
    so the declaration of a criterion the ticket dropped is removed, not retired.
    """
    labels = tuple(
        label
        for label in dict.fromkeys(c.label for c in pins.claims)
        if label not in live_labels
        and label not in pins.declared_labels
        and not _unretired_claims(pins, label)
    )
    by_item: dict[str, set[str]] = {}
    for c in pins.claims:
        by_item.setdefault(c.item_id, set()).add(c.label)
    items = tuple(
        item_id for item_id, claimed in by_item.items() if claimed <= set(labels)
    )
    return labels, items


def requirements_by_label(description: str) -> dict[str, list[str]]:
    """Every distinct normalised text per label, in reading order."""
    description = _without_prose_label_lines(description)
    variants: dict[str, list[str]] = {}

    def add(text: str) -> None:
        label = canonical_ac_label(text) if text else ""
        if not label:
            return
        normalised = normalise_criterion(text)
        bucket = variants.setdefault(label, [])
        if normalised not in bucket:
            bucket.append(normalised)

    # The same two passes as ``criteria_by_label``: the criteria sections first,
    # then any labelled line they missed, for a label they did not resolve.
    for item in acceptance_criteria_items(description):
        add(item)
    in_sections = set(variants)
    for raw in description.splitlines():
        text = item_text(raw)
        if text and canonical_ac_label(text) not in in_sections:
            add(text)
    return variants


def doubled_labels(description: str) -> tuple[str, ...]:
    """The labels ``description`` carries with more than one text: what ``compare_criteria`` refuses (OMN-28357)."""
    return tuple(
        label
        for label, texts in requirements_by_label(description).items()
        if len(texts) > 1
    )


def criteria_revision(description: str) -> str:
    """The revision of a ticket's labelled criteria: a digest over every label and hash.

    Only the criteria feed it, so an edit to anything else in the body leaves it
    unchanged, and an edit to any criterion (or a second text under one label)
    moves it.
    """
    lines = sorted(
        f"{label}\t{criterion_hash(text)}"
        for label, texts in requirements_by_label(description).items()
        for text in texts
    )
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def compare_criteria(
    pins: ModelCriteriaPins,
    ticket_id: str,
    description: str,
    *,
    base_statements: Collection[ModelCriterionStatement] | None = None,
) -> tuple[tuple[ModelCriterionDrift, ...], ModelCriteriaAmendment | None]:
    """Every drift between the pins and the live description, and the amendment for it.

    ``base_statements`` are the base contract's acceptance statements, empty when the
    change brings the contract, or when every statement is to be judged. None says the
    caller does not hold the base contract, and no statement is judged.
    """
    description = _without_prose_label_lines(description)
    resolved = criteria_by_label(description)
    variants = requirements_by_label(description)
    live_hash = {label: criterion_hash(text) for label, text in resolved.items()}
    by_label: dict[str, list[ModelCriterionPin]] = {}
    for pin in pins.bindings:
        by_label.setdefault(pin.label, []).append(pin)

    written = (
        () if base_statements is None else set(pins.statements) - set(base_statements)
    )
    restated = {
        s.label
        for s in written
        if s.label in variants
        and not any(_holds(s.text, text) for text in variants[s.label])
    }

    drift: list[ModelCriterionDrift] = []
    retired_labels, _ = _retired_criteria(pins, frozenset(resolved))
    ordered = list(dict.fromkeys([*pins.known_labels, *by_label, *resolved, *variants]))
    for label in ordered:
        label_pins = by_label.get(label, [])
        if label not in resolved:
            if label in retired_labels:
                continue
            if label in pins.known_labels or label_pins:
                drift.append(
                    ModelCriterionDrift(
                        kind=EnumCriteriaDriftKind.DELETED,
                        label=label,
                        # Every binding record is also a claim, so the claims
                        # left unretired name every item still holding the label.
                        item_ids=_unretired_claims(pins, label),
                        pinned_hash=label_pins[0].criterion_hash
                        if label_pins
                        else None,
                    )
                )
            continue
        live_retired = tuple(
            dict.fromkeys(c.item_id for c in pins.retired_if_absent if c.label == label)
        )
        if live_retired:
            drift.append(
                ModelCriterionDrift(
                    kind=EnumCriteriaDriftKind.RETIRED_LIVE,
                    label=label,
                    item_ids=live_retired,
                    live_hash=live_hash[label],
                )
            )
        current = live_hash[label]
        if label in restated:
            drift.append(
                ModelCriterionDrift(
                    kind=EnumCriteriaDriftKind.RESTATED,
                    label=label,
                    live_hash=current,
                )
            )
        if len(variants.get(label, [])) > 1:
            drift.append(
                ModelCriterionDrift(
                    kind=EnumCriteriaDriftKind.DUPLICATE_LABEL,
                    label=label,
                    item_ids=tuple(dict.fromkeys(p.item_id for p in label_pins)),
                    pinned_hash=label_pins[0].criterion_hash if label_pins else None,
                    live_hash=current,
                )
            )
            continue
        if label not in pins.known_labels and not label_pins:
            # OMN-26963: a criterion the contract's delivers field leaves out is
            # another change's to bind, not drift of this one.
            if pins.delivers and label not in pins.delivers:
                continue
            drift.append(
                ModelCriterionDrift(
                    kind=EnumCriteriaDriftKind.ADDED, label=label, live_hash=current
                )
            )
            continue
        stale = [p for p in label_pins if p.criterion_hash != current]
        re_accepted = any(
            p.criterion_hash == current and p.accepted for p in label_pins
        )
        if stale and not re_accepted:
            drift.append(
                ModelCriterionDrift(
                    kind=EnumCriteriaDriftKind.EDITED,
                    label=label,
                    item_ids=tuple(dict.fromkeys(p.item_id for p in stale)),
                    pinned_hash=stale[0].criterion_hash,
                    live_hash=current,
                )
            )

    if not drift:
        return (), None
    revision = criteria_revision(description)

    def entries(kind: EnumCriteriaDriftKind) -> tuple[ModelCriteriaAmendmentEntry, ...]:
        return tuple(
            ModelCriteriaAmendmentEntry(
                label=d.label,
                item_ids=d.item_ids,
                from_hash=d.pinned_hash,
                to_hash=d.live_hash,
            )
            for d in drift
            if d.kind is kind
        )

    return tuple(drift), ModelCriteriaAmendment(
        ticket_id=ticket_id,
        criteria_revision=revision,
        rebind=entries(EnumCriteriaDriftKind.EDITED),
        retire=entries(EnumCriteriaDriftKind.DELETED),
        add=entries(EnumCriteriaDriftKind.ADDED),
        disambiguate=entries(EnumCriteriaDriftKind.DUPLICATE_LABEL),
        restate=entries(EnumCriteriaDriftKind.RESTATED),
    )


def evaluate_criteria(
    pins: ModelCriteriaPins,
    ticket_id: str,
    before: ModelTicketCriteriaRead,
    after: ModelTicketCriteriaRead,
    *,
    base_statements: Collection[ModelCriterionStatement] | None = None,
) -> ModelCriteriaCheck:
    """Compare the pins with the ticket read before the checks ran and again after.

    Either read being unreadable refuses; the revision moving between them refuses,
    because the checks then ran against a criterion that was not the one the verdict
    would name. The comparison itself uses the read taken before the checks.
    """
    unavailable = before.unavailable_reason or after.unavailable_reason
    if before.description is None or after.description is None:
        return ModelCriteriaCheck(
            unavailable_reason=unavailable or "ticket unreadable",
            known_labels=pins.known_labels,
        )
    drift, amendment = compare_criteria(
        pins, ticket_id, before.description, base_statements=base_statements
    )
    revision = criteria_revision(before.description)
    revision_after = criteria_revision(after.description)
    retired_labels, retired_items = _retired_criteria(
        pins, frozenset(criteria_by_label(before.description))
    )
    return ModelCriteriaCheck(
        criteria_revision=revision,
        drift=drift,
        amendment=amendment,
        changed_during_verification=revision != revision_after,
        revision_after=revision_after,
        known_labels=pins.known_labels,
        live_labels=tuple(criteria_by_label(before.description)),
        retired_labels=retired_labels,
        retired_item_ids=retired_items,
    )


def invalidate_drifted_results(
    results: Sequence[ModelEvidenceCheckResult], check: ModelCriteriaCheck | None
) -> list[ModelEvidenceCheckResult]:
    """Results whose PASS rests on a criterion that moved stop counting.

    A VERIFIED result that binds an invalidated label becomes SKIPPED and says why;
    nothing else changes, so a FAILED result still fails the verdict and an unbound
    result is untouched.

    OMN-18406: a result of an item that claims only criteria the ticket deleted and
    a ``supersedes_ac_binding`` entry retired becomes SKIPPED whatever its status.
    It settles no criterion the ticket carries, so neither its pass nor its red
    counts; a superseded result keeps its own status.
    """
    if check is None or not (check.invalidated_labels or check.retired_item_ids):
        return list(results)
    invalidated = check.invalidated_labels
    retired_items = frozenset(check.retired_item_ids)
    out: list[ModelEvidenceCheckResult] = []
    for result in results:
        bound = {canonical_ac_label(label) for label in result.binds_ac}
        if (
            result.evidence_id.split("::", 1)[0] in retired_items
            and result.status is not EnumEvidenceCheckStatus.SUPERSEDED
        ):
            out.append(
                result.model_copy(
                    update={
                        "status": EnumEvidenceCheckStatus.SKIPPED,
                        "message": (
                            "CRITERION_RETIRED: this item claims only criteria "
                            "the ticket no longer carries (retired: "
                            f"{', '.join(check.retired_labels)}), and a "
                            "supersedes_ac_binding entry retired every claim; it "
                            "does not count. "
                            f"{result.message or ''}"
                        ).strip(),
                    }
                )
            )
        elif result.status is EnumEvidenceCheckStatus.VERIFIED and bound & invalidated:
            moved = ", ".join(sorted(bound & invalidated))
            out.append(
                result.model_copy(
                    update={
                        "status": EnumEvidenceCheckStatus.SKIPPED,
                        "message": (
                            f"CRITERIA_DRIFT: this check passed, but it binds {moved}, "
                            "whose criterion on the ticket is no longer the one it was "
                            "accepted against; the pass does not count until a second "
                            f"lane re-accepts it. {result.message or ''}"
                        ).strip(),
                    }
                )
            )
        else:
            out.append(result)
    return out
