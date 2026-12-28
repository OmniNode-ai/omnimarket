# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one call "this contract is complete now", and what it does outside (OMN-28620).

``python -m omnimarket.nodes.node_rsd_handover_check_effect.handlers.handler_rsd_first_look_record``
reads the call as JSON on standard input, asks the early check what to do, asks the evidence-binds
rule when the early check says so, stores the record under the DoD evidence home and prints it. With
``count`` it prints the catches over the stored first looks. It decides nothing itself. The write-once
store of first looks, under a given root, is here too.

It is an observation: it always exits 0, so it can change no job, and what it could not store it
says on standard error.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import uuid
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path

import yaml
from pydantic import ValidationError

from omnimarket.config.state_root import resolve_onex_state_root
from omnimarket.handlers.runtime_paths import runtime_path
from omnimarket.models.model_binds_entry_answer import ModelBindsEntryAnswer
from omnimarket.models.model_rsd_first_look import (
    EnumFirstLookStep,
    ModelFirstLookCall,
    ModelFirstLookDecision,
    ModelFirstLookJudgement,
    ModelFirstLookRecord,
    ModelFirstLookRecords,
)

_CONTRACT = files("omnimarket.nodes.node_rsd_handover_check_effect") / "contract.yaml"
_NAMES = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))["first_look"]
_RULE = str(_NAMES["rule_command"])
_EARLY_CHECK = str(_NAMES["early_check_command"])
_STORE_FOLDER = str(_NAMES["store_folder"])


class FirstLookStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def _folder(self, ticket_id: str, assignment_revision: str) -> Path:
        digest = hashlib.sha256(str(assignment_revision).encode("utf-8")).hexdigest()
        return self.root / str(ticket_id) / digest

    def first(
        self, ticket_id: str, assignment_revision: str
    ) -> ModelFirstLookRecord | None:
        path = self._folder(ticket_id, assignment_revision) / "first.json"
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            return None
        return ModelFirstLookRecord.model_validate_json(data)

    def claim(self, record: ModelFirstLookRecord) -> bool:
        folder = self._folder(record.ticket_id, record.assignment_revision)
        folder.mkdir(parents=True, exist_ok=True)
        destination = folder / "first.json"
        fd, temp_name = tempfile.mkstemp(dir=folder)
        temp_path = Path(temp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(record.model_dump_json().encode("utf-8"))
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.link(temp_path, destination)
            except FileExistsError:
                return False
            return True
        finally:
            temp_path.unlink(missing_ok=True)

    def later(
        self, ticket_id: str, assignment_revision: str
    ) -> tuple[ModelFirstLookRecord, ...]:
        path = self._folder(ticket_id, assignment_revision) / "later.jsonl"
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return ()
        records: list[ModelFirstLookRecord] = []
        for line in text.splitlines():
            if line.strip():
                records.append(ModelFirstLookRecord.model_validate_json(line))
        return tuple(records)

    def append_later(self, record: ModelFirstLookRecord) -> None:
        folder = self._folder(record.ticket_id, record.assignment_revision)
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / "later.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(record.model_dump_json())
            handle.write("\n")

    def records(self) -> tuple[ModelFirstLookRecord, ...]:
        if not self.root.is_dir():
            return ()
        folders: list[Path] = []
        for path in self.root.rglob("*"):
            if path.is_dir():
                folders.append(path)
        folders.sort(key=lambda path: str(path))
        result: list[ModelFirstLookRecord] = []
        for folder in folders:
            first_path = folder / "first.json"
            if first_path.is_file():
                result.append(
                    ModelFirstLookRecord.model_validate_json(first_path.read_bytes())
                )
            later_path = folder / "later.jsonl"
            if later_path.is_file():
                for line in later_path.read_text(encoding="utf-8").splitlines():
                    if line.strip():
                        result.append(ModelFirstLookRecord.model_validate_json(line))
        return tuple(result)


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


class HandlerRsdFirstLookRecord:
    """One "this contract is complete now" in, its stored record out."""

    def handle(self, request: ModelFirstLookCall) -> ModelFirstLookRecord:
        return ModelFirstLookRecord.model_validate_json(_look(request))


if __name__ == "__main__":
    given = sys.argv[1:]
    raise SystemExit(main(given, "" if given == ["count"] else sys.stdin.read()))
