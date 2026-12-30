# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every attempt is kept, a conflict is named, and a partial reading is never shown as whole (OMN-28567)."""

from __future__ import annotations

import hashlib
import itertools
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.ci_job_record import ModelCiJobRecord
from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryOutcome,
    EnumDeliveryStep,
    ModelAlarmDelivery,
    ModelLabAlarmDeliveryRequest,
    ModelLabAlarmDeliveryResult,
)
from omnimarket.nodes.node_ci_job_record_collect_effect.handlers.handler_ci_job_record_collect import (
    HandlerCiJobRecordCollect,
)
from omnimarket.nodes.node_ci_job_record_collect_effect.models import (
    ModelCiJobCollectRequest,
    ModelCiJobCollectResult,
    ModelCiRunnerPool,
    ModelDeclaredLimit,
)

pytestmark = pytest.mark.unit

_START = datetime(2026, 12, 23, 1, 33, 12, tzinfo=UTC)
_NOW = _START + timedelta(hours=2)


def _at(minutes: float) -> str:
    return f"{_START + timedelta(minutes=minutes):%Y-%m-%d %H:%M:%S}Z"


def _message(*, attempt: str = "1", check_run_id: str | None = "7") -> str:
    def ctx(pairs: dict[str, str]) -> dict[str, object]:
        return {"t": 2, "d": [{"k": k, "v": v} for k, v in pairs.items()]}

    job = {
        "workflow_repository": "ExampleOrg/example-repo",
        "workflow_file_path": ".github/workflows/ci.yml",
        "workflow_sha": "abc",
    }
    if check_run_id is not None:
        job["check_run_id"] = check_run_id
    body = {
        "variables": {"system.github.job": {"value": "tests"}},
        "contextData": {
            "github": ctx(
                {
                    "repository": "ExampleOrg/example-repo",
                    "run_id": "51",
                    "run_attempt": attempt,
                }
            ),
            "job": ctx(job),
        },
    }
    return f"[{_at(0)} INFO Worker] Job message:\n {json.dumps(body, indent=2)}\n"


def _finished(minutes: float, result: str = "Canceled", **message: Any) -> str:
    return _message(**message) + (
        f"[{_at(minutes)} INFO JobRunner] Job result after all job steps finish: {result}\n"
    )


class _Logs:
    def __init__(self, logs: dict[str, str], unlisted: tuple[str, ...] = ()) -> None:
        self.logs = logs
        self.unlisted = unlisted

    def containers(self, *, timeout_s: float) -> list[str]:
        return sorted({n.split("/", 1)[0] for n in self.logs} | set(self.unlisted))

    def files(self, container: str, *, timeout_s: float) -> list[str]:
        if container in self.unlisted:
            raise OSError("docker exec exited 1")
        return [n.split("/", 1)[1] for n in self.logs if n.startswith(f"{container}/")]

    def read(self, name: str, *, timeout_s: float) -> str:
        return self.logs[name]


class _Limits:
    def declared(self, **_: object) -> ModelDeclaredLimit:
        return ModelDeclaredLimit(minutes=40, source="workflow_at_sha")


class _Deliver:
    def __init__(self) -> None:
        self.requests: list[ModelLabAlarmDeliveryRequest] = []

    def __call__(
        self, request: ModelLabAlarmDeliveryRequest
    ) -> ModelLabAlarmDeliveryResult:
        self.requests.append(request)
        return ModelLabAlarmDeliveryResult(
            correlation_id=request.correlation_id,
            condition=request.condition,
            outcome=EnumDeliveryOutcome.DELIVERED,
            deliveries=(
                ModelAlarmDelivery(
                    key=request.alarms[0].key,
                    channel=EnumDeliveryStep.DELIVERED,
                    ledger=EnumDeliveryStep.NOT_DUE,
                ),
            ),
            cleared=(),
            retried=(),
            state_kept=True,
        )


_POOLS = (
    ModelCiRunnerPool(
        host="a", pool="ci", container_pattern=r"a-ci-\d+", expected_containers=2
    ),
    ModelCiRunnerPool(
        host="a", pool="mq", container_pattern=r"a-ci-mq-\d+", expected_containers=1
    ),
    ModelCiRunnerPool(
        host="b", pool="far", container_pattern=r"b-far-\d+", expected_containers=1
    ),
)


def _tick(
    state: Path, logs: _Logs, deliver: _Deliver, **request: Any
) -> ModelCiJobCollectResult:
    handler = HandlerCiJobRecordCollect(
        logs=logs, limits=_Limits(), state_dir=state, deliver=deliver
    )
    request.setdefault("runner_pools", _POOLS)
    return handler.handle(ModelCiJobCollectRequest(now=_NOW, **request))


def _records(state: Path) -> list[ModelCiJobRecord]:
    return [
        ModelCiJobRecord.model_validate_json(p.read_bytes())
        for p in sorted((state / "records").glob("*.json"))
    ]


def test_attempts_are_two_records_and_a_second_reading_adds_none(
    tmp_path: Path,
) -> None:
    deliver = _Deliver()
    logs = _Logs(
        {
            "a-ci-1/Worker_1.log": _finished(41, attempt="1"),
            "a-ci-1/Worker_2.log": _finished(42, attempt="2"),
        }
    )
    first = _tick(tmp_path, logs, deliver)
    logs.logs["a-ci-2/Worker_1.log"] = logs.logs["a-ci-1/Worker_1.log"]
    second = _tick(tmp_path, logs, deliver)

    assert (first.stored, second.stored, second.conflicts) == (2, 0, ())
    assert sorted(r.run_attempt for r in _records(tmp_path)) == ["1", "2"]
    assert len(deliver.requests) == 2
    assert len({r.alarms[0].subject for r in deliver.requests}) == 2


@pytest.mark.parametrize("probe", [False, True])
def test_conflict_is_named_and_the_stored_record_is_kept(
    tmp_path: Path, probe: bool
) -> None:
    deliver = _Deliver()
    _tick(tmp_path, _Logs({"a-ci-1/Worker_1.log": _finished(41)}), deliver)
    held = _records(tmp_path)

    other = _Logs({"a-ci-2/Worker_9.log": _finished(12, "Succeeded")})
    result = _tick(tmp_path, other, deliver, probe=probe)

    (named,) = result.conflicts
    assert "run 51 attempt 1 job 7" in named
    assert "a-ci-2/Worker_9.log" in named
    assert result.stored == 0
    assert _records(tmp_path) == held
    if not probe:
        assert (tmp_path / "last-run.json").read_text().count("Worker_9") == 1


def test_old_state_restart_keeps_records_and_marks_and_alarms_nothing_again(
    tmp_path: Path,
) -> None:
    def digest(*parts: str) -> str:
        return hashlib.sha256("|".join(parts).encode()).hexdigest()[:32]

    old = ModelCiJobRecord(
        repository="ExampleOrg/example-repo",
        job="tests",
        start=_START,
        end=_START + timedelta(minutes=41),
        conclusion="cancelled",
        declared_limit_minutes=40,
        limit_source="workflow_at_sha",
        run_id="51",
        job_id="7",
    )
    stem = digest("ExampleOrg/example-repo", "51", "7")
    for sub, name, text in (
        ("records", f"{stem}.json", old.model_dump_json()),
        ("alarmed", stem, _NOW.isoformat()),
    ):
        (tmp_path / sub).mkdir()
        (tmp_path / sub / name).write_text(text + "\n")
    deliver = _Deliver()

    # The log is still there and its seen mark is not: the worst restart.
    result = _tick(tmp_path, _Logs({"a-ci-1/Worker_1.log": _finished(41)}), deliver)

    assert (result.stored, result.conflicts, deliver.requests) == (0, (), [])
    assert _records(tmp_path) == [old]
    assert (tmp_path / "alarmed" / stem).exists()

    # A second attempt under the same job id is new and alarms once.
    second = _Logs({"a-ci-1/Worker_2.log": _finished(42, attempt="2")})
    assert _tick(tmp_path, second, deliver).stored == 1
    assert len(_records(tmp_path)) == 2
    assert len(deliver.requests) == 1


def _sized(job_id: str, limit: int, end: float = 38) -> ModelCiJobRecord:
    return ModelCiJobRecord(
        repository="ExampleOrg/example-repo",
        job="tests",
        start=_START,
        end=_START + timedelta(minutes=end),
        conclusion="success",
        declared_limit_minutes=limit,
        run_id="51",
        job_id=job_id,
    )


def test_equal_ends_conflict_is_named_and_sizes_nothing_in_every_order(
    tmp_path: Path,
) -> None:
    runs = [_sized("1", 40), _sized("2", 90), _sized("3", 40, end=30)]
    for index, order in enumerate(itertools.permutations(runs)):
        state = tmp_path / str(index)
        (state / "records").mkdir(parents=True)
        for position, run in enumerate(order):
            (state / "records" / f"{position}.json").write_text(run.model_dump_json())
        result = _tick(state, _Logs({}), _Deliver())
        assert result.declared_below_computed == ()
        (conflict,) = result.limit_conflicts
        assert (conflict.job, conflict.declared_limit_minutes) == ("tests", (40, 90))


def test_equal_ends_conflict_is_settled_by_agreement_or_a_newer_run(
    tmp_path: Path,
) -> None:
    (tmp_path / "records").mkdir()
    for position, run in enumerate([_sized("1", 40), _sized("2", 40)]):
        (tmp_path / "records" / f"{position}.json").write_text(run.model_dump_json())
    result = _tick(tmp_path, _Logs({}), _Deliver())
    assert result.limit_conflicts == ()
    assert [f.declared_limit_minutes for f in result.declared_below_computed] == [40]


def _status(result: ModelCiJobCollectResult) -> dict[str, str]:
    return {entry.pool: entry.status for entry in result.pool_coverage}


def test_fleet_coverage_names_every_declared_pool(tmp_path: Path) -> None:
    logs = _Logs(
        {
            "a-ci-1/Worker_1.log": _finished(10, "Succeeded"),
            "a-ci-mq-1/Worker_1.log": _message(check_run_id="8"),
            "unrelated-ci-runner-1/Worker_1.log": _finished(41, check_run_id="9"),
        }
    )
    result = _tick(tmp_path, logs, _Deliver())

    # One of the two expected containers is not running; the far host is not read here.
    assert _status(result) == {"ci": "missing", "mq": "read", "far": "unread"}
    assert (result.stored, result.unfinished, result.coverage_complete) == (1, 1, False)


def test_fleet_coverage_never_shows_a_partial_reading_as_read(tmp_path: Path) -> None:
    logs = _Logs(
        {"a-ci-1/Worker_1.log": _finished(10, "Succeeded")},
        unlisted=("a-ci-2", "a-ci-mq-1"),
    )
    result = _tick(tmp_path, logs, _Deliver())
    assert _status(result)["ci"] == "unread"
    assert _status(result)["mq"] == "unread"

    whole = _Logs(
        {f"{c}/Worker_1.log": _message() for c in ("a-ci-1", "a-ci-2", "a-ci-mq-1")}
    )
    full = _tick(tmp_path, whole, _Deliver(), runner_pools=_POOLS[:2])
    assert full.coverage_complete


def test_fleet_coverage_of_a_failed_listing_is_unread_not_empty(tmp_path: Path) -> None:
    class _Down(_Logs):
        def containers(self, **_: float) -> list[str]:
            raise OSError("docker ps exited 1")

    result = _tick(tmp_path, _Down({}), _Deliver())

    assert result.listing_failed
    assert set(_status(result).values()) == {"unread"}


def test_fleet_coverage_reads_the_pools_the_runtime_declares(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(
        "ONEX_CI_RUNNER_POOLS",
        "[{host: a, pool: odd, container_pattern: 'worker-.*'}]",
    )
    logs = _Logs({"worker-x/Worker_1.log": _finished(10, "Succeeded")})

    result = _tick(tmp_path, logs, _Deliver(), runner_pools=())

    assert (result.stored, _status(result)) == (1, {"odd": "read"})
    assert result.coverage_complete


def test_fleet_coverage_with_no_declared_pool_is_never_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ONEX_CI_RUNNER_POOLS", raising=False)
    logs = _Logs(
        {
            "x-ci-runner-1/Worker_1.log": _finished(10, "Succeeded"),
            "postgres/Worker_1.log": _finished(41, check_run_id="9"),
        }
    )

    result = _tick(tmp_path / "state", logs, _Deliver(), runner_pools=())

    assert (result.stored, _status(result)) == (1, {"undeclared": "unread"})
    assert not result.coverage_complete


@pytest.mark.parametrize(
    ("lines", "conclusion"),
    [
        (
            (
                "ERR  JobRunner] Job is cancelled during initialize.",
                "INFO JobRunner] Raising job completed against run service",
            ),
            "cancelled",
        ),
        (
            ("ERR  JobRunner] Job initialize failed.", "INFO Worker] Job completed."),
            "failure",
        ),
    ],
)
def test_parser_coverage_of_a_job_that_ends_while_it_initializes(
    tmp_path: Path, lines: tuple[str, str], conclusion: str
) -> None:
    text = _message() + "".join(f"[{_at(1)} {line}\n" for line in lines)
    logs = _Logs({"a-ci-1/Worker_1.log": text})

    first = _tick(tmp_path, logs, _Deliver())
    again = _tick(tmp_path, logs, _Deliver())

    assert (first.stored, first.unfinished, again.stored) == (1, 0, 0)
    assert [r.conclusion for r in _records(tmp_path)] == [conclusion]


def test_parser_coverage_counts_refusals_by_reason(tmp_path: Path) -> None:
    logs = _Logs(
        {
            "a-ci-1/Worker_1.log": _finished(1, check_run_id=None),
            "a-ci-1/Worker_2.log": f"[{_at(1)} INFO Worker] Job completed.\n",
            "a-ci-1/Worker_3.log": _message() + _finished(1),
            "a-ci-1/Worker_4.log": _finished(1, "Abandoned"),
            "a-ci-1/Worker_5.log": _message(),
            "a-ci-1/Worker_6.log": "",
        }
    )
    result = _tick(tmp_path, logs, _Deliver())

    assert result.refused_by_reason == {
        "no_identity": 2,
        "two_identities": 1,
        "unknown_result": 1,
    }
    assert (result.stored, result.unfinished, len(result.unreadable)) == (0, 2, 4)
