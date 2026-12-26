# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lab check is answered by the recorded run of it, never started and never counted as failed (OMN-28442)."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env
from pydantic import ValidationError

from omnimarket.models.criterion_reading.model_recorded_check_run import (
    EnumRecordedRunReason,
    ModelRecordedCheckRun,
    ModelRecordedRunSettings,
)
from omnimarket.models.model_dod_verify_state import EnumEvidenceCheckStatus
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers import (
    sprint_closer_recorded_run as recorded,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_sprint_closer_eligibility import (
    decide_eligibility,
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
) -> Any:
    return recorded.recorded_run_answers(
        ticket_id=TICKET,
        checks=(CHECK,),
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
    runs = recorded.record_run(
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
        recorded.record_run(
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
    assert recorded.run_in_checkout(command, repo, head, {"PATH": "/usr/bin:/bin"}) == 5


def test_record_topic_is_the_declared_one() -> None:
    assert recorded.record_topic() == "onex.evt.omnimarket.lab-check-run-recorded.v1"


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
