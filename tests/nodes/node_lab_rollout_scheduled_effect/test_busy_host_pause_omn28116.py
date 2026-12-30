# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A busy host pauses a scheduled lab roll; only a failed runtime starts the way back (OMN-28116).

The declared apply waits on each rollout with a time limit. On a busy host that limit runs out although no runtime has
failed, and the run used to roll the whole namespace back. It now records a pause, and the next run applies the same
roll again for the runtimes that are left. A wait that runs out with a failed runtime, a failed migrate Job and every
other refusal keep the way back. A pause is bounded, by the settings row max_paused_minutes or else by its UTC day: a
runtime that never becomes ready without failing, or runtimes that cannot be read, end in the way back. A newer build
replaces a paused roll. The handler here is the one the node's factory builds for the host tick, over the
fixture cluster of the once-a-day test.

The apply stderr in ``fixtures/apply_stderr_*`` is what the declared apply script writes. ``qdrant_deadline`` is the
recorded output of one failed lab update; the ``beta`` and ``member`` files are the output of the script's two
Deployment wait loops, run unchanged over a stand-in kubectl that answers with kubectl's two run-out messages; the
``migrate_job_timeout`` lines are those a failed lab update recorded for a migrate Job.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    FileBranchPin,
    FileRollHold,
    FileRollWait,
    ModelCommandResult,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.container.container_lab_rollout_scheduled import (
    create_handler,
    load_lab_rollout_keys,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_lab_roll_gate import (
    PAUSE_FILE,
    ROLL_DAY_FILE,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    ModelLabBranchPin,
    ModelLabRollPause,
    ModelLabRollWait,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.runtime_lab_rollout_tick import (
    BRANCH_PIN_FILE,
    ROLL_WAIT_FILE,
)

from .test_golden_chain_lab_rollout_scheduled import tick
from .test_roll_holds_members_drains_and_runs_once_a_day import (
    DELEGATION,
    HELD,
    MAIN,
    NEW,
    NEWER,
    NOW,
    OLD,
    OPEN_RUN,
    Cluster,
    hold,
    run_tick,
)

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parent / "fixtures"


def _recorded(name: str) -> str:
    return (FIXTURES / f"apply_stderr_{name}.txt").read_text()


WAIT = _recorded("qdrant_deadline")
#: Every way a Deployment wait of the apply script runs out: both wait loops, both wordings.
RUN_OUT_WAITS = (
    "qdrant_deadline",
    "beta_deadline",
    "beta_timeout",
    "member_deadline",
    "member_timeout",
)
FAILED_POD = {
    "metadata": {"name": "runtime-x"},
    "status": {
        "containerStatuses": [{"state": {"waiting": {"reason": "CrashLoopBackOff"}}}]
    },
}


class BusyCluster(Cluster):
    """A cluster whose apply or check can stop, and whose pods can be read."""

    def __init__(self) -> None:
        super().__init__()
        self.apply_errors: list[str] = []
        self.check_detail = ""
        self.pods: list[dict[str, object]] = []
        self.pods_unreadable = False
        self.check_fails_silently = False

    def run(
        self,
        argv: tuple[str, ...],
        *,
        env: Mapping[str, str],
        stdin: str | None = None,
    ) -> ModelCommandResult:
        if "pods" in argv:
            out = json.dumps({"items": self.pods})
            code = 1 if self.pods_unreadable else 0
            return ModelCommandResult(returncode=code, stdout=out, stderr="")
        if argv[0] == "apply-lab" and self.apply_errors:
            self.changes.append(argv)
            return ModelCommandResult(
                returncode=1, stdout="", stderr=self.apply_errors.pop(0)
            )
        if argv[0] == "check-lab" and (self.check_detail or self.check_fails_silently):
            answer = {
                "signin_ok": False,
                "answer_ok": False,
                "detail": self.check_detail,
            }
            return ModelCommandResult(
                returncode=0, stdout=json.dumps(answer), stderr=""
            )
        return super().run(argv, env=env, stdin=stdin)

    def applied_tags(self) -> list[str]:
        return [
            argv[argv.index("--runtime-image") + 1].rpartition(":")[2]
            for argv in self.changes
            if argv[0] == "apply-lab"
        ]

    def verdicts(self) -> list[str]:
        return [row["verdict"] for row in self.rows]


def _host_tick(cluster: BusyCluster, state: Path, at: datetime) -> tuple[str, str]:
    """One run as ``run_tick``, with the held roll and the roll hold kept in files as the host unit keeps them."""
    handler = create_handler(
        reader=cluster,
        runner=cluster,
        clock=lambda: at,
        records=state,
        hold=FileRollHold(state / "held-roll.json"),
        wait=FileRollWait(state / ROLL_WAIT_FILE),
    )
    event = handler.handle(
        ModelRuntimeTick(
            now=at,
            tick_id=uuid4(),
            sequence_number=1,
            scheduled_at=at,
            correlation_id=uuid4(),
            scheduler_id="fixture",
            tick_interval_ms=1000,
        )
    )
    assert event is not None
    return event.outcome, event.detail


def _paused(state: Path) -> ModelLabRollPause:
    return ModelLabRollPause.model_validate_json((state / PAUSE_FILE).read_text())


def _pause_one(state: Path) -> BusyCluster:
    """A cluster whose first tick paused the roll to NEW."""
    cluster = BusyCluster()
    cluster.apply_errors = [WAIT]
    run_tick(cluster, state)
    assert (state / PAUSE_FILE).exists()
    return cluster


def test_a_wait_that_runs_out_with_no_failed_runtime_pauses(tmp_path: Path) -> None:
    cluster = BusyCluster()
    cluster.apply_errors = [WAIT]

    outcome, detail = run_tick(cluster, tmp_path)

    assert outcome == "completed", detail
    assert cluster.applied_tags() == [NEW]
    assert _paused(tmp_path).roll.to_tag == NEW
    assert _paused(tmp_path).paused_at == NOW
    assert cluster.verdicts() == ["paused"]
    assert not (tmp_path / ROLL_DAY_FILE).exists()


def test_the_next_run_goes_on_with_the_runtimes_that_are_left(tmp_path: Path) -> None:
    cluster = _pause_one(tmp_path)
    cluster.images[MAIN] = (cluster.images[MAIN][0], NEW)

    outcome, detail = run_tick(cluster, tmp_path, NOW + timedelta(minutes=30))

    assert outcome == "completed", detail
    assert cluster.applied_tags() == [NEW, NEW]
    assert cluster.tag_of(HELD) == NEW
    assert not (tmp_path / PAUSE_FILE).exists()
    assert cluster.verdicts()[-1] == "rolled"


def test_a_paused_roll_is_applied_again_when_every_workload_has_moved(
    tmp_path: Path,
) -> None:
    cluster = _pause_one(tmp_path)
    for name in (MAIN, HELD, DELEGATION):
        cluster.images[name] = (cluster.images[name][0], NEW)

    run_tick(cluster, tmp_path, NOW + timedelta(minutes=30))

    assert cluster.applied_tags() == [NEW, NEW]
    assert not (tmp_path / PAUSE_FILE).exists()


def test_a_host_still_busy_stays_paused_and_keeps_the_first_time(
    tmp_path: Path,
) -> None:
    cluster = _pause_one(tmp_path)
    cluster.apply_errors = [WAIT]

    outcome, detail = run_tick(cluster, tmp_path, NOW + timedelta(minutes=30))

    assert outcome == "completed", detail
    assert _paused(tmp_path).paused_at == NOW
    assert cluster.applied_tags() == [NEW, NEW]


def test_a_wait_with_a_failed_runtime_takes_the_way_back(tmp_path: Path) -> None:
    cluster = BusyCluster()
    cluster.apply_errors = [WAIT]
    cluster.pods = [FAILED_POD]

    outcome, detail = run_tick(cluster, tmp_path)

    assert outcome == "failed"
    assert cluster.applied_tags() == [NEW, OLD]
    assert "runtime-x (CrashLoopBackOff)" in detail
    assert not (tmp_path / PAUSE_FILE).exists()


def test_a_runtime_that_failed_while_paused_takes_the_way_back_first(
    tmp_path: Path,
) -> None:
    cluster = _pause_one(tmp_path)
    cluster.pods = [FAILED_POD]
    for name in (MAIN, HELD, DELEGATION):
        cluster.images[name] = (cluster.images[name][0], NEW)

    outcome, detail = run_tick(cluster, tmp_path, NOW + timedelta(minutes=30))

    assert outcome == "failed", detail
    assert cluster.applied_tags() == [NEW, OLD]
    assert not (tmp_path / PAUSE_FILE).exists()


def test_a_resumed_roll_that_is_refused_goes_back_to_its_from_tag(
    tmp_path: Path,
) -> None:
    cluster = _pause_one(tmp_path)
    cluster.apply_errors = ["error: forbidden\n"]
    for name in (MAIN, HELD, DELEGATION):
        cluster.images[name] = (cluster.images[name][0], NEW)

    run_tick(cluster, tmp_path, NOW + timedelta(minutes=30))

    assert cluster.applied_tags() == [NEW, NEW, OLD]
    assert not (tmp_path / PAUSE_FILE).exists()


def test_a_resumed_roll_is_not_stopped_by_a_deployment_still_rolling(
    tmp_path: Path,
) -> None:
    cluster = _pause_one(tmp_path)
    cluster.writer_replicas = 2

    run_tick(cluster, tmp_path, NOW + timedelta(minutes=30))

    assert cluster.applied_tags() == [NEW, NEW]


def test_runtimes_that_cannot_be_read_pause_and_are_a_failed_run(
    tmp_path: Path,
) -> None:
    cluster = BusyCluster()
    cluster.apply_errors = [WAIT]
    cluster.pods_unreadable = True

    outcome, detail = run_tick(cluster, tmp_path)

    assert outcome == "failed"
    assert "the runtimes could not be read" in detail
    assert cluster.applied_tags() == [NEW]
    assert (tmp_path / PAUSE_FILE).exists()


@pytest.mark.parametrize(
    "error",
    [
        _recorded("migrate_job_timeout"),
        "error: forbidden\n",
        # A wait loop's last line with no wait that ran out.
        'error: deployments.apps "x" not found\nNOT READY: x\nFATAL: 1 Deployment(s) did not become ready: x\n',
        'error: deployments.apps "x" not found\nFATAL: x did not become ready at registry.example/lab/r:t\n',
        # A run-out wait beside a step that failed for another reason.
        _recorded("member_deadline")
        + "FATAL: applied Deployment x runs the auto-wiring kernel and is not in strict wiring mode\n",
    ],
    ids=[
        "failed-job",
        "other-error",
        "beta-ending-without-a-wait",
        "member-ending-without-a-wait",
        "wait-beside-another-failed-step",
    ],
)
def test_other_apply_refusals_still_take_the_way_back(
    tmp_path: Path, error: str
) -> None:
    cluster = BusyCluster()
    cluster.apply_errors = [error]

    run_tick(cluster, tmp_path)

    assert cluster.applied_tags() == [NEW, OLD]
    assert not (tmp_path / PAUSE_FILE).exists()


def test_a_check_that_only_ran_out_of_rollout_time_pauses(tmp_path: Path) -> None:
    cluster = BusyCluster()
    cluster.check_detail = "onex-api not rolled out; omninode-runtime not rolled out"

    outcome, detail = run_tick(cluster, tmp_path)

    assert outcome == "completed", detail
    assert cluster.applied_tags() == [NEW]
    assert (tmp_path / PAUSE_FILE).exists()


def test_a_check_with_any_other_note_takes_the_way_back(tmp_path: Path) -> None:
    cluster = BusyCluster()
    cluster.check_detail = "onex-api not rolled out; smoke exited 1: refused"

    run_tick(cluster, tmp_path)

    assert cluster.applied_tags() == [NEW, OLD]
    assert not (tmp_path / PAUSE_FILE).exists()


def test_a_damaged_pause_record_changes_nothing(tmp_path: Path) -> None:
    (tmp_path / PAUSE_FILE).write_text("{")
    cluster = BusyCluster()

    outcome, detail = run_tick(cluster, tmp_path)

    assert outcome == "failed"
    assert "nothing was changed" in detail
    assert cluster.changes == []


def test_a_pause_that_cannot_be_written_is_a_failed_run(tmp_path: Path) -> None:
    (tmp_path / f"{PAUSE_FILE}.tmp").mkdir()
    cluster = BusyCluster()
    cluster.apply_errors = [WAIT]

    outcome, detail = run_tick(cluster, tmp_path)

    assert outcome == "failed"
    assert "could not be written" in detail
    assert cluster.applied_tags() == [NEW]


def test_a_paused_tag_the_registry_no_longer_lists_is_dropped(tmp_path: Path) -> None:
    cluster = _pause_one(tmp_path)
    cluster.tags = [OLD, NEWER]

    run_tick(cluster, tmp_path, NOW + timedelta(minutes=30))

    assert cluster.applied_tags() == [NEW, NEWER]


def test_a_paused_roll_older_than_what_runs_is_dropped(tmp_path: Path) -> None:
    cluster = _pause_one(tmp_path)
    cluster.tags.append(NEWER)
    for name in (MAIN, HELD, DELEGATION):
        cluster.images[name] = (cluster.images[name][0], NEWER)

    run_tick(cluster, tmp_path, NOW + timedelta(minutes=30))

    assert NEW not in cluster.applied_tags()[1:]
    assert not (tmp_path / PAUSE_FILE).exists()


def test_a_branch_pin_drops_the_pause(tmp_path: Path) -> None:
    cluster = _pause_one(tmp_path)
    at = NOW + timedelta(minutes=30)
    pin = FileBranchPin(tmp_path / BRANCH_PIN_FILE)
    pin.write(
        ModelLabBranchPin(
            namespace="lab-under-test",
            tag=f"{NEW}-mkt-0123456789",
            sha="0" * 40,
            base_tag=NEW,
            pinned_at=NOW,
            until=NOW + timedelta(hours=2),
        )
    )
    handler = create_handler(
        reader=cluster,
        runner=cluster,
        clock=lambda: at,
        records=tmp_path,
        pin=pin,
    )

    handler.handle(tick(at))

    assert cluster.applied_tags() == [NEW]
    assert not (tmp_path / PAUSE_FILE).exists()


@pytest.mark.parametrize(
    ("status", "found"),
    [
        ({"initContainerStatuses": [{"restartCount": 3}]}, True),
        ({"containerStatuses": [{"restartCount": 2}]}, False),
        ({"containerStatuses": [{"restartCount": 9, "ready": True}]}, False),
        (
            {
                "containerStatuses": [
                    {"state": {"waiting": {"reason": "ImagePullBackOff"}}}
                ]
            },
            True,
        ),
        (
            {
                "containerStatuses": [
                    {"state": {"waiting": {"reason": "ContainerCreating"}}}
                ]
            },
            False,
        ),
    ],
)
def test_only_a_failed_container_counts_as_a_failed_runtime(
    tmp_path: Path, status: dict[str, object], found: bool
) -> None:
    cluster = BusyCluster()
    cluster.apply_errors = [WAIT]
    cluster.pods = [{"metadata": {"name": "p"}, "status": status}]

    run_tick(cluster, tmp_path)

    assert cluster.applied_tags() == ([NEW, OLD] if found else [NEW])


@pytest.mark.parametrize("name", RUN_OUT_WAITS)
def test_every_run_out_wait_of_the_apply_script_pauses(
    tmp_path: Path, name: str
) -> None:
    cluster = BusyCluster()
    cluster.apply_errors = [_recorded(name)]

    outcome, detail = run_tick(cluster, tmp_path)

    assert outcome == "completed", detail
    assert cluster.applied_tags() == [NEW]
    assert cluster.verdicts() == ["paused"]
    assert (tmp_path / PAUSE_FILE).exists()


@pytest.mark.parametrize("name", RUN_OUT_WAITS)
def test_every_run_out_wait_of_the_apply_script_reads_the_failed_runtimes(
    tmp_path: Path, name: str
) -> None:
    cluster = BusyCluster()
    cluster.apply_errors = [_recorded(name)]
    cluster.pods = [FAILED_POD]

    outcome, detail = run_tick(cluster, tmp_path)

    assert outcome == "failed"
    assert cluster.applied_tags() == [NEW, OLD]
    assert "failed runtimes: runtime-x (CrashLoopBackOff)" in detail
    assert not (tmp_path / PAUSE_FILE).exists()


# NOW is 06:00 UTC and the roll window is 05:00-09:00: +4h is outside it the same day, +22h the next day.
@pytest.mark.parametrize("hours", [4, 12, 22])
def test_a_runtime_that_failed_takes_the_way_back_outside_the_roll_window(
    tmp_path: Path, hours: int
) -> None:
    cluster = _pause_one(tmp_path)
    cluster.pods = [FAILED_POD]

    outcome, detail = run_tick(cluster, tmp_path, NOW + timedelta(hours=hours))

    assert outcome == "failed", detail
    assert cluster.applied_tags() == [NEW, OLD]
    assert "runtime-x (CrashLoopBackOff)" in detail
    assert cluster.verdicts()[-1] == "rolled_back"
    assert not (tmp_path / PAUSE_FILE).exists()


def test_the_way_back_of_a_paused_roll_is_taken_once(tmp_path: Path) -> None:
    cluster = _pause_one(tmp_path)
    cluster.pods = [FAILED_POD]
    _host_tick(cluster, tmp_path, NOW + timedelta(hours=4))
    for name in (MAIN, HELD, DELEGATION):
        cluster.images[name] = (cluster.images[name][0], OLD)
    cluster.pods = []

    # The next day's window: the roll that was taken back is held, not applied again.
    outcome, detail = _host_tick(cluster, tmp_path, NOW + timedelta(days=1))

    assert outcome == "failed"
    assert "is held until a newer build lands" in detail
    assert cluster.applied_tags() == [NEW, OLD]


def test_a_way_back_that_is_refused_is_a_failed_run(tmp_path: Path) -> None:
    cluster = _pause_one(tmp_path)
    cluster.apply_errors = ["error: forbidden\n"]
    cluster.pods = [FAILED_POD]

    outcome, detail = run_tick(cluster, tmp_path, NOW + timedelta(hours=4))

    assert outcome == "failed"
    assert "forbidden" in detail


def test_outside_the_window_a_paused_roll_with_no_failed_runtime_waits(
    tmp_path: Path,
) -> None:
    cluster = _pause_one(tmp_path)

    outcome, detail = run_tick(cluster, tmp_path, NOW + timedelta(hours=4))

    assert outcome == "completed", detail
    assert "outside the roll window" in detail
    assert f"the roll to {NEW} is paused since 2026-12-29T06:00:00Z" in detail
    assert cluster.applied_tags() == [NEW]
    assert (tmp_path / PAUSE_FILE).exists()


#: A runtime that runs, never becomes ready and never restarts: no declared failure names it.
NEVER_READY_POD = {
    "metadata": {"name": "runtime-y"},
    "status": {
        "containerStatuses": [
            {"state": {"running": {}}, "ready": False, "restartCount": 0}
        ]
    },
}
#: The bound the tests store in the settings row.
BOUND = timedelta(minutes=360)


def _bounded(cluster: BusyCluster, row: str = "360") -> BusyCluster:
    cluster.store[load_lab_rollout_keys()["max_paused_minutes"]] = row
    return cluster


def test_a_runtime_that_never_becomes_ready_is_taken_back_after_the_bound(
    tmp_path: Path,
) -> None:
    cluster = _bounded(_pause_one(tmp_path))
    cluster.pods = [NEVER_READY_POD]
    cluster.apply_errors = [WAIT]
    run_tick(cluster, tmp_path, NOW + timedelta(minutes=30))
    assert cluster.applied_tags() == [NEW, NEW]

    outcome, detail = run_tick(cluster, tmp_path, NOW + timedelta(hours=7))

    assert outcome == "failed", detail
    assert cluster.applied_tags() == [NEW, NEW, OLD]
    assert "paused for more than 360 minutes" in detail
    assert cluster.verdicts()[-1] == "rolled_back"
    assert not (tmp_path / PAUSE_FILE).exists()


@pytest.mark.parametrize(
    ("past", "tags"),
    [(timedelta(0), [NEW]), (timedelta(minutes=1), [NEW, OLD])],
    ids=["at-the-bound", "past-the-bound"],
)
def test_the_way_back_starts_only_past_the_bound(
    tmp_path: Path, past: timedelta, tags: list[str]
) -> None:
    cluster = _bounded(_pause_one(tmp_path))

    run_tick(cluster, tmp_path, NOW + BOUND + past)

    assert cluster.applied_tags() == tags


def test_runtimes_that_cannot_be_read_are_taken_back_after_the_bound(
    tmp_path: Path,
) -> None:
    cluster = _bounded(BusyCluster())
    cluster.apply_errors = [WAIT]
    cluster.pods_unreadable = True
    run_tick(cluster, tmp_path)

    outcome, detail = run_tick(cluster, tmp_path, NOW + timedelta(hours=7))

    assert outcome == "failed", detail
    assert cluster.applied_tags() == [NEW, OLD]
    assert "paused for more than 360 minutes" in detail
    assert not (tmp_path / PAUSE_FILE).exists()


def test_the_roll_taken_back_after_the_bound_is_held_until_a_newer_build(
    tmp_path: Path,
) -> None:
    cluster = _bounded(_pause_one(tmp_path))
    _host_tick(cluster, tmp_path, NOW + timedelta(hours=7))
    for name in (MAIN, HELD, DELEGATION):
        cluster.images[name] = (cluster.images[name][0], OLD)

    _, detail = _host_tick(cluster, tmp_path, NOW + timedelta(days=1))

    assert "is held until a newer build lands" in detail
    assert cluster.applied_tags() == [NEW, OLD]
    cluster.tags.append(NEWER)
    _host_tick(cluster, tmp_path, NOW + timedelta(days=1, minutes=30))
    assert cluster.applied_tags() == [NEW, OLD, NEWER]


def test_a_hold_the_roll_cannot_keep_stops_the_way_back_of_a_spent_bound(
    tmp_path: Path,
) -> None:
    cluster = _bounded(_pause_one(tmp_path))
    hold(tmp_path, "onex-api", NOW + timedelta(hours=8))

    outcome, detail = run_tick(cluster, tmp_path, NOW + timedelta(hours=7))

    assert outcome == "failed", detail
    assert "cannot keep the holds of onex-api" in detail
    assert "paused for more than 360 minutes" in detail
    assert cluster.applied_tags() == [NEW]
    assert (tmp_path / PAUSE_FILE).exists()


@pytest.mark.parametrize("row", ["", "0", "six hours"], ids=["no-row", "zero", "text"])
def test_with_no_usable_bound_row_a_pause_ends_on_the_next_utc_day(
    tmp_path: Path, row: str
) -> None:
    cluster = _bounded(_pause_one(tmp_path), row)

    outcome, detail = run_tick(cluster, tmp_path, NOW + timedelta(hours=12))

    assert outcome == "completed", detail
    assert cluster.applied_tags() == [NEW]

    outcome, detail = run_tick(cluster, tmp_path, NOW + timedelta(hours=18))

    assert outcome == "failed", detail
    assert "still paused on a later UTC day" in detail
    assert cluster.applied_tags() == [NEW, OLD]
    assert not (tmp_path / PAUSE_FILE).exists()


def test_a_newer_build_replaces_a_paused_roll(tmp_path: Path) -> None:
    cluster = _pause_one(tmp_path)
    cluster.tags.append(NEWER)
    cluster.images[MAIN] = (cluster.images[MAIN][0], NEW)
    # The paused Deployment is still rolling: the newer build must not wait for it to be Ready.
    cluster.writer_replicas = 2

    outcome, detail = run_tick(cluster, tmp_path, NOW + timedelta(minutes=30))

    assert outcome == "completed", detail
    assert cluster.applied_tags() == [NEW, NEWER]
    assert cluster.verdicts()[-1] == "rolled"
    assert not (tmp_path / PAUSE_FILE).exists()


def test_a_replacing_build_keeps_the_paused_way_back_and_the_first_time(
    tmp_path: Path,
) -> None:
    cluster = _bounded(_pause_one(tmp_path))
    cluster.tags.append(NEWER)
    for name in (MAIN, HELD, DELEGATION):
        cluster.images[name] = (cluster.images[name][0], NEW)
    cluster.apply_errors = [WAIT]

    run_tick(cluster, tmp_path, NOW + timedelta(minutes=30))

    paused = _paused(tmp_path)
    assert (paused.roll.from_tag, paused.roll.to_tag) == (OLD, NEWER)
    assert paused.paused_at == NOW

    run_tick(cluster, tmp_path, NOW + timedelta(hours=7))

    assert cluster.applied_tags() == [NEW, NEWER, OLD]


def test_a_replacing_build_that_is_refused_goes_back_to_the_paused_from_tag(
    tmp_path: Path,
) -> None:
    cluster = _pause_one(tmp_path)
    cluster.tags.append(NEWER)
    for name in (MAIN, HELD, DELEGATION):
        cluster.images[name] = (cluster.images[name][0], NEW)
    cluster.apply_errors = ["error: forbidden\n"]

    run_tick(cluster, tmp_path, NOW + timedelta(minutes=30))

    assert cluster.applied_tags() == [NEW, NEWER, OLD]


def test_a_failed_check_with_no_detail_takes_the_way_back(tmp_path: Path) -> None:
    cluster = BusyCluster()
    cluster.check_fails_silently = True

    outcome, detail = run_tick(cluster, tmp_path)

    assert outcome == "failed"
    assert "the check gave no detail" in detail
    assert cluster.applied_tags() == [NEW, OLD]
    assert not (tmp_path / PAUSE_FILE).exists()


def test_outside_the_window_runtimes_that_cannot_be_read_are_a_failed_run(
    tmp_path: Path,
) -> None:
    cluster = _pause_one(tmp_path)
    cluster.pods_unreadable = True

    outcome, detail = run_tick(cluster, tmp_path, NOW + timedelta(hours=4))

    assert outcome == "failed"
    assert "the runtimes could not be read" in detail
    assert cluster.applied_tags() == [NEW]
    assert (tmp_path / PAUSE_FILE).exists()


def test_runs_in_flight_hold_the_next_apply_but_not_the_way_back(
    tmp_path: Path,
) -> None:
    cluster = _pause_one(tmp_path)
    cluster.log = OPEN_RUN
    at = NOW + timedelta(minutes=10)

    outcome, detail = run_tick(cluster, tmp_path, at)

    assert outcome == "completed", detail
    assert cluster.applied_tags() == [NEW]

    cluster.pods = [FAILED_POD]
    run_tick(cluster, tmp_path, at)

    assert cluster.applied_tags() == [NEW, OLD]


def test_a_hold_the_roll_cannot_keep_stops_the_way_back_and_names_it(
    tmp_path: Path,
) -> None:
    cluster = _pause_one(tmp_path)
    cluster.pods = [FAILED_POD]
    hold(tmp_path, "onex-api", NOW + timedelta(hours=8))

    outcome, detail = run_tick(cluster, tmp_path, NOW + timedelta(hours=4))

    assert outcome == "failed"
    assert "runtime-x (CrashLoopBackOff)" in detail
    assert "cannot keep the holds of onex-api" in detail
    assert cluster.applied_tags() == [NEW]
    assert cluster.verdicts()[-1] == "failed"
    assert (tmp_path / PAUSE_FILE).exists()


@pytest.mark.parametrize("pods", [[], [FAILED_POD]], ids=["healthy", "failed"])
def test_a_roll_hold_applies_nothing_while_paused(
    tmp_path: Path, pods: list[dict[str, object]]
) -> None:
    cluster = _pause_one(tmp_path)
    cluster.pods = pods
    at = NOW + timedelta(minutes=30)
    (tmp_path / ROLL_WAIT_FILE).write_text(
        ModelLabRollWait(
            commit="0" * 40,
            owner="lane-under-test",
            expires_at=NOW + timedelta(hours=2),
        ).model_dump_json()
    )
    outcome, detail = _host_tick(cluster, tmp_path, at)

    assert cluster.applied_tags() == [NEW]
    assert (tmp_path / PAUSE_FILE).exists()
    assert "roll hold by lane-under-test" in detail
    assert outcome == ("failed" if pods else "completed"), detail
    assert ("runtime-x (CrashLoopBackOff)" in detail) is bool(pods)


def test_a_barred_way_back_whose_row_is_not_written_says_so(tmp_path: Path) -> None:
    cluster = _pause_one(tmp_path)
    cluster.pods = [FAILED_POD]
    cluster.status_fails = True
    hold(tmp_path, "onex-api", NOW + timedelta(hours=8))

    outcome, detail = run_tick(cluster, tmp_path, NOW + timedelta(hours=4))

    assert outcome == "failed"
    assert "the STATUS row was not written" in detail


def test_a_roll_hold_with_a_stale_image_is_a_failed_run_and_names_the_pause(
    tmp_path: Path,
) -> None:
    cluster = _pause_one(tmp_path)
    (tmp_path / ROLL_WAIT_FILE).write_text(
        ModelLabRollWait(
            commit="0" * 40,
            owner="lane-under-test",
            expires_at=NOW + timedelta(hours=8),
        ).model_dump_json()
    )

    # +6h: what still runs the old tag was built more than a day ago.
    outcome, detail = _host_tick(cluster, tmp_path, NOW + timedelta(hours=6))

    assert outcome == "failed", detail
    assert "alarms=" in detail
    assert f"the roll to {NEW} is paused since" in detail
    assert cluster.applied_tags() == [NEW]
