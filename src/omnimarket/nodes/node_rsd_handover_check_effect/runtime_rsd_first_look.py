# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one call "this contract is complete now", and what it does outside (OMN-28620).

``python -m omnimarket.nodes.node_rsd_handover_check_effect.runtime_rsd_first_look`` reads the call
as JSON on standard input, asks the early check what to do, asks the evidence-binds rule when the
early check says so, stores the record under the DoD evidence home and prints it. With ``count``
it prints the catches over the stored first looks. It decides nothing itself.

It is an observation: it always exits 0, so it can change no job, and what it could not store it
says on standard error.
"""

from __future__ import annotations

import json
import subprocess
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from omnimarket.config.state_root import resolve_onex_state_root
from omnimarket.handlers.rsd_first_look.store import FirstLookStore
from omnimarket.handlers.runtime_paths import runtime_path
from omnimarket.models.model_binds_entry_answer import ModelBindsEntryAnswer
from omnimarket.models.model_rsd_first_look import (
    EnumFirstLookStep,
    ModelFirstLookCall,
    ModelFirstLookDecision,
    ModelFirstLookJudgement,
    ModelFirstLookRecords,
)

_RULE = "omnimarket.nodes.node_dod_evidence_binds_check_compute"
_EARLY_CHECK = "omnimarket.nodes.node_rsd_early_check_compute"
_STORE_FOLDER = "rsd_binding_first_look"


def _store() -> FirstLookStore:
    home = resolve_onex_state_root(purpose="the first look of a contract")
    return FirstLookStore(
        Path(home) / runtime_path("dod_evidence.home_subdir") / _STORE_FOLDER
    )


def _node(module: str, operation: str, text: str) -> str:
    """One node's own command, JSON in and JSON out."""
    return subprocess.run(
        [sys.executable, "-m", module, operation],
        input=text,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def _ask_rule(call: ModelFirstLookCall) -> tuple[ModelBindsEntryAnswer, ...]:
    """The rule's entries over exactly the bytes given."""
    request = json.dumps({"head_text": call.head_text, "base_text": call.base_text})
    return tuple(
        ModelBindsEntryAnswer.model_validate(entry)
        for entry in json.loads(_node(_RULE, "--judge", request))["judged"]
    )


def _decide(call: ModelFirstLookCall, store: FirstLookStore) -> ModelFirstLookDecision:
    key = (call.ticket_id, call.assignment_revision)
    judgement = ModelFirstLookJudgement(
        call=call,
        invocation_id=str(uuid.uuid4()),
        at=datetime.now(UTC).isoformat(),
        first=store.first(*key),
        later=store.later(*key),
    )

    def ask(given: ModelFirstLookJudgement) -> ModelFirstLookDecision:
        answer = _node(_EARLY_CHECK, "first-look", given.model_dump_json())
        return ModelFirstLookDecision.model_validate_json(answer)

    decision = ask(judgement)
    if decision.step is not EnumFirstLookStep.ASK_RULE:
        return decision
    try:
        outcome: dict[str, object] = {"judged": _ask_rule(call)}
    except Exception as exc:  # any failure of the observer is a record, not a stop
        outcome = {"fault": type(exc).__name__}
    return ask(judgement.model_copy(update=outcome))


def _look(call: ModelFirstLookCall) -> str:
    store = _store()
    decision = _decide(call, store)
    if decision.step is EnumFirstLookStep.CLAIM and not store.claim(decision.record):
        # Another call took the first look in between: this one comes after it.
        decision = _decide(call, store)
    if decision.step is EnumFirstLookStep.APPEND:
        store.append_later(decision.record)
    return decision.record.model_dump_json()


def main(arguments: list[str], text: str) -> int:
    try:
        if arguments == ["count"]:
            records = ModelFirstLookRecords(records=_store().records())
            sys.stdout.write(
                _node(_EARLY_CHECK, "first-look-count", records.model_dump_json())
            )
        else:
            sys.stdout.write(_look(ModelFirstLookCall.model_validate_json(text)) + "\n")
    except ValidationError as exc:
        sys.stderr.write(
            f"first look not stored: invalid call, {exc.error_count()} faults\n"
        )
    except Exception as exc:  # the observer never changes a job's exit code
        sys.stderr.write(f"first look not stored: {type(exc).__name__}: {exc}\n")
    return 0


if __name__ == "__main__":
    given = sys.argv[1:]
    raise SystemExit(main(given, "" if given == ["count"] else sys.stdin.read()))
