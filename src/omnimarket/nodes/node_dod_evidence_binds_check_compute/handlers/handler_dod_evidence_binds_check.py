# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Refuse a new or changed dod_evidence item that binds no criterion the contract lists (OMN-20032).

repo-evidence dod-verify refuses such an item only once the pull request is open. This check
runs the same refusal at authoring time. An item is judged when it is absent from the base
version of its contract or differs from the base item with the same id. It is refused when
``binds_ac`` is empty or missing, or names a label no ``requirements[].acceptance[].id`` lists
and no item retires for it through ``supersedes_ac_binding``.
An item scoped ``local_done_gate`` is unbound by design: it is refused when it carries ``binds_ac``
(OMN-28140, the hosted refusal of OMN-22403) and is otherwise not judged; so is an unbound
item whose every check is a ``command`` (the hosted deploy-gate probe). Those exemptions are
per item: a diff whose new or changed items bind nothing that runs hosted (every one exempt, or
bound but scoped ``local_done_gate``) is refused as a whole, naming the item ids and the listed
criterion labels (OMN-19998).

The result also names every judged entry with one answer taken from the branch that decided it
(OMN-28620); the violations are unchanged by it.

A change whose only evidence change withdraws claims the live ticket does not carry
(``withdrawal_only_contract``, OMN-28192) is not refused: the caller passes the ticket text it
read, and without it the change is judged as any other.

The node's command passes through ``run_command``: ``--judge`` reads one request as JSON on
standard input and writes the result, the judged entries and their answers included, as JSON; it
reads no file. Any other arguments go to the file check.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from omnimarket.models.model_binds_entry_answer import (
    EnumBindsAnswer,
    ModelBindsEntryAnswer,
)
from omnimarket.nodes.node_dod_evidence_binds_check_compute.adapters.readers import (
    git_show,
    read_file,
)
from omnimarket.nodes.node_dod_evidence_binds_check_compute.models.model_binds_check import (
    ModelBindsCheckRequest,
    ModelBindsCheckResult,
)
from omnimarket.nodes.node_dod_verify.services.ac_binding_retirements import (
    resolve_retirements,
)
from omnimarket.nodes.node_dod_verify.services.criteria_ticket_read import (
    BusTicketReader,
)
from omnimarket.nodes.node_dod_verify.services.scoped_item_binding import (
    scoped_item_binding_violation,
)
from omnimarket.occ_contract_pin import criteria_by_label

_UNBOUND_SCOPE = "local_done_gate"


def _load(text: str | None) -> dict[str, Any]:
    if not text:
        return {}
    doc = yaml.safe_load(text)
    return doc if isinstance(doc, dict) else {}


def _labels(doc: dict[str, Any]) -> set[str]:
    return {
        str(a.get("id"))
        for r in doc.get("requirements") or []
        for a in (r.get("acceptance") or [])
        if isinstance(a, dict)
    }


def _is_deploy_probe(item: dict[str, Any]) -> bool:
    """An item whose every check is a ``command``: the hosted deploy-gate probe, bound to nothing by design."""
    checks = item.get("checks") or []
    return bool(checks) and all(
        isinstance(c, dict) and c.get("check_type") == "command" for c in checks
    )


def _retired(doc: dict[str, Any]) -> set[tuple[str, str]]:
    """The (item id, label) pairs some item retires through ``supersedes_ac_binding``."""
    return {
        (str(r.get("item")), str(r.get("label")))
        for i in doc.get("dod_evidence") or []
        if isinstance(i, dict)
        for r in (i.get("supersedes_ac_binding") or [])
        if isinstance(r, dict)
    }


def withdrawal_only_contract(
    head_text: str, base_text: str | None, ticket_text: str | None
) -> bool:
    """Whether the only evidence change withdraws claims the live ticket does not carry.

    Every new or changed item may differ from the base only by appended
    ``supersedes_ac_binding`` entries (a new carrier binds nothing), none is removed,
    ``delivers`` gains no label, and every appended entry passes the retirement rules,
    or waits only on the criteria check's reading that its label is gone. An unread
    ticket or a contract with no base answers False.
    """
    if base_text is None or ticket_text is None:
        return False
    head, base = _load(head_text), _load(base_text)
    before = {
        i.get("id"): i for i in base.get("dod_evidence") or [] if isinstance(i, dict)
    }
    items = [i for i in head.get("dod_evidence") or [] if isinstance(i, dict)]
    if set(before) - {i.get("id") for i in items}:
        return False
    if set(head.get("delivers") or []) - set(base.get("delivers") or []):
        return False
    added: list[tuple[str, str, str]] = []
    for item in items:
        old = before.get(item.get("id"))
        if old == item:
            continue
        entries = item.get("supersedes_ac_binding") or []
        kept = (old or {}).get("supersedes_ac_binding") or []
        if old is None:
            if item.get("binds_ac") or item.get("ac_bindings"):
                return False
        elif {**item, "supersedes_ac_binding": None} != {
            **old,
            "supersedes_ac_binding": None,
        }:
            return False
        if len(entries) <= len(kept) or entries[: len(kept)] != kept:
            return False
        if not all(isinstance(e, dict) for e in entries):
            return False
        added += [
            (str(item.get("id")), str(e.get("item")), str(e.get("label")))
            for e in entries[len(kept) :]
        ]
    resolution = resolve_retirements(items)
    passing = {
        (e.carried_by, e.item, e.label)
        for e in (*resolution.applied, *resolution.retired_if_absent)
    }
    carried = {label.upper() for label in criteria_by_label(ticket_text)}
    return bool(added) and all(
        entry in passing and entry[2].strip().upper() not in carried for entry in added
    )


def _exempt_answer(
    nothing_hosted: bool, hosted_bound: bool, probe: bool
) -> EnumBindsAnswer:
    """An exempt item, by the whole-diff branch: refused, beside a hosted proof, or neither."""
    if nothing_hosted:
        return EnumBindsAnswer.NO_HOSTED_PROOF
    if probe and hosted_bound:
        return EnumBindsAnswer.GOOD  # the deploy probe beside a bound hosted proof
    return EnumBindsAnswer.NOT_COVERED


class HandlerDodEvidenceBindsCheck:
    """One decision over the head and base text of one contract; ``handle`` is pure."""

    def check_contract(
        self,
        root: str,
        base_ref: str,
        rel: str,
        ticket_read: tuple[str | None, float | None],
    ) -> tuple[str, ...]:
        """The violations of one contract file of a checkout against ``base_ref``.

        The live ticket is read over ``ticket_read`` (bus lane, seconds) only for a
        contract that withdraws a claim; with no lane it stays unread.
        """
        path = Path(root) / rel
        if not path.is_file():
            return ()
        head_text = read_file(path)
        lane, timeout_s = ticket_read
        ticket_text = None
        if "supersedes_ac_binding" in head_text and lane and timeout_s:
            reader = BusTicketReader(bus_lane=lane, timeout_seconds=timeout_s)
            ticket_text = reader.read(Path(rel).stem).description
        request = ModelBindsCheckRequest(
            head_text=head_text,
            base_text=git_show(Path(root), base_ref, rel),
            ticket_text=ticket_text,
        )
        return self.handle(request).violations

    def handle(self, request: ModelBindsCheckRequest) -> ModelBindsCheckResult:
        head = _load(request.head_text)
        base_items = {
            i.get("id"): i
            for i in _load(request.base_text).get("dod_evidence") or []
            if isinstance(i, dict)
        }
        labels = _labels(head)
        retired = _retired(head)
        found: list[str] = []
        judged: list[str] = []
        # One per judged item, in order; None marks an exempt item, answered after the loop.
        answers: list[EnumBindsAnswer | None] = []
        probes: list[bool] = []
        hosted_bound = False
        for item in head.get("dod_evidence") or []:
            if not isinstance(item, dict):
                continue
            item_id = item.get("id")
            if base_items.get(item_id) == item:
                continue  # carried unchanged
            judged.append(str(item_id))
            answers.append(None)
            probes.append(False)
            binds = item.get("binds_ac")
            if isinstance(binds, str):
                binds = [binds]
            if item.get("execution_scope") == _UNBOUND_SCOPE:
                refusal = scoped_item_binding_violation(item)
                if refusal:
                    answers[-1] = EnumBindsAnswer.INVALID_ENTRY
                    found.append(
                        f"{item_id}: {refusal} (binds_ac: "
                        f"{', '.join(str(b) for b in binds or [])}); drop binds_ac from it: "
                        "cite a ticket whose criterion this change proves and bind one test_passes item to it"
                    )
                continue
            if not binds and _is_deploy_probe(item):
                probes[-1] = True
                continue  # deploy-gate wants a hosted probe; a bound one needs pytest evidence
            if not binds:
                answers[-1] = EnumBindsAnswer.MISSING_ENTRY
                found.append(
                    f"{item_id}: empty binds_ac (bind a criterion label the contract lists)"
                )
                continue
            missing = sorted(
                str(b)
                for b in binds
                if str(b) not in labels and (str(item_id), str(b)) not in retired
            )
            if missing:
                answers[-1] = EnumBindsAnswer.INVALID_ENTRY
                found.append(
                    f"{item_id}: binds_ac names {', '.join(missing)}, which the contract "
                    f"requirements do not list (listed: {', '.join(sorted(labels)) or 'none'})"
                )
            else:
                answers[-1] = EnumBindsAnswer.GOOD
                hosted_bound = True
        nothing_hosted = bool(judged) and not found and not hosted_bound
        if nothing_hosted:
            found.append(
                f"items {', '.join(judged)} bind no criterion that runs hosted: an item scoped "
                f"{_UNBOUND_SCOPE} or an unbound command item never runs in dod-verify, so the "
                f"change proves nothing there (listed criteria: {', '.join(sorted(labels)) or 'none'}); "
                "cite a ticket whose criterion this change proves and bind one test_passes item to it"
            )
        entries = tuple(
            ModelBindsEntryAnswer(
                item_id=item_id,
                answer=answer or _exempt_answer(nothing_hosted, hosted_bound, probe),
            )
            for item_id, answer, probe in zip(judged, answers, probes, strict=True)
        )
        if found and withdrawal_only_contract(
            request.head_text, request.base_text, request.ticket_text
        ):
            found = []
            entries = tuple(
                ModelBindsEntryAnswer(item_id=i, answer=EnumBindsAnswer.GOOD)
                for i in judged
            )
        return ModelBindsCheckResult(violations=tuple(found), judged=entries)


def _judge(text: str, handler: HandlerDodEvidenceBindsCheck) -> int:
    """``--judge``: one request as JSON on standard input, the typed result as JSON out."""
    result = handler.handle(ModelBindsCheckRequest.model_validate_json(text))
    sys.stdout.write(result.model_dump_json() + "\n")
    return 0


def run_command(given: list[str], check_files: Callable[[list[str]], int]) -> int:
    """The node's command: ``--judge`` for the two texts given, else the file check."""
    if given == ["--judge"]:
        return _judge(sys.stdin.read(), HandlerDodEvidenceBindsCheck())
    return check_files(given)
