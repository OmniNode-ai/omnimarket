# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A recorded roll hold stops the scheduled roll until the newest build holds its commit or it expires (OMN-27589 AC18).

The history reader runs against a real git repository; the registry, the cluster and the image commits are fixtures.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.models.lab_rollout.model_lab_rollout_decision import (
    ModelWorkloadImage,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect import runtime_lab_rollout_tick
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
    FileRollWait,
    LabRolloutContext,
    ModelRuntimeContainer,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_merged_lag import (
    GitMergedHistory,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.container.container_lab_rollout_scheduled import (
    load_lab_rollout_keys,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.handlers.handler_lab_rollout_scheduled import (
    HandlerLabRolloutScheduled,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    EnumRolloutVerdict,
    ModelLabRollWait,
)

from .test_golden_chain_lab_rollout_scheduled import (
    SETTINGS,
    Rig,
    make_ports,
    tick,
)
from .test_merged_not_running_omn28116 import T0, Reader, Runner, _git, _store

pytestmark = pytest.mark.unit

OLD_TAG = "20261222T1000Z-aaaaaaaa"
NEW_TAG = "20261223T0100Z-bbbbbbbb"
PATH = "src/omnimarket/handler.py"
OVERLAY = SETTINGS.model_copy(
    update={
        "runtime_merged_not_running_max_age_hours": 1,
        "runtime_paths": ("src",),
    }
)


def _commit(repo: Path, subject: str, at: datetime) -> str:
    target = repo / PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a") as handle:
        handle.write(f"# {subject}\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--no-verify", "-m", subject, at=at)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, str, str, str]:
    """origin/dev holds, after the running commit, a change the newest build carries and the awaited fix."""
    clone = tmp_path / "clone"
    clone.mkdir()
    _git(clone, "init", "-q")
    running = _commit(clone, "seed", T0 - timedelta(hours=20))
    carried = _commit(clone, "fix: carried", T0 - timedelta(hours=5))
    fix = _commit(clone, "fix: awaited", T0 - timedelta(hours=3))
    _git(clone, "update-ref", "refs/remotes/origin/dev", fix)
    return clone, running, carried, fix


class ImageCommits:
    def __init__(self, commits: dict[str, str]) -> None:
        self._commits = commits

    def read_commit(self, image: str, tag: str) -> str:
        return self._commits[tag]


def _rig(repo: Path, running: str, newest: str, record: Path) -> Rig:
    rig = make_ports(
        tags=(NEW_TAG, OLD_TAG),
        images=(ModelWorkloadImage(image="runtime", tag=OLD_TAG),),
    )
    container = ModelRuntimeContainer(
        kind="Deployment",
        name=OVERLAY.runtime_deployment,
        container="runtime",
        image="registry.example.invalid/lab/runtime",
        tag=OLD_TAG,
    )
    rig.ports.workloads.containers = (container,)
    history = GitMergedHistory(
        LabRolloutContext(Reader(_store()), load_lab_rollout_keys(), Runner({}, {})),
        repo,
        "refs/remotes/origin/dev",
    )
    ports = replace(
        rig.ports,
        wait=FileRollWait(record),
        image_commits=ImageCommits({OLD_TAG: running, NEW_TAG: newest}),
        history=history,
    )
    return Rig(ports=ports, applier=rig.applier, status=rig.status)


def _record(path: Path, commit: str, expires_at: datetime) -> None:
    path.write_text(
        json.dumps(
            {
                "commit": commit,
                "owner": "lane-under-test",
                "expires_at": expires_at.isoformat(),
            }
        )
    )


def test_hold_applies_nothing_and_the_lag_row_counts_every_missing_change(
    repo: tuple[Path, str, str, str], tmp_path: Path
) -> None:
    clone, running, carried, fix = repo
    record = tmp_path / "roll-hold.json"
    _record(record, fix, T0 + timedelta(hours=6))
    rig = _rig(clone, running, carried, record)

    event = HandlerLabRolloutScheduled(ports=rig.ports, settings=OVERLAY).handle(
        tick(T0)
    )

    assert event is not None
    assert event.outcome == "completed"
    assert "roll hold" in event.detail
    assert "lane-under-test" in event.detail
    assert fix[:10] in event.detail
    assert rig.applier.applied == []
    (row,) = rig.status.rows
    assert row.verdict == EnumRolloutVerdict.MERGED_NOT_RUNNING
    assert "lacks 2 merged runtime changes" in row.detail
    assert "lane-under-test" in row.detail
    assert record.exists()


def test_hold_ends_once_the_newest_build_holds_the_commit(
    repo: tuple[Path, str, str, str], tmp_path: Path
) -> None:
    clone, running, _, fix = repo
    record = tmp_path / "roll-hold.json"
    _record(record, fix, T0 + timedelta(hours=6))
    rig = _rig(clone, running, fix, record)

    HandlerLabRolloutScheduled(ports=rig.ports, settings=OVERLAY).handle(tick(T0))

    assert [roll.to_tag for roll in rig.applier.applied] == [NEW_TAG]
    assert not record.exists()


def test_hold_ends_when_it_expires(
    repo: tuple[Path, str, str, str], tmp_path: Path
) -> None:
    clone, running, carried, fix = repo
    record = tmp_path / "roll-hold.json"
    _record(record, fix, T0)
    rig = _rig(clone, running, carried, record)

    HandlerLabRolloutScheduled(ports=rig.ports, settings=OVERLAY).handle(tick(T0))

    assert [roll.to_tag for roll in rig.applier.applied] == [NEW_TAG]
    assert not record.exists()


def test_hold_stays_when_the_commit_cannot_be_compared(
    repo: tuple[Path, str, str, str], tmp_path: Path
) -> None:
    clone, running, carried, _ = repo
    record = tmp_path / "roll-hold.json"
    _record(record, "f" * 40, T0 + timedelta(hours=6))
    rig = _rig(clone, running, carried, record)

    event = HandlerLabRolloutScheduled(ports=rig.ports, settings=OVERLAY).handle(
        tick(T0)
    )

    assert event is not None
    assert "newest build unread" in event.detail
    assert rig.applier.applied == []
    assert record.exists()


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        '{"commit": "abc", "owner": "x", "expires_at": "2026-12-23T09:00:00Z"}',
        '{"commit": "'
        + "a" * 40
        + '", "owner": "x", "expires_at": "2026-12-23T09:00:00"}',
    ],
)
def test_a_malformed_hold_record_applies_nothing_and_fails_the_run(
    repo: tuple[Path, str, str, str], tmp_path: Path, content: str
) -> None:
    clone, running, carried, _ = repo
    record = tmp_path / "roll-hold.json"
    record.write_text(content)
    rig = _rig(clone, running, carried, record)

    event = HandlerLabRolloutScheduled(ports=rig.ports, settings=OVERLAY).handle(
        tick(T0)
    )

    assert event is not None
    assert event.outcome == "failed"
    assert "roll hold record" in event.detail
    assert rig.applier.applied == []


def test_the_host_tick_reads_the_hold_from_its_state_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, object] = {}

    class StopError(Exception):
        pass

    def capture(**kwargs: object) -> None:
        seen.update(kwargs)
        raise StopError

    monkeypatch.setattr(runtime_lab_rollout_tick, "create_handler", capture)
    _record(tmp_path / "roll-hold.json", "a" * 40, T0)

    with pytest.raises(StopError):
        runtime_lab_rollout_tick.run_once(
            environ={"PATH": "/usr/bin"},
            now=T0,
            state_dir=tmp_path,
            command_timeout_s=5,
        )

    wait = seen["wait"]
    assert isinstance(wait, FileRollWait)
    assert wait.read() == ModelLabRollWait(
        commit="a" * 40, owner="lane-under-test", expires_at=T0
    )
