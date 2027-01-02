# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Runner worker logs become one stored record per job and one alarm per job cut at its limit (OMN-28197)."""

from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.models.ci_job_record import ModelCiJobRecord
from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryOutcome,
    EnumDeliveryStep,
    ModelAlarmDelivery,
    ModelLabAlarmDeliveryRequest,
    ModelLabAlarmDeliveryResult,
)
from omnimarket.nodes.node_ci_job_record_collect_effect.adapters.declared_limit_clone import (
    CloneDeclaredLimits,
)
from omnimarket.nodes.node_ci_job_record_collect_effect.handlers.handler_ci_job_record_collect import (
    HandlerCiJobRecordCollect,
)
from omnimarket.nodes.node_ci_job_record_collect_effect.models import (
    ModelCiJobCollectRequest,
    ModelCiRunnerPool,
    ModelDeclaredLimit,
)

pytestmark = pytest.mark.unit

_START = datetime(2026, 12, 23, 1, 33, 12, tzinfo=UTC)
_NOW = _START + timedelta(hours=2)
_ROOT = Path(__file__).resolve().parents[3]
_ANY_POOL = ModelCiRunnerPool(host="a", pool="any", container_pattern=r"r\d+")


def _log(
    check_run_id: int,
    minutes: float | None,
    result: str = "Canceled",
    job: str = "plugin-serial-tests",
) -> str:
    def ctx(pairs: dict[str, str]) -> dict[str, object]:
        return {"t": 2, "d": [{"k": k, "v": v} for k, v in pairs.items()]}

    message = {
        "jobId": "371c2d26",
        "jobDisplayName": f"{job} (x)",
        "variables": {"system.github.job": {"value": job}},
        "contextData": {
            "github": ctx(
                {
                    "repository": "ExampleOrg/example-repo",
                    "run_id": "51207716545",
                    "run_attempt": "1",
                }
            ),
            "job": ctx(
                {
                    "check_run_id": str(check_run_id),
                    "workflow_repository": "ExampleOrg/example-repo",
                    "workflow_file_path": ".github/workflows/ci.yml",
                    "workflow_sha": "abc",
                }
            ),
        },
    }
    text = f"[{_START:%Y-%m-%d %H:%M:%S}Z INFO Worker] Job message:\n {json.dumps(message, indent=2)}\n"
    text += f"[{_START:%Y-%m-%d %H:%M:%S}Z INFO JobRunner] Starting the job execution context.\n"
    if minutes is None:
        return text
    end = _START + timedelta(minutes=minutes)
    return (
        text
        + f"[{end:%Y-%m-%d %H:%M:%S}Z INFO JobRunner] Job result after all job steps finish: {result}\n"
    )


class _Logs:
    def __init__(self, logs: dict[str, str]) -> None:
        self.logs = logs

    def containers(self, **_: float) -> list[str]:
        return sorted({n.split("/", 1)[0] for n in self.logs})

    def files(self, container: str, **_: float) -> list[str]:
        return [n.split("/", 1)[1] for n in self.logs if n.startswith(f"{container}/")]

    def read(self, name: str, **_: float) -> str:
        return self.logs[name]


class _Limits:
    def __init__(self, minutes: int | None = 40) -> None:
        self.minutes = minutes

    def declared(self, **_: object) -> ModelDeclaredLimit:
        return ModelDeclaredLimit(minutes=self.minutes, source="workflow_at_sha")


class _Deliver:
    def __init__(self, fail: int = 0) -> None:
        self.requests: list[ModelLabAlarmDeliveryRequest] = []
        self.fail = fail

    def __call__(
        self, request: ModelLabAlarmDeliveryRequest
    ) -> ModelLabAlarmDeliveryResult:
        self.requests.append(request)
        failed = self.fail > 0
        self.fail -= 1
        return ModelLabAlarmDeliveryResult(
            correlation_id=request.correlation_id,
            condition=request.condition,
            outcome=EnumDeliveryOutcome.FAILED
            if failed
            else EnumDeliveryOutcome.DELIVERED,
            deliveries=(
                ModelAlarmDelivery(
                    key=request.alarms[0].key,
                    channel=EnumDeliveryStep.FAILED
                    if failed
                    else EnumDeliveryStep.DELIVERED,
                    ledger=EnumDeliveryStep.NOT_DUE,
                ),
            ),
            cleared=(),
            retried=(),
            state_kept=True,
        )


def _tick(
    tmp_path: Path,
    logs: dict[str, str],
    deliver: _Deliver,
    *,
    limit: int | None = 40,
    probe: bool = False,
    now: datetime = _NOW,
):
    handler = HandlerCiJobRecordCollect(
        logs=_Logs(logs),
        limits=_Limits(limit),
        state_dir=tmp_path,
        deliver=deliver,
    )
    return handler.handle(
        ModelCiJobCollectRequest(now=now, probe=probe, runner_pools=(_ANY_POOL,))
    )


def _records(tmp_path: Path) -> list[ModelCiJobRecord]:
    return [
        ModelCiJobRecord.model_validate_json(path.read_bytes())
        for path in sorted((tmp_path / "records").glob("*.json"))
    ]


def test_each_finished_job_is_stored_once_with_the_named_fields(tmp_path: Path) -> None:
    logs = {
        "r1/Worker_a.log": _log(1, 40.3),
        "r1/Worker_b.log": _log(2, 3, "Succeeded", job="lint"),
        "r1/Worker_c.log": _log(3, None),
    }
    first = _tick(tmp_path, logs, _Deliver())
    again = _tick(tmp_path, logs, _Deliver())

    assert (first.stored, first.unfinished, again.stored) == (2, 1, 0)
    rows = _records(tmp_path)
    assert len(rows) == 2
    cut = next(r for r in rows if r.job == "plugin-serial-tests")
    assert cut.repository == "ExampleOrg/example-repo"
    assert cut.start == _START
    assert cut.end == _START + timedelta(minutes=40.3)
    assert (cut.conclusion, cut.declared_limit_minutes) == ("cancelled", 40)


def test_one_alarm_per_job_ended_at_its_limit_once(tmp_path: Path) -> None:
    deliver = _Deliver()
    logs = {
        "r1/Worker_a.log": _log(1, 40.3),
        "r2/Worker_b.log": _log(2, 41),
        "r1/Worker_c.log": _log(3, 12),
        "r1/Worker_d.log": _log(4, 41, "Failed"),
    }
    first = _tick(tmp_path, logs, deliver)
    second = _tick(tmp_path, logs, deliver)

    assert (first.alarms_raised, second.alarms_raised) == (2, 0)
    assert len(deliver.requests) == 2
    subjects = {r.alarms[0].subject for r in deliver.requests}
    assert len(subjects) == 2
    assert all("40" in r.alarms[0].detail for r in deliver.requests)


def test_a_failed_delivery_is_retried_on_the_next_tick(tmp_path: Path) -> None:
    deliver = _Deliver(fail=1)
    logs = {"r1/Worker_a.log": _log(1, 40.3)}
    first = _tick(tmp_path, logs, deliver)
    # The container may be gone by the next tick: the stored record carries the retry.
    second = _tick(tmp_path, {}, deliver)
    third = _tick(tmp_path, {}, deliver)

    assert (first.alarms_raised, first.alarms_failed) == (0, 1)
    assert (second.alarms_raised, third.alarms_raised) == (1, 0)
    assert len(deliver.requests) == 2


def test_probe_writes_and_sends_nothing(tmp_path: Path) -> None:
    deliver = _Deliver()
    result = _tick(tmp_path, {"r1/Worker_a.log": _log(1, 40.3)}, deliver, probe=True)

    assert result.read == 1
    assert result.limit_hits == 1
    assert deliver.requests == []
    assert list(tmp_path.rglob("*")) == []


def test_an_old_cut_job_is_stored_but_not_alarmed(tmp_path: Path) -> None:
    deliver = _Deliver()
    result = _tick(
        tmp_path,
        {"r1/Worker_a.log": _log(1, 40.3)},
        deliver,
        now=_NOW + timedelta(days=3),
    )

    assert (result.stored, result.alarms_raised) == (1, 0)
    assert deliver.requests == []


def test_an_unknown_declared_limit_is_counted_and_not_alarmed(tmp_path: Path) -> None:
    deliver = _Deliver()
    result = _tick(tmp_path, {"r1/Worker_a.log": _log(1, 400)}, deliver, limit=None)

    assert (result.stored, result.unknown_limit, result.alarms_raised) == (1, 1, 0)


def test_declared_limit_is_read_from_the_workflow_in_the_clone(tmp_path: Path) -> None:
    clone = tmp_path / "example-repo"
    workflow = clone / ".github/workflows/ci.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text(
        "jobs:\n"
        "  cut:\n    timeout-minutes: 40\n"
        "  open:\n    runs-on: x\n"
        "  computed:\n    timeout-minutes: ${{ inputs.timeout }}\n"
    )
    git = [
        "git",
        "-C",
        str(clone),
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.invalid",
    ]
    # A fresh environment: a hook's GIT_DIR must not retarget these commands.
    subprocess.run(
        ["git", "init", "-q", str(clone)],
        check=True,
        env=scrub_git_location_env(os.environ),
    )
    for args in (
        ["add", "."],
        ["commit", "-qm", "x"],
        ["update-ref", "refs/remotes/origin/HEAD", "HEAD"],
    ):
        subprocess.run(
            [*git, *args], check=True, env=scrub_git_location_env(os.environ)
        )

    def read(job: str) -> tuple[int | None, str]:
        limit = CloneDeclaredLimits(tmp_path).declared(
            repository="ExampleOrg/example-repo",
            path=".github/workflows/ci.yml",
            sha="0" * 40,
            job=job,
            timeout_s=30,
        )
        return limit.minutes, limit.source

    assert read("cut") == (40, "workflow_at_default")
    assert read("open") == (360, "workflow_at_default")
    assert read("computed") == (None, "unknown")
    assert read("absent") == (None, "unknown")


def test_the_contract_declares_the_host_unit_and_the_installer_schedules_it() -> None:
    nodes = _ROOT / "src/omnimarket/nodes"
    contract = yaml.safe_load(
        (nodes / "node_ci_job_record_collect_effect/contract.yaml").read_text()
    )
    unit = contract["runtime_dispatch"]["host_unit"]["unit"]
    installer = yaml.safe_load(
        (nodes / "node_host_installer_registry_units/contract.yaml").read_text()
    )

    def find(node: object) -> dict[str, object] | None:
        if isinstance(node, dict):
            if unit in node:
                return node[unit]
            for value in node.values():
                found = find(value)
                if found:
                    return found
        return None

    declared = find(installer)
    assert declared is not None
    assert declared["schedule"]["start_interval"] > 0
    # The alarm delivery the tick calls refuses to run with no declared state root.
    assert declared["environment"]["ONEX_STATE_DIR"] == "{registry_root}/.onex_state"
    assert str(declared["module"]).startswith(
        "omnimarket.nodes.node_ci_job_record_collect_effect."
    )


def test_declared_below_computed_names_the_repository_and_job(tmp_path: Path) -> None:
    # 38 min successes size the job at 38 x 1.25 = 47.5, rounded up to 50.
    logs = {
        "r1/Worker_a.log": _log(1, 38, "Succeeded", job="slow"),
        "r1/Worker_b.log": _log(2, 30, "Succeeded", job="slow"),
        # A failed run is not a finished duration and sizes nothing.
        "r1/Worker_c.log": _log(3, 39, "Failed", job="quick"),
        "r1/Worker_d.log": _log(4, 10, "Succeeded", job="quick"),
        # 32 min sizes to exactly the declared 40: not below it.
        "r1/Worker_e.log": _log(5, 32, "Succeeded", job="exact"),
    }
    result = _tick(tmp_path, logs, _Deliver())

    assert [
        (f.repository, f.job, f.declared_limit_minutes, f.computed_limit_minutes)
        for f in result.declared_below_computed
    ] == [("ExampleOrg/example-repo", "slow", 40, 50)]


def test_declared_below_computed_counts_a_cut_run_as_censored_at_its_limit(
    tmp_path: Path,
) -> None:
    logs = {
        "r1/Worker_a.log": _log(1, 46, job="cut"),
        # Cancelled well before its limit: says nothing about the duration.
        "r1/Worker_b.log": _log(2, 39, job="stopped-early", result="Canceled"),
    }
    result = _tick(tmp_path, logs, _Deliver())

    (finding,) = result.declared_below_computed
    assert finding.job == "cut"
    # The 40 min limit enters the sample, never the 46 min the log ran to.
    assert (finding.computed_limit_minutes, finding.censored_runs) == (50, 1)


def test_declared_below_computed_reads_stored_records_and_the_newest_limit(
    tmp_path: Path,
) -> None:
    _tick(tmp_path, {"r1/Worker_a.log": _log(1, 38, "Succeeded")}, _Deliver())
    later = _tick(tmp_path, {}, _Deliver())
    assert [f.job for f in later.declared_below_computed] == ["plugin-serial-tests"]

    # A probe judges what it read without writing it.
    probed = _tick(
        tmp_path / "empty",
        {"r1/Worker_a.log": _log(1, 38, "Succeeded")},
        _Deliver(),
        probe=True,
    )
    assert [f.job for f in probed.declared_below_computed] == ["plugin-serial-tests"]

    # The limit the newest run declared is the one judged.
    raised = _tick(
        tmp_path,
        {"r2/Worker_b.log": _log(2, 39, "Succeeded")},
        _Deliver(),
        limit=60,
        now=_NOW + timedelta(minutes=10),
    )
    assert raised.declared_below_computed == ()


class _SlowLogs(_Logs):
    """Worker logs whose every read costs ``seconds`` on the injected clock."""

    def __init__(self, logs: dict[str, str], seconds: float) -> None:
        super().__init__(logs)
        self.seconds = seconds
        self.elapsed = 0.0
        self.reads: list[str] = []

    def read(self, name: str, **_: float) -> str:
        self.elapsed += self.seconds
        self.reads.append(name)
        return self.logs[name]


def _backlog(count: int) -> dict[str, str]:
    """``count`` finished successful jobs over 16 runner containers, newest last."""
    return {
        f"r{i % 16}/Worker_{_START + timedelta(seconds=i):%Y%m%d-%H%M%S}-utc.log": _log(
            i, 10, "Succeeded"
        )
        for i in range(count)
    }


def _slow_handler(
    tmp_path: Path, logs: _SlowLogs, deliver: _Deliver
) -> HandlerCiJobRecordCollect:
    return HandlerCiJobRecordCollect(
        logs=logs,
        limits=_Limits(),
        state_dir=tmp_path,
        deliver=deliver,
        clock=lambda: logs.elapsed,
    )


def test_probe_reads_bounded_to_one_log_on_a_host_holding_over_1000(
    tmp_path: Path,
) -> None:
    logs = _SlowLogs(_backlog(1200), seconds=1.0)
    handler = _slow_handler(tmp_path, logs, _Deliver())

    result = handler.handle(
        ModelCiJobCollectRequest(now=_NOW, probe=True, runner_pools=(_ANY_POOL,))
    )

    assert len(logs.reads) == 1
    assert (result.read, result.stored) == (1, 0)
    assert list(tmp_path.iterdir()) == []


def test_probe_reads_bounded_even_when_that_log_is_already_seen(
    tmp_path: Path,
) -> None:
    logs = _SlowLogs(_backlog(1), seconds=1.0)
    handler = _slow_handler(tmp_path, logs, _Deliver())
    handler.handle(ModelCiJobCollectRequest(now=_NOW, runner_pools=(_ANY_POOL,)))

    handler.handle(
        ModelCiJobCollectRequest(now=_NOW, probe=True, runner_pools=(_ANY_POOL,))
    )

    assert len(logs.reads) == 2


def test_a_backlog_drains_over_ticks_that_stay_inside_the_unit_limit(
    tmp_path: Path,
) -> None:
    installer = yaml.safe_load(
        (
            _ROOT
            / "src/omnimarket/nodes/node_host_installer_registry_units/contract.yaml"
        ).read_text()
    )
    unit_limit = installer["units"]["ci-job-record-collect-systemd"]["schedule"][
        "run_timeout_s"
    ]
    logs = _SlowLogs(_backlog(1200), seconds=1.0)
    handler = _slow_handler(tmp_path, logs, _Deliver())

    stored = 0
    for tick in range(20):
        began = logs.elapsed
        result = handler.handle(
            ModelCiJobCollectRequest(
                now=_NOW + timedelta(minutes=10 * tick), runner_pools=(_ANY_POOL,)
            )
        )
        # The slowest read that may start at the budget's edge still ends inside the unit limit.
        assert (
            logs.elapsed
            - began
            + ModelCiJobCollectRequest(now=_NOW).read_timeout_seconds
            < unit_limit
        )
        if tick == 0:
            # Newest first: a fresh cut is read before old history.
            assert logs.reads[0] == max(logs.logs, key=lambda n: n.split("/")[1])
            assert result.deferred == 1200 - result.read > 0
        stored += result.stored
        if not result.deferred:
            break

    assert (stored, len(_records(tmp_path)), result.deferred) == (1200, 1200, 0)
    assert len(logs.reads) == 1200
    assert (tmp_path / "last-run.json").exists()


def test_alarms_past_the_tick_budget_wait_for_the_next_tick(tmp_path: Path) -> None:
    logs = _SlowLogs(
        {f"r1/Worker_{i:04d}.log": _log(i, 41) for i in range(3)}, seconds=1.0
    )
    deliver = _Deliver()

    def slow_deliver(
        request: ModelLabAlarmDeliveryRequest,
    ) -> ModelLabAlarmDeliveryResult:
        logs.elapsed += 1000
        return deliver(request)

    handler = HandlerCiJobRecordCollect(
        logs=logs,
        limits=_Limits(),
        state_dir=tmp_path,
        deliver=slow_deliver,
        clock=lambda: logs.elapsed,
    )

    first = handler.handle(
        ModelCiJobCollectRequest(now=_NOW, runner_pools=(_ANY_POOL,))
    )
    second = handler.handle(
        ModelCiJobCollectRequest(now=_NOW, runner_pools=(_ANY_POOL,))
    )

    assert (first.alarms_raised, first.alarms_deferred) == (1, 2)
    assert (second.alarms_raised, second.alarms_deferred) == (1, 1)
