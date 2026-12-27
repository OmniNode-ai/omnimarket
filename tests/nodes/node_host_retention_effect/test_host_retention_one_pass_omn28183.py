# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28183: one retention pass at a time holds a folder class, and an entry that is gone is no failure.

The errors both units reported on 2026-12-22T18:00Z are the ones the controls below reproduce: a file inside a run folder
that the other unit had just removed.
"""

from __future__ import annotations

import fcntl
import os
import shutil
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_retention_effect import (
    runtime_host_retention_tick as tick,
)
from omnimarket.nodes.node_host_retention_effect.handlers import (
    handler_host_retention as module,
)
from omnimarket.nodes.node_host_retention_effect.handlers import (
    host_retention_ports as ports,
)
from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_ports import (
    NotFinishedError,
)
from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    FakeRunnerRemove,
    entry,
    make_ports,
    run,
)
from tests.nodes.node_host_retention_effect.test_host_retention_busy_runner_omn28172 import (
    JobEndsAfter,
    runner_fields,
    runner_scene,
)
from tests.nodes.node_host_retention_effect.test_host_retention_evidence import (
    evidence_class,
)

pytestmark = pytest.mark.unit


def _run(tmp_path: Path, root: Path, **kwargs: object):
    row = evidence_class(root)
    row.pop("evidence_globs")
    return run(tmp_path, {"age_classes": [row]}, ports=make_ports(), **kwargs)


@pytest.mark.parametrize("dry_run", [False, True])
def test_class_held_elsewhere_is_left_to_its_holder(
    tmp_path: Path, dry_run: bool
) -> None:
    root = tmp_path / "runs"
    old = entry(root, "lane-a", days=5)
    other = os.open(root, os.O_RDONLY)
    fcntl.flock(other, fcntl.LOCK_EX)
    try:
        result = _run(tmp_path, root, dry_run=dry_run)
        assert result.errors == ()
        (totals,) = result.totals
        assert totals.kept_by_reason.get("class_held_elsewhere", 0) == (
            0 if dry_run else 1
        )
        assert old.exists()
    finally:
        os.close(other)
    # The holder has ended: the next pass does the work.
    result = _run(tmp_path, root)
    assert result.errors == ()
    assert not old.exists()


def test_the_folder_is_held_while_a_pass_removes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "runs"
    entry(root, "lane-a", days=5)
    seen: list[bool] = []
    remove = module._remove

    def watched(path: Path, uid: int) -> None:
        with module._held_folder(root, False) as held:
            seen.append(held)
        remove(path, uid)

    monkeypatch.setattr(module, "_remove", watched)
    assert _run(tmp_path, root).errors == ()
    assert seen == [False]


@pytest.mark.parametrize("left", [False, True])
def test_an_entry_already_gone_is_no_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, left: bool
) -> None:
    root = tmp_path / "runs"
    old = entry(root, "lane-a", days=5)

    def raced(path: Path, uid: int) -> None:
        if not left:
            shutil.rmtree(path)
        raise FileNotFoundError(2, "No such file or directory", "logging")

    monkeypatch.setattr(module, "_remove", raced)
    result = _run(tmp_path, root)
    (totals,) = result.totals
    if left:
        # Control: something of the entry is still there, so the failure is reported.
        assert old.exists()
        assert any("FileNotFoundError" in str(error) for error in result.errors)
    else:
        assert result.errors == ()
        assert totals.kept_by_reason.get("already_gone") == 1


# ------------------------------------------------------------- behind the work of the host


def test_a_slow_removal_in_a_runner_is_left_to_the_next_pass(tmp_path: Path) -> None:
    class Slow(FakeRunnerRemove):
        def remove(self, *_: object) -> None:
            raise NotFinishedError("docker exec: no answer in 900 s")

    big, *_ = runner_scene(tmp_path)
    result = run(
        tmp_path,
        runner_fields(tmp_path, 0),
        ports=make_ports(runner_state=JobEndsAfter(1), runner_remove=Slow(big.parent)),
        classes=("runner_work",),
    )
    assert result.errors == ()
    reasons = [totals.kept_by_reason for totals in result.totals]
    assert any(r.get("still_removing") for r in reasons), reasons


@pytest.mark.parametrize("tool", ["/usr/bin/ionice", None])
def test_idle_io_puts_this_process_and_what_it_starts_last(
    monkeypatch: pytest.MonkeyPatch, tool: str | None
) -> None:
    calls: list[list[str]] = []

    def one_pass(**_: object) -> tuple[int, dict[str, object]]:
        calls.append(["pass"])
        return 0, {"status": "ok"}

    monkeypatch.setattr(ports.shutil, "which", lambda _name: tool)
    monkeypatch.setattr(ports.subprocess, "run", lambda argv, **_: calls.append(argv))
    monkeypatch.setattr(tick, "run_once", one_pass)
    assert tick.main(["--host", "pool-a"]) == 0
    idle = ["ionice", "-c3", "-p", str(os.getpid())]
    assert calls == ([idle, ["pass"]] if tool else [["pass"]])
