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

The node's command passes through ``run_command``: ``--judge`` reads one request as JSON on
standard input and writes the result, the judged entries and their answers included, as JSON; it
reads no file. Any other arguments go to the file check.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from typing import Any

import yaml

from omnimarket.models.model_binds_entry_answer import (
    EnumBindsAnswer,
    ModelBindsEntryAnswer,
)
from omnimarket.nodes.node_dod_evidence_binds_check_compute.models.model_binds_check import (
    ModelBindsCheckRequest,
    ModelBindsCheckResult,
)
from omnimarket.nodes.node_dod_verify.services.scoped_item_binding import (
    scoped_item_binding_violation,
)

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
    """One pure decision over the head and base text of one contract."""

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
