# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lab check is answered by the recorded run of it, never started and never counted as failed (OMN-28442)."""

from __future__ import annotations

import functools
import os
import subprocess
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env
from pydantic import ValidationError

from omnimarket.enums.enum_dod_verify_execution_audience import (
    EnumDodVerifyExecutionAudience,
)
from omnimarket.models.criterion_reading.model_recorded_check_run import (
    EnumRecordedRunReason,
    ModelRecordedCheckRun,
    ModelRecordedRunSettings,
)
from omnimarket.models.model_dod_verify_state import EnumEvidenceCheckStatus
from omnimarket.nodes.node_dod_verify import __main__ as dod_cli
from omnimarket.nodes.node_dod_verify.handlers.handler_dod_verify import (
    HandlerDodVerify,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_start_command import (
    ModelDodVerifyStartCommand,
)
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)
from omnimarket.nodes.node_lab_check_record_effect import (
    runtime_lab_check_record as recorder_cli,
)
from omnimarket.nodes.node_lab_check_record_effect.handlers import (
    handler_lab_check_record as recorder,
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
    ModelTestTarget,
    ModelTicketEvidence,
)

TICKET = "OMN-1"
REVISION = "a" * 40
MERGE = "b" * 40
NOW = datetime(2026, 1, 2, tzinfo=UTC)
COMMAND = (
    "onex lab-work run --bus-lane dev --repo OmniNode-ai/omnimarket "
    '--sha "$(git rev-parse HEAD)" --lane x -- uv run pytest tests/x.py'
)
CHECK = ModelCheckResult(
    evidence_id="dod-proof", status=EnumCheckStatus.NOT_RUN, lab_commands=(COMMAND,)
)
CHANGE = ModelMergedChange(
    repository="omnimarket", name="omnimarket#1", commit=MERGE, merged_at=NOW
)
SETTINGS = ModelRecordedRunSettings(
    recorded_run_max_age_s=3600, writer_lookback_s=86400
)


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
    writers: tuple[str, ...] | None = ("writer-lane",),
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
        writer_lanes=writers,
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
        ({}, {"writers": None}, "writers_unread", "could not be read"),
        ({}, {"writers": ()}, "no_writer_recorded", "no claim row names a lane"),
        ({"producer_lane": "writer-lane"}, {}, "produced_by_writer", "writer-lane"),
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


def test_run_answers_or_names_why_not_from_claim_rows() -> None:
    rows = (
        "2026-01-01T00:00:00Z | CLAIM | lane=writer-lane | ticket=OMN-1 | x",
        "2026-01-03T00:00:00Z | CLAIM | lane=reader-lane | ticket=OMN-1 | x",
        "2026-01-01T00:00:00Z | CLAIM | lane=other | ticket=OMN-11 | x",
        "2026-01-01T00:00:00Z | STATUS | lane=status | ticket=OMN-1 | x",
    )
    assert recorded.writer_lanes_from_rows(TICKET, rows, NOW) == ("writer-lane",)


def test_absent_record_is_not_a_failure() -> None:
    (answer,) = _answers(())
    assert answer.reason == EnumRecordedRunReason.NO_RECORDED_RESULT
    eligibility = _verdict((answer,))
    assert eligibility.verdict is EnumCloserVerdict.LEAVE
    assert eligibility.missing == ("lab check dod-proof: no recorded result",)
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


def _repository(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "omnimarket"
    (repo / "contracts").mkdir(parents=True)
    contract = {
        "dod_evidence": [
            {"id": "dod-proof", "checks": [{"check_value": COMMAND}]},
        ]
    }
    (repo / "contracts" / f"{TICKET}.yaml").write_text(yaml.safe_dump(contract))
    for args in (
        ("init", "-q"),
        ("add", "."),
        ("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "c"),
    ):
        subprocess.run(
            ["git", "-C", str(repo), *args],
            check=True,
            env=scrub_git_location_env(os.environ),
        )
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()
    return repo, head


def _exits(code: int) -> Callable[[str, Path, str, Mapping[str, str]], int]:
    def execute(*args: object) -> int:
        return code

    return execute


def _discard(run: ModelRecordedCheckRun) -> None:
    return None


@pytest.mark.parametrize("code", [0, 7])
def test_recorder_publishes_what_ran(tmp_path: Path, code: int) -> None:
    repo, head = _repository(tmp_path)
    published: list[ModelRecordedCheckRun] = []
    runs = recorder.record_run(
        ticket_id=TICKET,
        repo_dir=repo,
        revision=head,
        evidence_id=None,
        environ={"ONEX_LANE": "recorder-lane"},
        publish=published.append,
        execute=_exits(code),
        host="a-lab-host",
    )
    assert tuple(published) == runs
    (run,) = runs
    assert (run.exit_code, run.command, run.revision) == (code, COMMAND, head)
    assert (run.label, run.producer_lane) == ("unbound", "recorder-lane")


def test_recorder_publishes_what_ran_only_with_every_input(tmp_path: Path) -> None:
    repo, head = _repository(tmp_path)
    with pytest.raises(ValueError, match="ONEX_LANE"):
        recorder.record_run(
            ticket_id=TICKET,
            repo_dir=repo,
            revision=head,
            evidence_id=None,
            environ={},
            publish=_discard,
        )


def test_recorder_publishes_what_ran_in_a_checkout_of_the_revision(
    tmp_path: Path,
) -> None:
    repo, head = _repository(tmp_path)
    command = f'test "$(git rev-parse HEAD)" = {head}; exit 5'
    assert recorder.run_in_checkout(command, repo, head, {"PATH": "/usr/bin:/bin"}) == 5


def test_record_topic_is_the_declared_one() -> None:
    assert recorded.record_topic() == "onex.evt.omnimarket.lab-check-run-recorded.v1"
    assert recorder.record_topic() == recorded.record_topic()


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
            "checks": [
                {
                    "evidence_id": "dod-proof",
                    "status": "skipped",
                    "binds_ac": ["AC1"],
                    "draft_binds_ac": drafts,
                    "lab_commands": [COMMAND],
                }
            ]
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
        writer_lanes=("writer-lane",),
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
        writer_lanes=("writer-lane",),
        now=NOW,
    )
    assert answer.reason == EnumRecordedRunReason.REVISION_LACKS_CHANGE
    assert "omnimarket#2" in answer.detail


def test_run_answers_or_names_why_not_for_a_writer_between_two_merges() -> None:
    changes = tuple(
        ModelMergedChange(
            repository="omnimarket",
            name=f"omnimarket#{day}",
            commit=MERGE,
            merged_at=datetime(2026, 1, day, tzinfo=UTC),
        )
        for day in (1, 3)
    )

    def rows(since: datetime, ticket_id: str) -> tuple[str, ...]:
        return ("2026-01-02T00:00:00Z | CLAIM | lane=second | ticket=OMN-1 | x",)

    assert recorded.read_writer_lanes(TICKET, changes, 3600, rows) == ("second",)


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
        writer_lanes=("writer-lane",),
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
        writer_lanes=("writer-lane",),
        now=NOW,
    )
    eligibility = decide_eligibility(
        ModelTicketEvidence(ticket_id=TICKET, checks=(check,), recorded_runs=answers)
    )
    assert "lab check dod-proof: no recorded result" in eligibility.missing


def test_run_answers_or_names_why_not_from_the_publications() -> None:
    mine = _record()
    published = [
        _record(ticket_id="OMN-2").model_dump_json().encode(),
        mine.model_dump_json().encode(),
    ]
    assert recorded.read_recorded_runs(TICKET, published) == (mine,)
    # A publication that cannot be read may be a newer run of this ticket.
    with pytest.raises(ValueError, match="Expecting value"):
        recorded.read_recorded_runs(TICKET, [*published, b"not json"])


@pytest.mark.parametrize("label", ["AC1", "AC2", "unbound"])
def test_run_answers_or_names_why_not_when_every_binding_is_retired(
    label: str,
) -> None:
    # dod_verify leaves a retired label out; the recorder still labels the run as the contract lists it.
    _, _, (check,) = map_dod_checks(
        {
            "checks": [
                {
                    "evidence_id": "dod-proof",
                    "status": "skipped",
                    "binds_ac": [],
                    "lab_commands": [COMMAND],
                }
            ]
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


@pytest.mark.parametrize("lane", ["writer", "writer-lane-2", "a-writer-lane"])
def test_run_answers_or_names_why_not_for_a_lane_named_like_a_writer(
    lane: str,
) -> None:
    (answer,) = _answers((_record(producer_lane=lane),))
    assert answer.reason == EnumRecordedRunReason.ANSWERED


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
        writer_lanes=("writer-lane",),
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
    dod = sources.live_sources_from_env(tmp_path).dod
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
    run = _record(started_at=old, ended_at=old)
    live.recorded_runs = lambda: [run.model_dump_json().encode()]
    live.claim_rows = _returns(
        ("2026-01-01T00:00:00Z | CLAIM | lane=writer-lane | ticket=OMN-1 | x",)
    )
    (answer,) = live._recorded_facts(TICKET, (CHECK,), ("omnimarket#1",))
    assert answer.reason == EnumRecordedRunReason.TOO_OLD


def test_recorder_publishes_what_ran_at_the_named_revision(tmp_path: Path) -> None:
    repo, first = _repository(tmp_path)
    subprocess.run(
        [
            *("git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"),
            *("commit", "-q", "--allow-empty", "-m", "later"),
        ],
        check=True,
        env=scrub_git_location_env(os.environ),
    )
    command = f'test "$(git rev-parse HEAD)" = {first}; exit $((5 + $?))'
    assert (
        recorder.run_in_checkout(command, repo, first, {"PATH": "/usr/bin:/bin"}) == 5
    )


def test_recorder_publishes_what_ran_under_every_label(tmp_path: Path) -> None:
    repo, _ = _repository(tmp_path)
    contract = {
        "dod_evidence": [
            {
                "id": "dod-proof",
                "binds_ac": ["AC1", "AC2"],
                "checks": [{"check_value": COMMAND}],
            }
        ]
    }
    (repo / "contracts" / f"{TICKET}.yaml").write_text(yaml.safe_dump(contract))
    for args in (
        ("add", "."),
        ("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "two"),
    ):
        subprocess.run(
            ["git", "-C", str(repo), *args],
            check=True,
            env=scrub_git_location_env(os.environ),
        )
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()
    published: list[ModelRecordedCheckRun] = []
    recorder.record_run(
        ticket_id=TICKET,
        repo_dir=repo,
        revision=head,
        evidence_id=None,
        environ={"ONEX_LANE": "recorder-lane"},
        publish=published.append,
        execute=_exits(0),
    )
    assert [run.label for run in published] == ["AC1", "AC2"]


def test_recorder_publishes_what_ran_from_the_command_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, head = _repository(tmp_path)
    monkeypatch.setenv("ONEX_LANE", "recorder-lane")
    monkeypatch.setattr(
        recorder,
        "record_run",
        functools.partial(recorder.record_run, execute=_exits(7), host="a-lab-host"),
    )
    published: list[ModelRecordedCheckRun] = []

    def publish(run: ModelRecordedCheckRun, **target: object) -> None:
        published.append(run)

    monkeypatch.setattr(recorder, "publish_recorded_run", publish)
    result = recorder_cli.main(
        [
            *("--ticket", "OMN-1", "--repo-dir", str(repo), "--revision", head),
        ]
    )

    assert result == 7
    assert [(run.exit_code, run.revision) for run in published] == [(7, head)]
