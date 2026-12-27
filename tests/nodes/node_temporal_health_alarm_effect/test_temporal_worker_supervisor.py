# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One persistent worker unit serves the workflow 1, reader, closer and prune task queues (OMN-24901).

The unit's runtime starts one child worker per declared task queue from the checkout the unit names, and ends them all
when any one ends, so the unit's restart policy starts every queue again. A declared worker whose module the checkout does
not carry is left out and named in the start line; a checkout carrying none of them is refused.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

from omnimarket.nodes.node_temporal_health_alarm_effect import (
    runtime_temporal_worker as worker,
)

PRIMARY = "omnimarket.nodes.node_prove_running_workflow"
READER = "omnimarket.nodes.node_merged_change_runner_read_workflow.runtime_runner_read_worker"
CLOSER = "omnimarket.nodes.node_sprint_closer_effect"
PRUNE = "omnimarket.nodes.node_worktree_prune_temporal_effect"
LAB_FILL = "omnimarket.nodes.node_lab_fill_temporal_effect"
FLOOR_FILL = "omnimarket.nodes.node_floor_fill_temporal_workflow"
ITEM_OWNER = (
    "omnimarket.nodes.node_item_owner_dispatch_effect.runtime_item_owner_worker"
)
LANDING = "omnimarket.nodes.node_landing_temporal_workflow"
QUEUES = {
    "onex-item-owner",
    "onex-merged-change-runner-read",
    "onex-sprint-closer",
    "onex-worktree-prune",
    "onex-fill-tick",
    "onex-floor-fill",
    "onex-landing-pass",
}


def _carry(project: Path, module: str) -> None:
    """Make ``project`` carry ``module`` the way a checkout does: a package directory, or a module file."""
    parts = module.split(".")
    base = project / "src" / Path(*parts[:-1])
    base.mkdir(parents=True, exist_ok=True)
    if parts[-1].startswith("runtime_"):
        (base / f"{parts[-1]}.py").write_text("", encoding="utf-8")
    else:
        (base / parts[-1]).mkdir(exist_ok=True)


def _project(tmp_path: Path, *modules: str) -> Path:
    (tmp_path / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    for module in modules:
        _carry(tmp_path, module)
    return tmp_path


def _settings(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    monkeypatch.delenv("ONEX_TEMPORAL_ADDRESS", raising=False)
    monkeypatch.delenv("ONEX_TEMPORAL_NAMESPACE", raising=False)
    return worker.worker_settings()


@pytest.mark.unit
def test_the_contract_declares_the_reader_closer_prune_and_lab_fill_queues() -> None:
    declared = worker.worker_settings()["also_serves"]
    assert {str(entry["task_queue"]) for entry in declared} == QUEUES
    assert {str(entry["module"]) for entry in declared} == {
        READER,
        CLOSER,
        PRUNE,
        LAB_FILL,
        ITEM_OWNER,
        FLOOR_FILL,
        LANDING,
    }


@pytest.mark.unit
def test_one_command_per_declared_worker_the_checkout_carries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(
        tmp_path,
        PRIMARY,
        READER,
        CLOSER,
        PRUNE,
        LAB_FILL,
        ITEM_OWNER,
        FLOOR_FILL,
        LANDING,
    )
    settings = _settings(monkeypatch)
    commands, skipped = worker.worker_commands(
        settings, project, project / ".venv", "/omni"
    )
    assert skipped == []
    assert [c[c.index("-m") + 1] for c in commands] == [
        PRIMARY,
        READER,
        CLOSER,
        PRUNE,
        LAB_FILL,
        ITEM_OWNER,
        FLOOR_FILL,
        LANDING,
    ]
    for command in commands:
        assert command[:2] == [str(project / ".venv" / "bin" / "python"), "-m"]
    closer = commands[2]
    assert closer[closer.index("-m") + 2] == "worker"
    assert closer[closer.index("--target-host") + 1] == "127.0.0.1:7233"
    assert closer[closer.index("--omni-home") + 1] == "/omni"


@pytest.mark.unit
def test_a_worker_whose_module_the_checkout_lacks_is_left_out_and_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, PRIMARY, CLOSER)
    commands, skipped = worker.worker_commands(
        _settings(monkeypatch), project, project / ".venv", "/omni"
    )
    assert [c[c.index("-m") + 1] for c in commands] == [PRIMARY, CLOSER]
    assert sorted(skipped) == sorted(
        [READER, PRUNE, LAB_FILL, ITEM_OWNER, FLOOR_FILL, LANDING]
    )


@pytest.mark.unit
def test_a_checkout_without_the_primary_still_serves_the_other_queues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dev carries the reader, closer and prune modules but not the primary workflow: the unit must still poll them."""
    project = _project(tmp_path, READER, CLOSER, PRUNE, ITEM_OWNER)
    monkeypatch.setenv("ONEX_TEMPORAL_WORKER_PROJECT", str(project))
    settings = _settings(monkeypatch)
    assert worker.worker_project(settings) == project
    commands, skipped = worker.worker_commands(
        settings, project, project / ".venv", "/omni"
    )
    assert [c[c.index("-m") + 1] for c in commands] == [
        READER,
        CLOSER,
        PRUNE,
        ITEM_OWNER,
    ]
    assert skipped == [PRIMARY, LAB_FILL, FLOOR_FILL, LANDING]


@pytest.mark.unit
def test_a_checkout_carrying_no_declared_worker_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path)
    monkeypatch.setenv("ONEX_TEMPORAL_WORKER_PROJECT", str(project))
    with pytest.raises(ValueError, match="is not a checkout carrying"):
        worker.worker_project(_settings(monkeypatch))


@pytest.mark.unit
def test_the_probe_names_what_the_unit_would_serve(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = _project(tmp_path, PRIMARY, READER)
    monkeypatch.setenv("ONEX_TEMPORAL_WORKER_PROJECT", str(project))
    assert worker.main(["--omni-home", "/omni", "--state-dir", "/s", "--probe"]) == 0
    probe = json.loads(capsys.readouterr().out)
    assert probe["probe"] == "ok"
    assert probe["serves"] == [PRIMARY, READER]
    assert sorted(probe["skipped"]) == sorted(
        [CLOSER, PRUNE, LAB_FILL, ITEM_OWNER, FLOOR_FILL, LANDING]
    )


def _sleeper() -> list[str]:
    return [sys.executable, "-c", "import time; time.sleep(120)"]


@pytest.mark.unit
def test_when_one_worker_exits_the_others_are_ended_and_its_code_is_returned() -> None:
    started = time.monotonic()
    code = worker.supervise(
        [_sleeper(), [sys.executable, "-c", "raise SystemExit(3)"], _sleeper()],
        {},
        poll_interval=0.05,
        grace=5.0,
    )
    assert code == 3
    assert time.monotonic() - started < 30


@pytest.mark.unit
def test_a_worker_that_exits_cleanly_still_ends_the_unit_with_a_failure() -> None:
    """Restart=on-failure starts the unit again only for a failure, and a worker is never meant to end."""
    code = worker.supervise(
        [_sleeper(), [sys.executable, "-c", "raise SystemExit(0)"]],
        {},
        poll_interval=0.05,
        grace=5.0,
    )
    assert code == 1


_UNCONFIGURED = [sys.executable, "-c", "raise SystemExit(78)", "-m", "pkg.unset"]


@pytest.mark.unit
def test_a_worker_that_is_not_configured_is_named_and_the_others_keep_running(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """One module with no setting took every queue down (1170 restarts on the lab host): it is skipped by name."""
    code = worker.supervise(
        [
            _UNCONFIGURED,
            [sys.executable, "-c", "import time; time.sleep(2); raise SystemExit(4)"],
        ],
        {},
        poll_interval=0.05,
        grace=5.0,
        unconfigured_retry_s=600.0,
    )
    assert code == 4
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert lines == [
        {"unconfigured": "pkg.unset", "exit_code": 78, "retry_in_s": 600.0}
    ]


@pytest.mark.unit
def test_a_worker_whose_setting_arrives_is_served_without_a_unit_restart(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    setting = tmp_path / "setting"
    served = tmp_path / "served"
    program = (
        "import pathlib, sys, time\n"
        f"if not pathlib.Path({str(setting)!r}).exists(): sys.exit(78)\n"
        f"pathlib.Path({str(served)!r}).write_text('up')\n"
        "time.sleep(1); sys.exit(5)\n"
    )
    other = (
        "import pathlib, time\n"
        "time.sleep(1)\n"
        f"pathlib.Path({str(setting)!r}).write_text('x')\n"
        "time.sleep(60)\n"
    )
    code = worker.supervise(
        [
            [sys.executable, "-c", program, "-m", "pkg.late"],
            [sys.executable, "-c", other],
        ],
        {},
        poll_interval=0.05,
        grace=5.0,
        unconfigured_retry_s=0.2,
    )
    assert code == 5
    assert served.read_text() == "up"


@pytest.mark.unit
def test_a_unit_with_no_configured_worker_ends_with_the_configuration_code() -> None:
    code = worker.supervise(
        [_UNCONFIGURED, _UNCONFIGURED],
        {},
        poll_interval=0.05,
        grace=5.0,
        unconfigured_retry_s=600.0,
    )
    assert code == 78


@pytest.mark.unit
def test_the_contract_declares_how_often_an_unconfigured_worker_is_tried_again() -> (
    None
):
    assert float(worker.worker_settings()["unconfigured_retry_s"]) > 0


@pytest.mark.unit
def test_the_item_owner_worker_with_no_setting_exits_with_the_configuration_code(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from omnimarket.handlers.overlay_store.overlay_errors import (
        NodeOverlayNotFoundError,
    )
    from omnimarket.nodes.node_item_owner_dispatch_effect import (
        runtime_item_owner_worker as item_owner,
    )

    def absent() -> object:
        raise NodeOverlayNotFoundError("node_item_owner_dispatch_effect: no record")

    monkeypatch.setattr(item_owner, "load_overlay", absent)
    args = ["worker", "--target-host", "x", "--namespace", "d", "--omni-home", "/o"]
    assert item_owner.main(args) == worker.EXIT_UNCONFIGURED
    assert "node_item_owner_dispatch_effect: no record" in capsys.readouterr().err
