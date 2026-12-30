# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A busy host pauses a scheduled lab roll; only a failed runtime starts the way back (OMN-28116).

The declared apply waits on each rollout with a time limit. On a busy host that limit runs out although no runtime has
failed, and the run used to roll the whole namespace back. It now records a pause, and the next run applies the same
roll again for the runtimes that are left. A wait that runs out with a failed runtime, a failed migrate Job and every
other refusal keep the way back. The handler here is the one the node's factory builds for the host tick, over the
fixture cluster of the once-a-day test.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    FileBranchPin,
    ModelCommandResult,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.container.container_lab_rollout_scheduled import (
    create_handler,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_lab_roll_gate import (
    PAUSE_FILE,
    ROLL_DAY_FILE,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    ModelLabBranchPin,
    ModelLabRollPause,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.runtime_lab_rollout_tick import (
    BRANCH_PIN_FILE,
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
    Cluster,
    run_tick,
)

pytestmark = pytest.mark.unit

WAIT = "error: timed out waiting for the condition\n"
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
        if argv[0] == "check-lab" and self.check_detail:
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


def test_a_roll_still_paused_on_a_later_day_is_a_failed_run(tmp_path: Path) -> None:
    cluster = _pause_one(tmp_path)
    cluster.apply_errors = [WAIT]

    outcome, _ = run_tick(cluster, tmp_path, NOW + timedelta(days=1))

    assert outcome == "failed"
    assert cluster.applied_tags() == [NEW, NEW]
    assert (tmp_path / PAUSE_FILE).exists()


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
        "error: timed out waiting for the condition on jobs/m\nFATAL: m did not complete\n",
        "error: forbidden\n",
    ],
    ids=["failed-job", "other-error"],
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
