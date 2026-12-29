# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The failed-jobs condition of node_lab_alarm and its seam to the alarm delivery (OMN-28033).

Golden: the Jobs of a namespace that all completed or are running read OK and raise nothing. Error: a Job that ended
Failed inside the window reads ALARM with one typed alarm per CronJob, delivered once through the alarm delivery node and
ended by the next OK. The Job list in the fixture is a recorded ``kubectl get jobs -o json`` of the lab integration
namespace taken 2026-12-21: one Failed Job of the writer restart alarm CronJob (BackoffLimitExceeded) and one Complete
Job of another CronJob. INDETERMINATE: a namespace the cluster cannot answer for, or an answer that is not a Job list,
never read as healthy, and dominating an alarm found in another namespace. Seam: the alarm line splits into the subject
the delivery keys on, the overlay refuses the verb without its block, and the real adapter runs a stand-in kubectl.
"""

from __future__ import annotations

import json
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_lab_alarm.adapters.job_adapters import (
    InMemoryJobReader,
    SshKubectlJobReader,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_failed_jobs import (
    CONDITION,
    HandlerFailedJobs,
    events_for,
    load_topics,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_failed_jobs import (
    EnumFailedJobsOutcome,
    ModelFailedJobsCommand,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    ModelFailedJobsSettings,
    ModelLabAlarmOverlay,
)
from omnimarket.nodes.node_lab_alarm.protocols import JobsUnreadableError
from omnimarket.nodes.node_lab_alarm.runtime_lab_alarm_conditions import (
    build_failed_jobs_reader,
    run_failed_jobs,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.inmemory_adapters import (
    InMemoryAlarmChannel,
    InMemoryAlarmLedger,
    InMemoryDeliveryState,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver import (
    HandlerLabAlarmDeliver,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import ModelDeliveryOverlay

pytestmark = pytest.mark.unit

_NODE = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes/node_lab_alarm"
_DELIVER = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_lab_alarm_deliver_effect"
)
_RECORDED = Path(__file__).parent / "fixtures" / "lab_jobs_recorded.json"
_NAMESPACE = "example-lab"
#: Twenty minutes after the recorded Job failed (2026-12-21T11:10:06Z).
_CLOCK = datetime(2026, 12, 21, 11, 30, tzinfo=UTC)
_CRONJOB = "example-writer-restart-alarm"


def _settings(window_seconds: float = 3600) -> ModelFailedJobsSettings:
    return ModelFailedJobsSettings(
        namespaces=(_NAMESPACE,),
        kubectl_command=("kubectl",),
        window_seconds=window_seconds,
        timeout_seconds=30,
    )


def _command(*, write: bool = True) -> ModelFailedJobsCommand:
    return ModelFailedJobsCommand(correlation_id="failed-jobs-1", write=write)


def _recorded() -> str:
    return _RECORDED.read_text(encoding="utf-8")


def _job_list(*jobs: dict[str, object]) -> str:
    return json.dumps({"apiVersion": "v1", "kind": "List", "items": list(jobs)})


def _running_job(name: str = "example-db-reconcile-1") -> dict[str, object]:
    return {
        "metadata": {
            "name": name,
            "namespace": _NAMESPACE,
            "ownerReferences": [{"kind": "CronJob", "name": "example-db-reconcile"}],
        },
        "status": {"active": 1, "startTime": "2026-12-21T11:29:00Z"},
    }


def _failed_job(
    name: str, failed_at: str, owner: str | None = "example-db-reconcile"
) -> dict[str, object]:
    refs = [{"kind": "CronJob", "name": owner}] if owner else []
    return {
        "metadata": {
            "name": name,
            "namespace": _NAMESPACE,
            "ownerReferences": refs,
        },
        "status": {
            "conditions": [
                {
                    "type": "Failed",
                    "status": "True",
                    "reason": "DeadlineExceeded",
                    "message": "Job was active longer than specified deadline",
                    "lastTransitionTime": failed_at,
                }
            ]
        },
    }


class _Rig:
    def __init__(
        self,
        document: str | None = None,
        *,
        window_seconds: float = 3600,
        deliver: bool = True,
    ) -> None:
        self.reader = InMemoryJobReader(
            {_NAMESPACE: _recorded() if document is None else document}
        )
        self.channel = InMemoryAlarmChannel()
        self.ledger = InMemoryAlarmLedger()
        delivery = HandlerLabAlarmDeliver(
            overlay=ModelDeliveryOverlay.model_validate(
                yaml.safe_load(
                    (_DELIVER / "overlay.example.yaml").read_text(encoding="utf-8")
                )
            ),
            channel=self.channel,
            ledger=self.ledger,
            state=InMemoryDeliveryState(),
            clock=lambda: _CLOCK,
        )
        self.handler = HandlerFailedJobs(
            settings=_settings(window_seconds),
            reader=self.reader,
            clock=lambda: _CLOCK,
            delivery=delivery if deliver else None,
        )


def test_failed_jobs_the_recorded_failed_job_is_one_alarm_naming_its_cronjob() -> None:
    rig = _Rig()
    result = rig.handler.handle(_command(write=False))
    assert result.outcome is EnumFailedJobsOutcome.ALARM
    [alarm] = result.alarms
    subject, _, detail = alarm.partition(": ")
    assert subject == f"{_NAMESPACE}/{_CRONJOB}"
    assert "example-writer-restart-alarm-29964190" in detail
    assert "BackoffLimitExceeded" in detail
    assert "Job has reached the specified backoff limit" in detail
    assert result.failure == f"alarm:{CONDITION};{_NAMESPACE}/{_CRONJOB}"
    assert result.readings == (f"{_NAMESPACE}: 2 jobs, 1 failed in window",)
    assert rig.ledger.rows == [], "a probe delivers nothing"


def test_failed_jobs_a_complete_job_and_a_running_job_are_ok() -> None:
    complete = next(
        job
        for job in json.loads(_recorded())["items"]
        if job["metadata"]["name"].startswith("baselines-batch-compute")
    )
    rig = _Rig(_job_list(complete, _running_job()))
    result = rig.handler.handle(_command())
    assert result.outcome is EnumFailedJobsOutcome.OK
    assert result.alarms == ()
    assert result.failure == ""
    assert rig.channel.posts == []
    assert rig.ledger.rows == []


def test_failed_jobs_a_failure_older_than_the_window_is_history_not_an_alarm() -> None:
    rig = _Rig(window_seconds=600)
    assert rig.handler.handle(_command()).outcome is EnumFailedJobsOutcome.OK


def test_failed_jobs_a_cronjob_failing_every_tick_is_one_alarm_for_the_newest_job() -> (
    None
):
    document = _job_list(
        _failed_job("example-db-reconcile-1", "2026-12-21T11:05:00Z"),
        _failed_job("example-db-reconcile-2", "2026-12-21T11:25:00Z"),
        _failed_job("example-db-reconcile-3", "2026-12-21T11:15:00Z"),
        _failed_job("stray-job", "2026-12-21T11:20:00Z", owner=None),
    )
    result = _Rig(document).handler.handle(_command(write=False))
    assert [line.partition(": ")[0] for line in result.alarms] == [
        f"{_NAMESPACE}/example-db-reconcile",
        f"{_NAMESPACE}/stray-job",
    ]
    assert "example-db-reconcile-2" in result.alarms[0]
    assert "3 failed Job(s) of example-db-reconcile" in result.alarms[0]


def test_failed_jobs_alarm_is_delivered_once_and_ok_ends_the_episode() -> None:
    rig = _Rig()
    first = rig.handler.handle(_command())
    subject = f"{_NAMESPACE}/{_CRONJOB}"
    assert first.delivery == (
        f"{CONDITION}:{subject} channel=delivered ledger=delivered",
    )
    [(_, text)] = rig.channel.posts
    assert _CRONJOB in text
    [(_, row)] = rig.ledger.rows
    assert f"subject={subject}" in row.split(" | ")
    again = rig.handler.handle(_command())
    assert again.delivery == (
        f"{CONDITION}:{subject} channel=suppressed ledger=not-due",
    )
    assert len(rig.channel.posts) == 1
    rig.reader.documents[_NAMESPACE] = _job_list(_running_job())
    assert rig.handler.handle(_command()).outcome is EnumFailedJobsOutcome.OK
    rig.reader.documents[_NAMESPACE] = _recorded()
    rig.handler.handle(_command())
    assert len(rig.channel.posts) == 2


def test_failed_jobs_a_recovered_job_is_cleared_while_another_still_alarms() -> None:
    lasting = _failed_job("stray-job", "2026-12-21T11:20:00Z", owner=None)
    broken = _failed_job("example-db-reconcile-1", "2026-12-21T11:10:00Z")
    rig = _Rig(_job_list(lasting, broken))
    subject = f"{_NAMESPACE}/example-db-reconcile"
    rig.handler.handle(_command())
    assert len(rig.channel.posts) == 2
    rig.reader.documents[_NAMESPACE] = _job_list(lasting, _running_job())
    second = rig.handler.handle(_command())
    assert second.outcome is EnumFailedJobsOutcome.ALARM
    assert second.cleared_subjects == (subject,)
    assert f"cleared {CONDITION}:{subject}" in second.delivery
    assert len(rig.channel.posts) == 2
    rig.reader.documents[_NAMESPACE] = _job_list(lasting, broken)
    third = rig.handler.handle(_command())
    assert any(
        line.startswith(f"{CONDITION}:{subject} channel=delivered")
        for line in third.delivery
    )
    assert len(rig.channel.posts) == 3
    assert subject in rig.channel.posts[-1][1]


def test_failed_jobs_an_unread_namespace_clears_nothing() -> None:
    other = "example-lab-other"
    rig = _Rig(_job_list(_running_job()))
    rig.handler._settings = ModelFailedJobsSettings.model_validate(
        {**_settings().model_dump(), "namespaces": [_NAMESPACE, other]}
    )
    rig.reader.documents[other] = _job_list(
        _failed_job("example-db-reconcile-9", "2026-12-21T11:10:00Z")
    )
    rig.handler.handle(_command())
    assert len(rig.channel.posts) == 1
    rig.reader.unreadable[other] = "cluster unreachable"
    unread = rig.handler.handle(_command())
    assert unread.outcome is EnumFailedJobsOutcome.INDETERMINATE
    assert unread.cleared_subjects == (f"{_NAMESPACE}/example-db-reconcile",)
    assert not any(line.startswith("cleared ") for line in unread.delivery)
    del rig.reader.unreadable[other]
    rig.handler.handle(_command())
    assert len(rig.channel.posts) == 1, "the episode stayed open"


def test_failed_jobs_a_job_that_is_gone_is_cleared_while_another_still_alarms() -> None:
    lasting = _failed_job("stray-job", "2026-12-21T11:20:00Z", owner=None)
    one_off = _failed_job("one-off-job", "2026-12-21T11:10:00Z", owner=None)
    rig = _Rig(_job_list(lasting, one_off))
    subject = f"{_NAMESPACE}/one-off-job"
    rig.handler.handle(_command())
    assert len(rig.channel.posts) == 2
    rig.reader.documents[_NAMESPACE] = _job_list(lasting)
    second = rig.handler.handle(_command())
    assert second.outcome is EnumFailedJobsOutcome.ALARM
    assert second.cleared_subjects == (subject,)
    assert second.delivery == (
        f"{CONDITION}:{_NAMESPACE}/stray-job channel=suppressed ledger=not-due",
        f"cleared {CONDITION}:{subject}",
    )
    rig.reader.documents[_NAMESPACE] = _job_list(lasting, one_off)
    rig.handler.handle(_command())
    assert len(rig.channel.posts) == 3
    assert subject in rig.channel.posts[-1][1]


@pytest.mark.parametrize("unread", ["jobs", "cronjob"])
def test_failed_jobs_required_success_episode_stays_open_while_a_read_fails(
    unread: str,
) -> None:
    rig = _required(_cronjob_document(last_success=None))
    subject = f"{_NAMESPACE}/{_BACKUP}"
    rig.handler.handle(_command())
    assert len(rig.channel.posts) == 1
    if unread == "jobs":
        rig.reader.documents[_NAMESPACE] = "not json"
        rig.reader.cronjobs[subject] = _cronjob_document(
            last_success="2026-12-21T11:00:00Z"
        )
    else:
        rig.reader.cronjobs[subject] = "not json"
    result = rig.handler.handle(_command())
    assert result.outcome is EnumFailedJobsOutcome.INDETERMINATE
    assert result.cleared_subjects == ()
    assert result.delivery == ()


def test_failed_jobs_a_failed_delivery_is_named_and_ends_as_a_failed_run() -> None:
    rig = _Rig()
    rig.ledger.refuse = "ledger host unreachable"
    failed = rig.handler.handle(_command())
    assert "delivery-failed" in failed.failure
    assert "ledger host unreachable" in failed.failure
    topics = load_topics()
    assert events_for(failed, topics)[-1][0] == topics["failed_jobs_run_failed"]


def test_failed_jobs_without_a_delivery_still_reads() -> None:
    result = _Rig(deliver=False).handler.handle(_command())
    assert result.outcome is EnumFailedJobsOutcome.ALARM
    assert result.delivery == ()


def test_failed_jobs_golden_and_error_chain_events() -> None:
    topics = load_topics()
    ok = _Rig(_job_list(_running_job())).handler.handle(_command())
    assert [t for t, _ in events_for(ok, topics)] == [
        topics["failed_jobs_run_started"],
        topics["failed_jobs_run_completed"],
    ]
    alarm = _Rig().handler.handle(_command())
    error = events_for(alarm, topics)
    assert [t for t, _ in error] == [
        topics["failed_jobs_run_started"],
        topics["failed_jobs_run_failed"],
    ]
    assert error[-1][1]["outcome"] == "ALARM"
    contract = yaml.safe_load((_NODE / "contract.yaml").read_text(encoding="utf-8"))
    for role in (
        "failed_jobs_run_started",
        "failed_jobs_run_completed",
        "failed_jobs_run_failed",
    ):
        assert topics[role] in contract["externally_consumed_topics"]
    assert "failed_jobs_requested" in contract["topics"]
    assert any(
        row["condition"] == CONDITION and row["operation"] == "failed_jobs"
        for row in contract["alarm_sources"]
    )
    assert "operation: failed_jobs" in (_NODE / "contract.yaml").read_text(
        encoding="utf-8"
    )


@pytest.mark.parametrize(
    "document",
    ["not json", "[]", json.dumps({"items": "x"}), _job_list({"metadata": {}})],
)
def test_failed_jobs_an_answer_that_is_not_a_job_list_is_indeterminate(
    document: str,
) -> None:
    result = _Rig(document).handler.handle(_command())
    assert result.outcome is EnumFailedJobsOutcome.INDETERMINATE
    assert result.alarms == ()
    assert result.failure.startswith("indeterminate:unreadable:")


def test_failed_jobs_an_unreadable_namespace_dominates_an_alarm_in_another() -> None:
    settings = ModelFailedJobsSettings(
        namespaces=(_NAMESPACE, "example-lab-other"),
        kubectl_command=("kubectl",),
        window_seconds=3600,
        timeout_seconds=30,
    )
    reader = InMemoryJobReader(
        {_NAMESPACE: _recorded()},
        unreadable={"example-lab-other": "cluster unreachable"},
    )
    handler = HandlerFailedJobs(
        settings=settings, reader=reader, clock=lambda: _CLOCK, delivery=None
    )
    result = handler.handle(_command())
    assert result.outcome is EnumFailedJobsOutcome.INDETERMINATE
    assert result.alarms == ()
    assert "cluster unreachable" in result.evidence
    assert result.reasons == ("unreadable:example-lab-other",)


def test_failed_jobs_settings_refuse_no_namespace_and_name_no_default() -> None:
    with pytest.raises(ValueError, match=r"at least 1|Field required"):
        ModelFailedJobsSettings(
            namespaces=(),
            kubectl_command=("kubectl",),
            window_seconds=60,
            timeout_seconds=30,
        )
    with pytest.raises(ValueError, match=r"at least 1|Field required"):
        ModelFailedJobsSettings.model_validate(
            {
                "kubectl_command": ["kubectl"],
                "window_seconds": 60,
                "timeout_seconds": 30,
            }
        )


def test_failed_jobs_verb_refuses_an_overlay_without_the_block(
    capsys: pytest.CaptureFixture[str],
) -> None:
    overlay = ModelLabAlarmOverlay.model_validate(
        yaml.safe_load((_NODE / "overlay.example.yaml").read_text(encoding="utf-8"))
        | {"failed_jobs": None}
    )
    assert run_failed_jobs("failed-jobs", overlay=overlay) == 1
    assert "LAB-ALARM-REFUSED failed_jobs" in capsys.readouterr().err


def test_failed_jobs_verb_prints_the_reading_and_exits_by_outcome() -> None:
    overlay = ModelLabAlarmOverlay.model_validate(
        yaml.safe_load((_NODE / "overlay.example.yaml").read_text(encoding="utf-8"))
    )
    settings = overlay.failed_jobs
    assert settings is not None
    assert isinstance(build_failed_jobs_reader(overlay, settings), InMemoryJobReader)
    lines: list[str] = []
    rig = _Rig()
    code = run_failed_jobs(
        "failed-jobs-probe", overlay=overlay, handler=rig.handler, out=lines.append
    )
    text = "".join(lines)
    assert code == 2
    assert "FAILED-JOBS outcome=ALARM alarms=1" in text
    assert f"ALARM {_NAMESPACE}/{_CRONJOB}: " in text


def test_failed_jobs_ssh_kubectl_reader_runs_a_standin_kubectl(tmp_path: Path) -> None:
    standin = tmp_path / "kubectl"
    standin.write_text(
        "#!/bin/sh\n"
        '[ "$1 $2 $3 $4 $5 $6" = "get jobs -n example-lab -o json" ] || exit 9\n'
        f"cat {_RECORDED}\n",
        encoding="utf-8",
    )
    standin.chmod(standin.stat().st_mode | stat.S_IEXEC)
    reader = SshKubectlJobReader((str(standin),))
    document = reader.read(_NAMESPACE, 10)
    handler = HandlerFailedJobs(
        settings=_settings(),
        reader=reader,
        clock=lambda: _CLOCK,
        delivery=None,
    )
    assert json.loads(document)["items"], "the stand-in printed the recorded list"
    assert handler.handle(_command()).outcome is EnumFailedJobsOutcome.ALARM


def test_failed_jobs_ssh_kubectl_reader_names_what_it_could_not_read(
    tmp_path: Path,
) -> None:
    refusing = tmp_path / "kubectl"
    refusing.write_text('#!/bin/sh\necho "forbidden" >&2\nexit 1\n', encoding="utf-8")
    refusing.chmod(refusing.stat().st_mode | stat.S_IEXEC)
    with pytest.raises(JobsUnreadableError, match="exited 1: forbidden"):
        SshKubectlJobReader((str(refusing),)).read(_NAMESPACE, 10)
    silent = tmp_path / "silent"
    silent.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    silent.chmod(silent.stat().st_mode | stat.S_IEXEC)
    with pytest.raises(JobsUnreadableError, match="printed nothing"):
        SshKubectlJobReader((str(silent),)).read(_NAMESPACE, 10)
    with pytest.raises(JobsUnreadableError, match="FileNotFoundError"):
        SshKubectlJobReader((str(tmp_path / "absent"),)).read(_NAMESPACE, 10)


def test_failed_jobs_a_prefix_behind_ssh_gets_shell_quoted_arguments() -> None:
    reader = SshKubectlJobReader(("ssh", "host", "sudo", "-n", "example-kubectl"))
    argv = reader._argv(["get", "jobs", "-n", "a b", "-o", "json"])
    assert argv[:5] == ["ssh", "host", "sudo", "-n", "example-kubectl"]
    assert argv[-1] == "json"
    assert "'a b'" in argv


def test_failed_jobs_window_is_measured_from_the_failure_not_the_job_creation() -> None:
    old = _failed_job(
        "old-1", (_CLOCK - timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    result = _Rig(_job_list(old)).handler.handle(_command())
    assert result.outcome is EnumFailedJobsOutcome.OK


# OMN-28167: a CronJob that must succeed (a backup) alarms when it stops succeeding, not only when a Job fails.

_BACKUP = "example-datastore-backup"
_DAY = 86400.0


def _cronjob_document(
    *, last_success: str | None, created: str = "2026-12-01T00:00:00Z"
) -> str:
    status = {} if last_success is None else {"lastSuccessfulTime": last_success}
    return json.dumps(
        {
            "kind": "CronJob",
            "metadata": {"name": _BACKUP, "creationTimestamp": created},
            "status": status,
        }
    )


def _required(document: str | None, *, max_age_seconds: float = _DAY) -> _Rig:
    rig = _Rig(_job_list())
    rig.reader.cronjobs = (
        {} if document is None else {f"{_NAMESPACE}/{_BACKUP}": document}
    )
    settings = ModelFailedJobsSettings.model_validate(
        {
            **_settings().model_dump(),
            "required_successes": [
                {
                    "namespace": _NAMESPACE,
                    "cronjob": _BACKUP,
                    "max_age_seconds": max_age_seconds,
                }
            ],
        }
    )
    rig.handler._settings = settings
    return rig


@pytest.mark.parametrize(
    ("document", "expected"),
    [
        pytest.param(
            _cronjob_document(last_success="2026-12-19T04:17:00Z"),
            "last succeeded at 2026-12-19T04:17:00Z",
            id="stale",
        ),
        pytest.param(
            _cronjob_document(last_success=None), "has never succeeded", id="never"
        ),
        pytest.param(None, "does not exist", id="absent"),
    ],
)
def test_failed_jobs_required_success_that_is_missing_alarms(
    document: str | None, expected: str
) -> None:
    rig = _required(document)
    result = rig.handler.handle(_command())
    assert result.outcome is EnumFailedJobsOutcome.ALARM
    [alarm] = result.alarms
    subject, _, detail = alarm.partition(": ")
    assert subject == f"{_NAMESPACE}/{_BACKUP}"
    assert expected in detail
    assert len(rig.ledger.rows) == 1


@pytest.mark.parametrize(
    "document",
    [
        pytest.param(
            _cronjob_document(last_success="2026-12-21T04:17:00Z"), id="fresh"
        ),
        pytest.param(
            _cronjob_document(last_success=None, created="2026-12-21T01:00:00Z"),
            id="new-cronjob-not-yet-due",
        ),
    ],
)
def test_failed_jobs_required_success_within_its_bound_is_ok(document: str) -> None:
    rig = _required(document)
    result = rig.handler.handle(_command())
    assert result.outcome is EnumFailedJobsOutcome.OK
    assert rig.ledger.rows == []


def test_failed_jobs_required_success_that_cannot_be_read_is_indeterminate() -> None:
    rig = _required(_cronjob_document(last_success="2026-12-21T04:17:00Z"))
    rig.reader.cronjobs = {f"{_NAMESPACE}/{_BACKUP}": "not json"}
    result = rig.handler.handle(_command())
    assert result.outcome is EnumFailedJobsOutcome.INDETERMINATE


def test_failed_jobs_required_success_is_cleared_only_when_it_was_read() -> None:
    rig = _required(_cronjob_document(last_success="2026-12-21T11:00:00Z"))
    subject = f"{_NAMESPACE}/{_BACKUP}"
    assert rig.handler.handle(_command(write=False)).cleared_subjects == (subject,)
    rig.reader.documents[_NAMESPACE] = _job_list(
        _failed_job(f"{_BACKUP}-1", "2026-12-01T00:00:00Z", owner=_BACKUP)
    )
    rig.reader.cronjobs[subject] = "not json"
    assert rig.handler.handle(_command(write=False)).cleared_subjects == ()


def test_failed_jobs_required_success_of_an_unread_namespace_is_not_cleared() -> None:
    rig = _required(_cronjob_document(last_success="2026-12-21T11:00:00Z"))
    rig.reader.documents[_NAMESPACE] = "not json"
    result = rig.handler.handle(_command(write=False))
    assert result.outcome is EnumFailedJobsOutcome.INDETERMINATE
    assert any(_BACKUP in line for line in result.readings), "the CronJob was read"
    assert f"{_NAMESPACE}/{_BACKUP}" not in result.cleared_subjects


def test_failed_jobs_real_adapter_reads_one_cronjob(tmp_path: Path) -> None:
    stub = tmp_path / "kubectl"
    stub.write_text(f"#!/bin/sh\necho \"$@\" >> {tmp_path}/argv\necho '{{}}'\n")
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    SshKubectlJobReader((str(stub),)).read_cronjob(_NAMESPACE, _BACKUP, 30)
    assert (tmp_path / "argv").read_text().split() == [
        "get",
        "cronjob",
        _BACKUP,
        "-n",
        _NAMESPACE,
        "-o",
        "json",
        "--ignore-not-found",
    ]


# OMN-28167: backup coverage is judged from the databases that run, not only from the job names somebody listed.


def _workload(
    name: str, *images: str, kind: str = "StatefulSet", replicas: int = 1
) -> dict[str, object]:
    containers = [{"name": f"c{i}", "image": image} for i, image in enumerate(images)]
    return {
        "kind": kind,
        "metadata": {"name": name, "namespace": _NAMESPACE},
        "spec": {
            "replicas": replicas,
            "template": {"spec": {"containers": containers}},
        },
    }


def _covering(
    *workloads: dict[str, object],
    coverage: tuple[dict[str, str], ...] = (),
    outside: tuple[str, ...] = (),
    namespaces: tuple[str, ...] | None = (_NAMESPACE,),
) -> _Rig:
    """A rig whose one required backup job is fresh; ``namespaces`` is what the cluster lists (None: it cannot)."""
    rig = _required(_cronjob_document(last_success="2026-12-21T04:17:00Z"))
    rig.reader.namespaces = namespaces
    rig.reader.workloads = {_NAMESPACE: _job_list(*workloads)}
    rig.handler._settings = ModelFailedJobsSettings.model_validate(
        {
            **rig.handler._settings.model_dump(),
            "backup_coverage": {
                "namespaces": [_NAMESPACE],
                "outside_databases": list(outside),
                "coverage": list(coverage),
            },
        }
    )
    return rig


_JOB = f"{_NAMESPACE}/{_BACKUP}"


@pytest.mark.parametrize(
    "image",
    [
        "postgres:16.4-alpine",
        "registry.example:5000/mirror/postgres:16@sha256:" + "a" * 64,
        "valkey/valkey:8.0-alpine",
        "memgraph/memgraph:2.18.1",
    ],
)
def test_failed_jobs_required_success_coverage_unmapped_database_alarms(
    image: str,
) -> None:
    rig = _covering(_workload("example-db", image))
    result = rig.handler.handle(_command())
    assert result.outcome is EnumFailedJobsOutcome.ALARM
    [alarm] = result.alarms
    subject, _, detail = alarm.partition(": ")
    assert subject == f"backup-coverage/{_NAMESPACE}/example-db"
    assert "no required backup job and no exemption" in detail
    assert len(rig.ledger.rows) == 1


def test_failed_jobs_required_success_coverage_mapped_and_exempt_are_ok() -> None:
    rig = _covering(
        _workload("example-db", "postgres:16"),
        _workload("example-cache", "example-app:1", "valkey/valkey:8.0"),
        coverage=(
            {"database": f"{_NAMESPACE}/example-db", "job": _JOB},
            {
                "database": f"{_NAMESPACE}/example-cache",
                "exempt_reason": "a cache rebuilt from the database",
            },
            {"database": "example-outside-db", "job": _JOB},
        ),
        outside=("example-outside-db",),
    )
    result = rig.handler.handle(_command())
    assert result.outcome is EnumFailedJobsOutcome.OK, result.alarms
    assert any("3 databases" in line for line in result.readings)


def test_failed_jobs_required_success_coverage_ignores_what_is_no_running_database() -> (
    None
):
    rig = _covering(
        _workload("example-app", "example/infisical:v1-postgres", kind="Deployment"),
        _workload("example-off", "postgres:16", replicas=0),
    )
    assert rig.handler.handle(_command()).outcome is EnumFailedJobsOutcome.OK


def test_failed_jobs_required_success_coverage_job_not_required_alarms() -> None:
    rig = _covering(
        _workload("example-db", "postgres:16"),
        coverage=(
            {"database": f"{_NAMESPACE}/example-db", "job": f"{_NAMESPACE}/unwatched"},
        ),
    )
    result = rig.handler.handle(_command())
    assert result.outcome is EnumFailedJobsOutcome.ALARM
    assert "not one of required_successes" in result.alarms[0]


def test_failed_jobs_required_success_coverage_unmapped_outside_database_alarms() -> (
    None
):
    result = _covering(outside=("example-outside-db",)).handler.handle(_command())
    assert result.outcome is EnumFailedJobsOutcome.ALARM
    assert result.alarms[0].startswith("backup-coverage/example-outside-db: ")


@pytest.mark.parametrize(
    ("namespaces", "subject", "expected"),
    [
        pytest.param(
            None,
            "backup-coverage/namespaces",
            "namespace list cannot be read",
            id="list-unreadable",
        ),
        pytest.param(
            ("example-other",),
            f"backup-coverage/{_NAMESPACE}",
            "does not exist",
            id="declared-namespace-absent",
        ),
    ],
)
def test_failed_jobs_required_success_coverage_namespaces_not_read_alarm(
    namespaces: tuple[str, ...] | None, subject: str, expected: str
) -> None:
    result = _covering(namespaces=namespaces).handler.handle(_command())
    assert result.outcome is EnumFailedJobsOutcome.ALARM
    [alarm] = result.alarms
    assert alarm.startswith(f"{subject}: ")
    assert expected in alarm


def test_failed_jobs_required_success_coverage_alarms_while_jobs_are_unreadable() -> (
    None
):
    rig = _covering()
    rig.reader.unreadable = {_NAMESPACE: "cluster unreachable"}
    rig.reader.namespaces = None
    result = rig.handler.handle(_command())
    assert result.outcome is EnumFailedJobsOutcome.ALARM
    assert f"unreadable:{_NAMESPACE}" in result.reasons
    subjects = [line.partition(": ")[0] for line in result.alarms]
    assert subjects == [
        f"backup-coverage/{_NAMESPACE}",
        "backup-coverage/namespaces",
    ]


@pytest.mark.parametrize(
    "entry",
    [
        pytest.param({"database": "a/b"}, id="neither"),
        pytest.param({"database": "a/b", "exempt_reason": "  "}, id="blank-reason"),
        pytest.param(
            {"database": "a/b", "job": "a/c", "exempt_reason": "why"}, id="both"
        ),
    ],
)
def test_failed_jobs_required_success_coverage_entry_names_a_job_or_a_reason(
    entry: dict[str, str],
) -> None:
    with pytest.raises(ValueError, match="exactly one of job or exempt_reason"):
        _covering(coverage=(entry,))


def test_failed_jobs_required_success_coverage_reads_through_kubectl(
    tmp_path: Path,
) -> None:
    stub = tmp_path / "kubectl"
    stub.write_text(f"#!/bin/sh\necho \"$@\" >> {tmp_path}/argv\necho '{{}}'\n")
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    reader = SshKubectlJobReader((str(stub),))
    reader.read_namespaces(30)
    reader.read_workloads(_NAMESPACE, 30)
    assert (tmp_path / "argv").read_text().splitlines() == [
        "get namespaces -o json",
        f"get deployments,statefulsets,daemonsets -n {_NAMESPACE} -o json",
    ]
