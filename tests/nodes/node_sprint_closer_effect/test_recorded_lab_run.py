# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lab check is answered by the recorded run of it, never started and never counted as failed (OMN-28442)."""

from __future__ import annotations

import inspect
import json
import os
import subprocess
import sys
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from importlib import resources
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env
from pydantic import ValidationError

from omnimarket.enums.enum_dod_verify_execution_audience import (
    EnumDodVerifyExecutionAudience,
)
from omnimarket.handlers.overlay_store import declared_source
from omnimarket.handlers.overlay_store.keep_list import KEEP_LIST_OVERLAY_ID
from omnimarket.handlers.overlay_store.snapshot_root import FileOverlaySnapshot
from omnimarket.models.criterion_reading.model_recorded_check_run import (
    EnumRecordedRunReason,
    ModelRecordedCheckRun,
    ModelRecordedRunSettings,
)
from omnimarket.models.model_bus_record import ModelBusRecord
from omnimarket.models.model_dod_verify_state import EnumEvidenceCheckStatus
from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_dod_verify import __main__ as dod_cli
from omnimarket.nodes.node_dod_verify.handlers.handler_dod_verify import (
    HandlerDodVerify,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_start_command import (
    ModelDodVerifyStartCommand,
)
from omnimarket.nodes.node_dod_verify.services import evidence_collector
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    ModelLabWorkUnitReceipt,
    ModelLabWorkUnitRequest,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers import (
    sprint_closer_lab_reading as lab_reading,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers import (
    sprint_closer_recorded_run as recorded,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers import (
    sprint_closer_sources as sources,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_sprint_closer_eligibility import (
    decide_eligibility,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    map_dod_checks,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    EnumCheckStatus,
    EnumCloserVerdict,
    EnumFalsifierKind,
    ModelChangeContainment,
    ModelCheckResult,
    ModelCriterionFalsifier,
    ModelMergedChange,
    ModelMergedState,
    ModelTestTarget,
    ModelTicketEvidence,
)
from tests.helpers.operating_limits import limits

TICKET = "OMN-1"
# A run the topics no longer keep reads as this, never as a failure.
NO_RUN = "no recorded result: the lab's topics keep no finished run of this check's command words"
REVISION = "a" * 40
MERGE = "b" * 40
NOW = datetime(2026, 1, 2, tzinfo=UTC)
COMMAND = (
    "onex lab-work run --bus-lane dev --repo OmniNode-ai/omnimarket "
    '--sha "$(git rev-parse HEAD)" --lane x -- uv run pytest tests/x.py'
)
CHECK = ModelCheckResult(
    evidence_id="dod-proof",
    status=EnumCheckStatus.NOT_RUN,
    lab_commands=(COMMAND,),
    contract_revision=("omnimarket", MERGE),
)
CHANGE = ModelMergedChange(
    repository="omnimarket", name="omnimarket#1", commit=MERGE, merged_at=NOW
)
SETTINGS = ModelRecordedRunSettings(recorded_run_max_age_s=3600)


def _state(revision: str, merged: bool | None = True) -> ModelMergedState:
    return ModelMergedState(
        repository="omnimarket",
        revision=revision,
        merged=merged,
        commit=revision if merged else None,
    )


STATES = (_state(REVISION), _state(MERGE))


def _fields(**changes: Any) -> dict[str, Any]:
    return {
        "ticket_id": TICKET,
        "label": "unbound",
        "evidence_id": "dod-proof",
        "command": COMMAND,
        "repository": "omnimarket",
        "revision": REVISION,
        "host": "a-lab-host",
        "started_at": NOW - timedelta(seconds=60),
        "ended_at": NOW - timedelta(seconds=10),
        "exit_code": 0,
        "producer_lane": "recorder-lane",
        **changes,
    }


def _answers(
    runs: tuple[ModelRecordedCheckRun, ...],
    *,
    contained: bool | None = True,
    settings: ModelRecordedRunSettings | None = SETTINGS,
    states: tuple[ModelMergedState, ...] = STATES,
    changes: tuple[ModelMergedChange, ...] | None = (CHANGE,),
    records_error: str | None = None,
    now: datetime = NOW,
    check: ModelCheckResult = CHECK,
) -> Any:
    return recorded.recorded_run_answers(
        ticket_id=TICKET,
        checks=(check,),
        runs=runs,
        records_error=records_error,
        changes=changes,
        containments=tuple(
            ModelChangeContainment(
                repository="omnimarket",
                commit=MERGE,
                revision=run.revision,
                contained=contained,
            )
            for run in runs
        ),
        settings=settings,
        limit_error=None if settings else "no record",
        merged_states=states,
        now=now,
    )


def _verdict(answers: Any) -> Any:
    return decide_eligibility(
        ModelTicketEvidence(
            ticket_id=TICKET,
            criteria=("AC1",),
            falsifiers=(
                ModelCriterionFalsifier(
                    label="AC1",
                    kind=EnumFalsifierKind.TEST_RUN,
                    targets=(ModelTestTarget(path="tests/x.py"),),
                ),
            ),
            checks=(
                ModelCheckResult(
                    evidence_id="t",
                    status=EnumCheckStatus.PASS,
                    binds=("AC1",),
                    proof_class="behavior",
                    test_commands=("uv run pytest tests/x.py",),
                    repositories=("omnimarket",),
                ),
                CHECK,
            ),
            recorded_runs=answers,
        )
    )


@pytest.mark.parametrize("name", sorted(_fields()))
def test_record_names_every_field(name: str) -> None:
    fields = _fields()
    del fields[name]
    with pytest.raises(ValidationError, match=name):
        ModelRecordedCheckRun.model_validate(fields)


@pytest.mark.parametrize(
    ("record", "kwargs", "reason", "words"),
    [
        ({}, {}, EnumRecordedRunReason.ANSWERED, "exit 0"),
        ({"command": COMMAND + " -q"}, {}, "other_command", "another command"),
        ({"exit_code": 1}, {}, "nonzero_exit", "exited 1"),
        ({}, {"changes": None}, "changes_unread", "could not be read"),
        ({}, {"changes": ()}, "no_merged_change", "merged changes was found"),
        ({"repository": "other"}, {}, "no_revision", "of omnimarket"),
        ({}, {"contained": False}, "revision_lacks_change", "omnimarket#1"),
        ({}, {"contained": None}, "containment_unread", "omnimarket#1"),
        ({}, {"now": NOW + timedelta(seconds=3591)}, "too_old", "3601 s ago"),
        ({}, {"now": NOW + timedelta(seconds=3590)}, "answered", "exit 0"),
        ({}, {"states": (_state(REVISION),)}, "contract_merge_unread", "contract"),
        (
            {},
            {"states": (_state(REVISION), _state(MERGE, False))},
            "contract_not_merged",
            "merged state of its base branch",
        ),
        ({}, {"states": (_state(MERGE),)}, "revision_merge_unread", REVISION),
        (
            {},
            {"states": (_state(REVISION, None), _state(MERGE))},
            "revision_merge_unread",
            REVISION,
        ),
        (
            {},
            {"states": (_state(REVISION, False), _state(MERGE))},
            "revision_not_merged",
            "neither on the base branch",
        ),
        ({}, {"records_error": "Timeout"}, "records_unread", "Timeout"),
    ],
)
def test_run_answers_or_names_why_not(
    record: dict[str, Any], kwargs: dict[str, Any], reason: str, words: str
) -> None:
    (answer,) = _answers(
        (ModelRecordedCheckRun.model_validate(_fields(**record)),), **kwargs
    )
    assert answer.reason == reason
    assert words in answer.detail
    eligibility = _verdict((answer,))
    closes = reason == "answered"
    assert (eligibility.verdict is EnumCloserVerdict.CLOSE) is closes
    if not closes:
        assert eligibility.missing == (f"lab check dod-proof: {answer.detail}",)


def test_run_answers_or_names_why_not_by_the_newest_record() -> None:
    old = ModelRecordedCheckRun.model_validate(_fields())
    new = ModelRecordedCheckRun.model_validate(
        _fields(exit_code=3, ended_at=NOW - timedelta(seconds=1))
    )
    (answer,) = _answers((new, old))
    assert answer.reason == EnumRecordedRunReason.NONZERO_EXIT


def test_absent_record_is_not_a_failure() -> None:
    (answer,) = _answers(())
    assert answer.reason == EnumRecordedRunReason.NO_RECORDED_RESULT
    eligibility = _verdict((answer,))
    assert eligibility.verdict is EnumCloserVerdict.LEAVE
    assert eligibility.missing == (f"lab check dod-proof: {NO_RUN}",)
    assert not any("passed" in e and "dod-proof" in e for e in eligibility.evidence)


def _no_checks(*args: object, **kwargs: object) -> list[object]:
    return []


def test_absent_record_is_not_a_failure_and_starts_no_process(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("a lab check was started")

    monkeypatch.setattr(EvidenceCollector, "lab_checks_by_record", True)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(EvidenceCollector, "_check_evidence_item", refuse)
    monkeypatch.setattr(EvidenceCollector, "_live_pr_checks_for_item", _no_checks)
    item = {
        "id": "dod-proof",
        "checks": [{"check_type": "command", "check_value": COMMAND}],
    }
    collector = EvidenceCollector()
    (result,) = collector._execute_item(
        item, TICKET, tmp_path / "c.yaml", 0, "local_done_gate", None, None
    )
    assert result.status is EnumEvidenceCheckStatus.SKIPPED
    assert result.lab_commands == (COMMAND,)


def test_absent_record_is_not_a_failure_but_a_mixed_item_stays_unrun(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(EvidenceCollector, "lab_checks_by_record", True)
    item = {
        "id": "mixed",
        "checks": [{"check_value": COMMAND}, {"check_value": "true"}],
    }
    result = EvidenceCollector()._left_to_recorded_run(item, 0)
    assert result is not None
    assert result.lab_commands == ()
    assert result.status is EnumEvidenceCheckStatus.SKIPPED


def _stored(*args: object, **kwargs: object) -> ModelRecordedRunSettings:
    return SETTINGS


def test_age_limit_is_a_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise LookupError("no record")

    monkeypatch.setattr(recorded, "load_store_setting", refuse)
    settings, error = recorded.read_recorded_run_settings()
    assert settings is None
    assert error is not None
    (answer,) = _answers(
        (ModelRecordedCheckRun.model_validate(_fields()),), settings=None
    )
    assert answer.reason == EnumRecordedRunReason.LIMIT_UNREAD
    assert "recorded_run_max_age_s" in answer.detail
    assert "sprint_closer_recorded_run" in answer.detail

    monkeypatch.setattr(recorded, "load_store_setting", _stored)
    assert recorded.read_recorded_run_settings() == (SETTINGS, None)


def _host_copy(
    home: Path, overlay_id: str, document: dict[str, Any], age: timedelta
) -> None:
    at = datetime.now(UTC) - age
    FileOverlaySnapshot(home / ".local/state/onex/overlay-store").write(
        ModelOverlayStoreRecord(
            overlay_id=overlay_id,
            digest=document_digest(document),
            document=document,
            source_ref="x@1",
            loaded_by="loader",
            loaded_at=at,
        ),
        written_at=at,
    )


@pytest.mark.parametrize(
    ("bounded", "copied", "age", "reason"),
    [
        (True, True, timedelta(minutes=1), None),
        (True, True, timedelta(hours=2), "longer ago than its bound"),
        (False, True, timedelta(minutes=1), "no bound"),
        (True, False, timedelta(minutes=1), "holds no copy"),
    ],
    ids=["fresh", "stale", "not-in-keep-list", "no-copy"],
)
def test_age_limit_is_a_setting_read_from_the_host_copy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bounded: bool,
    copied: bool,
    age: timedelta,
    reason: str | None,
) -> None:
    """The closer's host declares no store and holds only the copies its keep list names."""
    monkeypatch.setattr(
        declared_source,
        "resolve_declared_overlay_store",
        inspect.unwrap(declared_source.resolve_declared_overlay_store),
    )
    monkeypatch.delenv("ONEX_SETTINGS_STORE_KIND", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    kept = {"stale_after_s": 3600, "on_stale": "read"}
    name = recorded.SETTING_ID if bounded else "another_setting"
    _host_copy(tmp_path, KEEP_LIST_OVERLAY_ID, {"kept": {name: kept}}, timedelta(0))
    if copied:
        _host_copy(tmp_path, recorded.SETTING_ID, {"recorded_run_max_age_s": 77}, age)
    settings, error = recorded.read_recorded_run_settings()
    if reason is None:
        assert (settings, error) == (
            ModelRecordedRunSettings(recorded_run_max_age_s=77),
            None,
        )
    else:
        assert settings is None
        assert error is not None
        assert reason in error


def test_age_limit_is_a_setting_a_declared_store_is_the_only_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept = {"stale_after_s": 3600, "on_stale": "read"}
    monkeypatch.setenv("HOME", str(tmp_path))
    _host_copy(
        tmp_path,
        KEEP_LIST_OVERLAY_ID,
        {"kept": {recorded.SETTING_ID: kept}},
        timedelta(0),
    )
    _host_copy(
        tmp_path, recorded.SETTING_ID, {"recorded_run_max_age_s": 77}, timedelta(0)
    )

    def silent(*args: object, **kwargs: object) -> None:
        raise LookupError("the store does not answer")

    monkeypatch.setattr(recorded, "declared_store_from_inputs", lambda *_a: object())
    monkeypatch.setattr(recorded, "load_store_setting", silent)
    settings, error = recorded.read_recorded_run_settings()
    assert settings is None
    assert error is not None
    assert "does not answer" in error


def test_record_topics_are_the_declared_ones() -> None:
    contract = yaml.safe_load(
        resources.files("omnimarket.nodes.node_lab_work_unit_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    dispatch = contract["runtime_dispatch"]
    assert recorded.record_topics() == (
        dispatch["terminal_events"]["success"],
        dispatch["command_topic"],
    )


def test_run_answers_or_names_why_not_under_a_repository_prefixed_id() -> None:
    run = ModelRecordedCheckRun.model_validate(_fields())
    assert recorded.newest_run((run,), "unbound", "omnimarket:dod-proof") == run
    assert recorded.newest_run((run,), "unbound", "other:dod-proof") is None


@pytest.mark.parametrize("answered", [True, False])
def test_run_answers_or_names_why_not_in_the_closeout_counts(answered: bool) -> None:
    (answer,) = _answers(
        (ModelRecordedCheckRun.model_validate(_fields()),) if answered else ()
    )
    state = {
        "status": "failed",
        "total_checks": 2,
        "verified_count": 1,
        "skipped_count": 1,
        "failed_count": 0,
        "non_probative_count": 0,
        "behavior_proving_count": 1,
        "checks": [
            {"evidence_id": "dod-proof", "status": "skipped", "proof_class": "behavior"}
        ],
    }
    counted = recorded.count_answered(state, (answer,))
    assert counted["verified_count"] == (2 if answered else 1)
    assert counted["skipped_count"] == (0 if answered else 1)
    assert counted["status"] == ("verified" if answered else "failed")
    assert state["verified_count"] == 1


@pytest.mark.parametrize("drafts", [[], ["AC1"]])
def test_run_answers_or_names_why_not_for_a_draft_bound_check(
    drafts: list[str],
) -> None:
    # The recorder labels the run as the contract binds it, accepted or not.
    _, _, (check,) = map_dod_checks(
        {
            "contract_repository": "OmniNode-ai/omnimarket",
            "contract_commit_sha": MERGE,
            "checks": [
                {
                    "evidence_id": "dod-proof",
                    "status": "skipped",
                    "binds_ac": ["AC1"],
                    "draft_binds_ac": drafts,
                    "lab_commands": [COMMAND],
                }
            ],
        }
    )
    assert check.binds == (() if drafts else ("AC1",))
    run = ModelRecordedCheckRun.model_validate(_fields(label="AC1"))
    (answer,) = recorded.recorded_run_answers(
        ticket_id=TICKET,
        checks=(check,),
        runs=(run,),
        records_error=None,
        changes=(CHANGE,),
        containments=(
            ModelChangeContainment(
                repository="omnimarket",
                commit=MERGE,
                revision=REVISION,
                contained=True,
            ),
        ),
        settings=SETTINGS,
        limit_error=None,
        merged_states=STATES,
        now=NOW,
    )
    assert answer.reason == EnumRecordedRunReason.ANSWERED
    eligibility = decide_eligibility(
        ModelTicketEvidence(ticket_id=TICKET, checks=(check,), recorded_runs=(answer,))
    )
    assert not any("dod-proof" in m for m in eligibility.missing)


def _record(**changes: Any) -> ModelRecordedCheckRun:
    return ModelRecordedCheckRun.model_validate(_fields(**changes))


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("evidence_id", " "),
        ("command", " "),
        ("host", " "),
        ("producer_lane", " "),
        ("revision", "a" * 12),
    ],
)
def test_record_names_every_field_with_a_concrete_value(name: str, value: str) -> None:
    with pytest.raises(ValidationError, match=name):
        _record(**{name: value})


@pytest.mark.parametrize("order", [(0, 3), (3, 0)])
def test_run_answers_or_names_why_not_when_two_runs_end_at_one_time(
    order: tuple[int, int],
) -> None:
    (answer,) = _answers(tuple(_record(exit_code=code) for code in order))
    assert answer.reason == EnumRecordedRunReason.NONZERO_EXIT


def test_run_answers_or_names_why_not_for_a_run_killed_by_a_signal() -> None:
    (answer,) = _answers((_record(exit_code=-9),))
    assert answer.reason == EnumRecordedRunReason.NONZERO_EXIT


def test_run_answers_or_names_why_not_when_one_of_two_changes_is_lacking() -> None:
    other = "c" * 40
    second = ModelMergedChange(
        repository="omnimarket", name="omnimarket#2", commit=other, merged_at=NOW
    )
    (answer,) = recorded.recorded_run_answers(
        ticket_id=TICKET,
        checks=(CHECK,),
        runs=(_record(),),
        records_error=None,
        changes=(CHANGE, second),
        containments=tuple(
            ModelChangeContainment(
                repository="omnimarket",
                commit=commit,
                revision=REVISION,
                contained=contained,
            )
            for commit, contained in ((MERGE, True), (other, False))
        ),
        settings=SETTINGS,
        limit_error=None,
        merged_states=STATES,
        now=NOW,
    )
    assert answer.reason == EnumRecordedRunReason.REVISION_LACKS_CHANGE
    assert "omnimarket#2" in answer.detail


def test_run_answers_or_names_why_not_for_another_criterions_record() -> None:
    check = CHECK.model_copy(update={"binds": ("AC1",)})
    assert recorded.newest_run((_record(label="AC2"),), "AC1", "dod-proof") is None
    (answer,) = recorded.recorded_run_answers(
        ticket_id=TICKET,
        checks=(check,),
        runs=(_record(label="AC2"),),
        records_error=None,
        changes=(CHANGE,),
        containments=(),
        settings=SETTINGS,
        limit_error=None,
        merged_states=STATES,
        now=NOW,
    )
    assert answer.reason == EnumRecordedRunReason.NO_RECORDED_RESULT


def test_run_answers_or_names_why_not_until_every_label_is_answered() -> None:
    check = CHECK.model_copy(update={"binds": ("AC1", "AC2")})
    answers = recorded.recorded_run_answers(
        ticket_id=TICKET,
        checks=(check,),
        runs=(_record(label="AC1"),),
        records_error=None,
        changes=(CHANGE,),
        containments=(
            ModelChangeContainment(
                repository="omnimarket",
                commit=MERGE,
                revision=REVISION,
                contained=True,
            ),
        ),
        settings=SETTINGS,
        limit_error=None,
        merged_states=STATES,
        now=NOW,
    )
    eligibility = decide_eligibility(
        ModelTicketEvidence(ticket_id=TICKET, checks=(check,), recorded_runs=answers)
    )
    assert f"lab check dod-proof: {NO_RUN}" in eligibility.missing


ARGV = ("uv", "run", "pytest", "tests/x.py")


def _unit(
    at: datetime = NOW,
    unit: str = "lw-0000000000000001",
    asked: Mapping[str, Any] | None = None,
    **changes: Any,
) -> tuple[bytes, bytes]:
    """The receipt and the request of one unit, as a host and its caller publish them."""
    request = ModelLabWorkUnitRequest.model_validate(
        {
            "work_unit_id": unit,
            "target_host": "a-lab-host",
            "repo": "OmniNode-ai/omnimarket",
            "commit_sha": REVISION,
            "argv": list(ARGV),
            "lane": "recorder-lane",
            **(asked or {}),
        }
    )
    receipt = ModelLabWorkUnitReceipt.model_validate(
        {
            "work_unit_id": unit,
            "target_host": request.target_host,
            "host": request.target_host,
            "repo": request.repo,
            "commit_sha": request.commit_sha,
            "lane": request.lane,
            "status": "completed",
            "exit_code": 0,
            "duration_seconds": 50.0,
            **changes,
        }
    )

    def published(message: ModelLabWorkUnitReceipt | ModelLabWorkUnitRequest) -> bytes:
        return json.dumps(
            {
                "envelope_timestamp": at.isoformat(),
                "payload": message.model_dump(mode="json", exclude_none=True),
            }
        ).encode()

    return published(receipt), published(request)


def _runs(
    *units: tuple[bytes, bytes], check: ModelCheckResult = CHECK
) -> tuple[ModelRecordedCheckRun, ...]:
    return recorded.read_recorded_runs(
        TICKET, (check,), [u[0] for u in units], [u[1] for u in units]
    )


def test_run_answers_or_names_why_not_from_the_receipt_of_a_lab_run() -> None:
    runs = _runs(_unit(NOW - timedelta(seconds=10)))
    assert runs == (ModelRecordedCheckRun.model_validate(_fields()),)
    (answer,) = _answers(runs)
    assert answer.reason == EnumRecordedRunReason.ANSWERED


@pytest.mark.parametrize(
    ("asked", "changes"),
    [
        ({"argv": ["uv", "run", "pytest", "tests/y.py"]}, {}),
        ({"argv": [*ARGV, "-k", "one_test"]}, {}),
        ({"argv": list(ARGV[:3])}, {}),
        ({"repo": "OmniNode-ai/omnibase_infra"}, {}),
        ({}, {"status": "refused", "exit_code": None}),
        ({}, {"status": "infra_error", "exit_code": None}),
    ],
)
def test_run_answers_or_names_why_not_from_no_other_receipt(
    asked: dict[str, Any], changes: dict[str, Any]
) -> None:
    assert _runs(_unit(asked=asked, **changes)) == ()


def test_run_answers_or_names_why_not_by_the_request_of_the_same_unit() -> None:
    other = {"argv": ["uv", "run", "pytest", "tests/y.py"]}
    ours, theirs = _unit(exit_code=1), _unit(unit="lw-0000000000000002", asked=other)
    (run,) = _runs(ours, theirs)
    assert run.exit_code == 1
    # A receipt without its request, and a request without its receipt, are no proof.
    read = recorded.read_recorded_runs
    assert read(TICKET, (CHECK,), [ours[0]], [theirs[1]]) == ()
    assert read(TICKET, (CHECK,), [theirs[0]], [ours[1]]) == ()


def test_run_answers_or_names_why_not_when_the_newest_receipt_failed() -> None:
    earlier = _unit(NOW - timedelta(seconds=300))
    for failed in (
        {"exit_code": 1},
        {"exit_code": None, "status": "timed_out"},
    ):
        runs = _runs(earlier, _unit(unit="lw-0000000000000002", **failed))
        assert len(runs) == 2
        (answer,) = _answers(runs)
        assert answer.reason == EnumRecordedRunReason.NONZERO_EXIT


def test_run_answers_or_names_why_not_when_a_publication_is_unreadable() -> None:
    # A publication that cannot be read may be a newer run of this ticket's check.
    receipt, request = _unit()
    with pytest.raises(ValueError, match="Expecting value"):
        _runs((receipt, request), (b"not json", request))
    with pytest.raises(ValueError, match="Expecting value"):
        _runs((receipt, request), (receipt, b"not json"))
    broken = json.loads(receipt)
    broken["payload"]["exit_code"] = "none"
    with pytest.raises(ValidationError, match="exit_code"):
        _runs((json.dumps(broken).encode(), request))


@pytest.mark.parametrize(
    "changes", [{"commit_sha": "b" * 40}, {"repo": "OmniNode-ai/omnibase_infra"}]
)
def test_run_answers_or_names_why_not_when_request_and_receipt_disagree(
    changes: dict[str, Any],
) -> None:
    with pytest.raises(ValueError, match="another repository or revision"):
        _runs(_unit(**changes))


def test_run_answers_or_names_why_not_when_one_unit_was_asked_for_twice() -> None:
    receipt, request = _unit()
    assert len(recorded.read_recorded_runs(TICKET, (CHECK,), [receipt], [request] * 2))
    _, other = _unit(asked={"argv": ["true"]})
    with pytest.raises(ValueError, match="two different requests"):
        recorded.read_recorded_runs(TICKET, (CHECK,), [receipt], [other, request])


def test_run_answers_or_names_why_not_from_every_request_of_one_host() -> None:
    """Requests are keyed by their host: each one is read, not the newest of a host, and receipts are read first."""
    units = [_unit(unit=f"lw-000000000000000{n}") for n in (1, 2, 3)]
    read_order: list[str] = []

    class _Reader:
        async def read_to_end(self, topic: str) -> tuple[ModelBusRecord, ...]:
            read_order.append(topic)
            side = recorded.record_topics().index(topic)
            return tuple(
                ModelBusRecord(
                    topic=topic, partition=0, offset=n, key=b"a-lab-host", value=u[side]
                )
                for n, u in enumerate(units)
            )

    @asynccontextmanager
    async def bus() -> AsyncIterator[object]:
        yield object()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sources, "bind_bus_record_reader", lambda _: _Reader())
        receipts, requests = sources.read_every_record(
            bus, recorded.record_topics(), 5.0
        )
    assert read_order == list(recorded.record_topics())
    assert "completed" in read_order[0]
    assert len(recorded.read_recorded_runs(TICKET, (CHECK,), receipts, requests)) == 3


def test_run_answers_or_names_why_not_under_every_label_of_the_check() -> None:
    check = CHECK.model_copy(update={"binds": ("AC1", "AC2")})
    runs = _runs(_unit(), check=check)
    assert [run.label for run in runs] == list(check.lab_labels) == ["AC1", "AC2"]


@pytest.mark.parametrize(
    ("command", "words"),
    [
        (COMMAND, ("OmniNode-ai/omnimarket", ARGV)),
        (
            "env A=1 onex lab-work run --repo o/r --sha x -- env B=2 pytest -k 'a or b'",
            ("o/r", ("env", "B=2", "pytest", "-k", "a or b")),
        ),
        ("onex lab-work run --sha x -- pytest", None),
        ("onex lab-work run --repo o/r --sha x -- bash -c 'echo $HOME'", None),
        ("onex lab-work run --repo o/r --sha x -- pytest $(ls)", None),
        ("onex lab-work run --repo o/r --sha x -- pytest | tee log", None),
        ("true; onex lab-work run --repo o/r --sha x -- pytest", None),
        ("onex lab-work run --help", None),
        ("onex lab-work run --repo o/r --", None),
        ("onex lab-work run --repo o/r -- pytest 'open", None),
        ("uv run pytest tests/x.py", None),
    ],
)
def test_run_answers_or_names_why_not_by_the_exact_command_words(
    command: str, words: tuple[str, tuple[str, ...]] | None
) -> None:
    assert recorded.lab_command_words(command) == words


@pytest.mark.parametrize("label", ["AC1", "AC2", "unbound"])
def test_run_answers_or_names_why_not_when_every_binding_is_retired(
    label: str,
) -> None:
    # dod_verify leaves a retired label out; the run is still labelled as the contract lists it.
    _, _, (check,) = map_dod_checks(
        {
            "contract_repository": "OmniNode-ai/omnimarket",
            "contract_commit_sha": MERGE,
            "checks": [
                {
                    "evidence_id": "dod-proof",
                    "status": "skipped",
                    "binds_ac": [],
                    "lab_commands": [COMMAND],
                }
            ],
        }
    )
    (answer,) = _answers((_record(label=label),), check=check)
    assert answer.reason == EnumRecordedRunReason.ANSWERED
    eligibility = decide_eligibility(
        ModelTicketEvidence(ticket_id=TICKET, checks=(check,), recorded_runs=(answer,))
    )
    assert not any("dod-proof" in m for m in eligibility.missing)
    (other,) = _answers((_record(label=label, evidence_id="dod-other"),), check=check)
    assert other.reason == EnumRecordedRunReason.NO_RECORDED_RESULT


@pytest.mark.parametrize("revision", ["a" * 39, "a" * 41, "A" * 40])
def test_record_names_every_field_with_a_full_revision(revision: str) -> None:
    with pytest.raises(ValidationError, match="revision"):
        _record(revision=revision)


def test_record_names_every_field_with_an_end_after_its_start() -> None:
    with pytest.raises(ValidationError, match="ended_at"):
        _record(started_at=NOW, ended_at=NOW - timedelta(seconds=1))


def test_run_answers_or_names_why_not_by_the_containment_of_its_own_revision() -> None:
    (answer,) = recorded.recorded_run_answers(
        ticket_id=TICKET,
        checks=(CHECK,),
        runs=(_record(),),
        records_error=None,
        changes=(CHANGE,),
        containments=tuple(
            ModelChangeContainment(
                repository="omnimarket",
                commit=MERGE,
                revision=revision,
                contained=contained,
            )
            for revision, contained in ((REVISION, False), ("d" * 40, True))
        ),
        settings=SETTINGS,
        limit_error=None,
        merged_states=STATES,
        now=NOW,
    )
    assert answer.reason == EnumRecordedRunReason.REVISION_LACKS_CHANGE


@pytest.mark.parametrize("live", [True, False])
def test_run_answers_or_names_why_not_and_proves_only_a_live_label(
    live: bool,
) -> None:
    """A check with no live label takes any label's record, and that proves no criterion."""
    check = CHECK.model_copy(update={"binds": ("AC1",) if live else ()})
    (answer,) = _answers((_record(label="AC1"),), check=check)
    assert answer.reason == EnumRecordedRunReason.ANSWERED
    eligibility = decide_eligibility(
        ModelTicketEvidence(
            ticket_id=TICKET,
            criteria=("AC1",),
            falsifiers=(
                ModelCriterionFalsifier(
                    label="AC1",
                    kind=EnumFalsifierKind.TEST_RUN,
                    targets=(ModelTestTarget(path="tests/x.py"),),
                ),
            ),
            checks=(
                check.model_copy(
                    update={"proof_class": "behavior", "repositories": ("omnimarket",)}
                ),
            ),
            recorded_runs=(answer,),
        )
    )
    # A check with no live label never leaves the ticket proposed Done for AC1.
    if not live:
        assert eligibility.verdict is EnumCloserVerdict.LEAVE
    assert ("AC1 is bound by no dod_verify check" in str(eligibility.missing)) is (
        not live
    )


def test_absent_record_is_not_a_failure_and_the_check_reads_unrun() -> None:
    from omnimarket.nodes.node_sprint_closer_effect.handlers import (
        handler_sprint_closer_eligibility as eligibility_rules,
    )

    evidence = ModelTicketEvidence(
        ticket_id=TICKET, checks=(CHECK,), recorded_runs=_answers(())
    )
    (check,) = eligibility_rules._with_recorded_runs(evidence).checks
    assert check.status is EnumCheckStatus.NOT_RUN


def test_absent_record_is_not_a_failure_for_a_lab_check_listed_second(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(EvidenceCollector, "lab_checks_by_record", True)
    item = {
        "id": "mixed",
        "checks": [{"check_value": "true"}, {"check_value": COMMAND}],
    }
    result = EvidenceCollector()._left_to_recorded_run(item, 0)
    assert result is not None
    assert result.status is EnumEvidenceCheckStatus.SKIPPED


def test_absent_record_is_not_a_failure_because_the_closer_starts_no_lab_check(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The closer as it runs asks its verifier process to start no lab check."""
    monkeypatch.setenv("ONEX_SPRINT_CLOSER_STATE_DIR", str(tmp_path))
    live = sources.live_sources_from_env(tmp_path)
    dod = live.dod
    dod.timeout_seconds = limits().verify_timeout_s
    started: list[list[str]] = []

    def run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        started.append(argv)
        return subprocess.CompletedProcess(argv, 0, "{}", "")

    monkeypatch.setattr(subprocess, "run", run)
    dod._run(TICKET, tmp_path)
    assert "--lab-checks-by-record" in started[0]


class _Collector:
    """Stands for the evidence collector; keeps what it was told."""

    contract_subject = None
    acceptance_summary = None
    lookup_failure_cause = None
    lookup_failure_code = None
    lab_checks_by_record = False

    def collect(self, **kwargs: object) -> list[object]:
        return []


def test_absent_record_is_not_a_failure_when_the_verifier_is_asked_by_record() -> None:
    collector = _Collector()

    class _Handler(HandlerDodVerify):
        def _make_collector(self) -> Any:
            return collector

    _Handler()._handle_typed(
        ModelDodVerifyStartCommand(
            ticket_id=TICKET,
            correlation_id=uuid4(),
            execution_audience=EnumDodVerifyExecutionAudience.LOCAL_DONE_GATE,
            dry_run=True,
            lab_checks_by_record=True,
        )
    )
    assert collector.lab_checks_by_record is True


class _StopError(Exception):
    pass


def test_absent_record_is_not_a_failure_from_the_verifier_command_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[ModelDodVerifyStartCommand] = []

    def capture(**kwargs: Any) -> None:
        asked.append(ModelDodVerifyStartCommand(**kwargs))
        raise _StopError

    monkeypatch.setattr(dod_cli, "ModelDodVerifyStartCommand", capture)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "dod_verify",
            "--ticket-id",
            TICKET,
            "--lab-checks-by-record",
            "--dry-run",
            "--execution-audience",
            "local_done_gate",
        ],
    )
    with pytest.raises(_StopError):
        dod_cli.main()
    assert asked[0].lab_checks_by_record is True


def _returns(value: Any) -> Callable[..., Any]:
    def stand_in(*args: object) -> Any:
        return value

    return stand_in


def test_age_limit_is_a_setting_the_closer_reads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The closer's own reading of a ticket holds a record older than the stored limit."""
    monkeypatch.setattr(recorded, "load_store_setting", _stored)
    contained = ModelChangeContainment(
        repository="omnimarket", commit=MERGE, revision=REVISION, contained=True
    )
    monkeypatch.setattr(sources, "merged_changes_of", _returns((CHANGE,)))
    monkeypatch.setattr(sources, "containments_of", _returns((contained,)))
    monkeypatch.setenv("ONEX_SPRINT_CLOSER_STATE_DIR", str(tmp_path))
    live = sources.live_sources_from_env(tmp_path)
    old = datetime.now(UTC) - timedelta(seconds=SETTINGS.recorded_run_max_age_s + 60)
    monkeypatch.setattr(sources, "merged_states_of", _returns(STATES))
    live.limits = limits()
    live.recorded_runs = lambda _window_s: tuple([part] for part in _unit(old))
    answers = live._recorded_facts(TICKET, (CHECK,), ("omnimarket#1",))
    assert [a.reason for a in answers] == [EnumRecordedRunReason.TOO_OLD]


def test_age_limit_is_a_setting_the_closer_holds_when_it_is_unread(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A fresh record that would answer holds the ticket when neither a store nor the host's copy gives the limit."""
    monkeypatch.setattr(
        declared_source,
        "resolve_declared_overlay_store",
        inspect.unwrap(declared_source.resolve_declared_overlay_store),
    )
    monkeypatch.delenv("ONEX_SETTINGS_STORE_KIND", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    contained = ModelChangeContainment(
        repository="omnimarket", commit=MERGE, revision=REVISION, contained=True
    )
    monkeypatch.setattr(sources, "merged_changes_of", _returns((CHANGE,)))
    monkeypatch.setattr(sources, "containments_of", _returns((contained,)))
    monkeypatch.setattr(sources, "merged_states_of", _returns(STATES))
    monkeypatch.setenv("ONEX_SPRINT_CLOSER_STATE_DIR", str(tmp_path))
    live = sources.live_sources_from_env(tmp_path)
    fresh = datetime.now(UTC) - timedelta(seconds=60)
    live.limits = limits()
    live.recorded_runs = lambda _window_s: tuple([part] for part in _unit(fresh))

    held_all = live._recorded_facts(TICKET, (CHECK,), ("omnimarket#1",))
    assert len(held_all) == 1
    held = held_all[0]
    assert held.reason == EnumRecordedRunReason.LIMIT_UNREAD
    assert "recorded_run_max_age_s" in held.detail
    assert "sprint_closer_recorded_run" in held.detail

    monkeypatch.setattr(sources, "read_recorded_run_settings", lambda: (SETTINGS, None))
    answered_all = live._recorded_facts(TICKET, (CHECK,), ("omnimarket#1",))
    assert len(answered_all) == 1
    answered = answered_all[0]
    assert answered.reason == EnumRecordedRunReason.ANSWERED


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()


def _commit(repo: Path, text: str, message: str) -> str:
    (repo / "x.py").write_text(text)
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", message)
    return _git(repo, "rev-parse", "HEAD")


def test_run_answers_or_names_why_not_by_the_merged_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A branch head counts when it has the merge's files, and not when it holds the merge and more."""
    _git(tmp_path, "init", "-q", "-b", "dev")
    base = _commit(tmp_path, "1", "base")
    _git(tmp_path, "checkout", "-qb", "change")
    head = _commit(tmp_path, "2", "change")
    _git(tmp_path, "checkout", "-q", "dev")
    merge = _commit(tmp_path, "2", "squash")
    _git(tmp_path, "update-ref", "refs/remotes/origin/dev", merge)
    _git(tmp_path, "checkout", "-qb", "altered")
    altered = _commit(tmp_path, "3", "merge and another test")
    monkeypatch.setattr(lab_reading, "clone_path", _returns(tmp_path))
    overlay: Any = SimpleNamespace(
        pr_repositories=(SimpleNamespace(name="omnimarket", default_branch="dev"),)
    )
    asked = {base: base, merge: merge, head: merge, altered: None, "f" * 40: None}
    states = lab_reading.merged_states_of(
        [("omnimarket", revision) for revision in asked],
        (CHANGE.model_copy(update={"commit": merge}),),
        tmp_path,
        overlay,
    )
    assert {s.revision: s.commit for s in states} == asked
    merged = {s.revision: s.merged for s in states}
    assert merged == {
        base: True,
        merge: True,
        head: True,
        altered: False,
        "f" * 40: None,
    }


@pytest.mark.parametrize(
    ("acceptance", "bound"),
    [
        ({"accepted_by": "lane=b"}, True),
        ({"accepted_by": "lane=a"}, False),
        ({}, False),
    ],
)
def test_run_answers_or_names_why_not_only_for_a_binding_another_lane_accepted(
    acceptance: dict[str, str], bound: bool
) -> None:
    binding = {
        "label": "AC1",
        "criterion_hash": "0" * 64,
        "proposed_by": "lane=a",
        **acceptance,
        **({"accepted_at": "2026-01-01T00:00:00Z"} if acceptance else {}),
    }
    drafts = evidence_collector._draft_binding_labels(
        {"id": "dod-proof", "binds_ac": ["AC1"], "ac_bindings": [binding]}, ("AC1",)
    )
    _, _, (check,) = map_dod_checks(
        {
            "contract_repository": "OmniNode-ai/omnimarket",
            "contract_commit_sha": MERGE,
            "checks": [
                {
                    "evidence_id": "dod-proof",
                    "status": "skipped",
                    "binds_ac": ["AC1"],
                    "draft_binds_ac": list(drafts),
                    "lab_commands": [COMMAND],
                }
            ],
        }
    )
    assert check.contract_revision == ("omnimarket", MERGE)
    assert check.binds == (("AC1",) if bound else ())
    (answer,) = _answers((_record(label="AC1"),), check=check)
    assert answer.reason == EnumRecordedRunReason.ANSWERED
    eligibility = decide_eligibility(
        ModelTicketEvidence(
            ticket_id=TICKET,
            criteria=("AC1",),
            checks=(check,),
            recorded_runs=(answer,),
        )
    )
    unbound = "AC1 is bound by no dod_verify check" in str(eligibility.missing)
    assert unbound is not bound


@pytest.mark.parametrize(
    ("evidence_id", "expected"),
    [("omnimarket:dod-proof", ("omnimarket", MERGE)), ("other:dod-proof", None)],
)
def test_run_answers_or_names_why_not_by_the_contract_of_its_own_repository(
    evidence_id: str, expected: tuple[str, str] | None
) -> None:
    item = {
        "evidence_id": evidence_id,
        "status": "skipped",
        "lab_commands": [COMMAND],
    }
    state = {
        "contract_repository": "OmniNode-ai/omnimarket",
        "contract_commit_sha": MERGE,
        "checks": [item],
    }
    _, _, (check,) = map_dod_checks(state)
    assert check.contract_revision == expected


@pytest.mark.parametrize("contained", [True, False])
def test_run_answers_or_names_why_not_by_the_merge_its_files_equal(
    contained: bool,
) -> None:
    """A branch head stands for the merged change with its files, so that merge must contain every change."""
    same_files = ModelMergedState(
        repository="omnimarket", revision=REVISION, merged=True, commit=MERGE
    )
    other = CHANGE.model_copy(update={"name": "omnimarket#2", "commit": "c" * 40})
    (answer,) = recorded.recorded_run_answers(
        ticket_id=TICKET,
        checks=(CHECK,),
        runs=(_record(),),
        records_error=None,
        changes=(CHANGE, other),
        containments=tuple(
            ModelChangeContainment(
                repository="omnimarket", commit=commit, revision=MERGE, contained=held
            )
            for commit, held in ((MERGE, True), ("c" * 40, contained))
        ),
        settings=SETTINGS,
        limit_error=None,
        merged_states=(same_files, _state(MERGE)),
        now=NOW,
    )
    assert answer.reason == ("answered" if contained else "revision_lacks_change")


def test_run_answers_or_names_why_not_by_the_run_that_ended_last() -> None:
    failed = ModelRecordedCheckRun.model_validate(
        _fields(
            started_at=NOW - timedelta(seconds=100),
            ended_at=NOW - timedelta(seconds=10),
            exit_code=1,
        )
    )
    passed = ModelRecordedCheckRun.model_validate(
        _fields(
            started_at=NOW - timedelta(seconds=60),
            ended_at=NOW - timedelta(seconds=30),
            exit_code=0,
        )
    )
    answers = _answers((failed, passed))
    assert len(answers) == 1
    assert answers[0].reason is EnumRecordedRunReason.NONZERO_EXIT


def test_run_answers_or_names_why_not_by_no_other_repositorys_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _git(tmp_path, "init", "-b", "dev")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "Test")
    _commit(tmp_path, "1", "base")
    _git(tmp_path, "checkout", "-b", "change")
    change_head = _commit(tmp_path, "2", "change")
    _git(tmp_path, "checkout", "dev")
    merge = _commit(tmp_path, "2", "squash merge")
    _git(tmp_path, "update-ref", "refs/remotes/origin/dev", merge)
    monkeypatch.setattr(lab_reading, "clone_path", _returns(tmp_path))
    overlay = SimpleNamespace(
        pr_repositories=(SimpleNamespace(name="omnimarket", default_branch="dev"),)
    )
    states = lab_reading.merged_states_of(
        [("omnimarket", change_head)],
        (CHANGE.model_copy(update={"repository": "omnibase_infra", "commit": merge}),),
        tmp_path,
        overlay,
    )
    assert len(states) == 1
    assert states[0].merged is False


def test_run_answers_or_names_why_not_in_the_counts_unless_every_label_is_answered() -> (
    None
):
    state = {
        "checks": [{"evidence_id": "dod-proof", "status": "skipped"}],
        "verified_count": 0,
        "skipped_count": 1,
        "total_checks": 1,
        "status": "failed",
    }
    answers = (
        SimpleNamespace(
            evidence_id="dod-proof", reason=EnumRecordedRunReason.ANSWERED, detail="d"
        ),
        SimpleNamespace(
            evidence_id="dod-proof",
            reason=EnumRecordedRunReason.NONZERO_EXIT,
            detail="d",
        ),
    )
    result = recorded.count_answered(state, answers)
    assert result["checks"][0]["status"] == "skipped"
    assert result["verified_count"] == 0


def test_absent_record_is_not_a_failure_and_an_unread_topic_is_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[float] = []

    def broken(window_s: float) -> None:
        asked.append(window_s)
        raise TimeoutError("bus")

    fake = SimpleNamespace(
        recorded_runs=broken, closeout=None, overlay=None, limits=limits()
    )
    monkeypatch.setattr(
        sources, "read_recorded_run_settings", _returns((SETTINGS, None))
    )
    answers = sources.LiveSprintCloserSources._recorded_facts(
        fake, TICKET, (CHECK,), None
    )
    assert asked == [limits().projection_read_timeout_s]
    assert len(answers) >= 1
    assert all(
        answer.reason is EnumRecordedRunReason.RECORDS_UNREAD for answer in answers
    )
    assert all("TimeoutError" in answer.detail for answer in answers)


@pytest.mark.parametrize("unreadable", [0, 1], ids=["receipts", "requests"])
def test_absent_record_is_not_a_failure_and_a_failed_topic_read_is_unread(
    monkeypatch: pytest.MonkeyPatch, unreadable: int
) -> None:
    """The reader hands a failed read on: hidden, it would read as a check that was never run."""
    topics = recorded.record_topics()

    class _Reader:
        async def read_to_end(self, topic: str) -> tuple[ModelBusRecord, ...]:
            if topic == topics[unreadable]:
                raise ConnectionError("broker gone")
            return ()

    @asynccontextmanager
    async def bus() -> AsyncIterator[object]:
        yield object()

    monkeypatch.setattr(sources, "bind_bus_record_reader", lambda _: _Reader())
    monkeypatch.setattr(sources, "read_recorded_run_settings", lambda: (SETTINGS, None))
    monkeypatch.setattr(sources, "merged_changes_of", _returns(()))
    monkeypatch.setattr(sources, "merged_states_of", _returns(()))
    monkeypatch.setattr(sources, "containments_of", _returns(()))
    live: Any = SimpleNamespace(
        recorded_runs=lambda window_s: sources.read_every_record(bus, topics, window_s),
        limits=limits(),
        closeout=None,
        overlay=None,
    )
    answers = sources.LiveSprintCloserSources._recorded_facts(
        live, TICKET, (CHECK,), ()
    )
    assert len(answers) == 1
    answer = answers[0]
    assert answer.reason == EnumRecordedRunReason.RECORDS_UNREAD
    assert "ConnectionError" in answer.detail


@pytest.mark.parametrize("lab_first", [True, False])
def test_absent_record_is_not_a_failure_and_no_record_answers_a_mixed_item(
    monkeypatch: pytest.MonkeyPatch, lab_first: bool
) -> None:
    """A lab check beside a docker check, in either order: the item stays unrun and holds the ticket."""
    monkeypatch.setattr(EvidenceCollector, "lab_checks_by_record", True)
    pair = [{"check_value": COMMAND}, {"check_value": "docker compose ps"}]
    result = EvidenceCollector()._left_to_recorded_run(
        {"id": CHECK.evidence_id, "checks": pair if lab_first else pair[::-1]}, 0
    )
    assert result is not None
    item = {**result.model_dump(mode="json"), "binds_ac": ["AC1"]}
    (check,) = map_dod_checks({"checks": [item]})[2]
    assert check.lab_commands == ()
    good = _answers((ModelRecordedCheckRun.model_validate(_fields()),))
    assert good[0].reason == EnumRecordedRunReason.ANSWERED
    eligibility = decide_eligibility(
        ModelTicketEvidence(ticket_id=TICKET, checks=(check,), recorded_runs=good)
    )
    assert eligibility.verdict is EnumCloserVerdict.LEAVE
    assert any("did not run" in reason for reason in eligibility.missing)


def test_age_limit_is_a_setting_with_no_value_of_its_own() -> None:
    with pytest.raises(ValidationError, match="recorded_run_max_age_s"):
        ModelRecordedRunSettings.model_validate({})
