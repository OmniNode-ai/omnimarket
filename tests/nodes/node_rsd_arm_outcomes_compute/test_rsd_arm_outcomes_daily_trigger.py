# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A declared daily trigger runs node_rsd_arm_outcomes_compute and keeps its baseline and per-arm lines (OMN-28005).

The trigger is a systemd unit of node_host_installer_registry_units whose module is this node's tick. The tick reads the
ledger rows from the start of the comparison window and writes the report's printed lines to the path the node contract
declares. The bus read is replaced here by rows of a fixed ledger; the report and its handler are the real ones.
"""

from __future__ import annotations

import importlib
import io
import json
import shlex
import sys
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.model_node_trigger import ModelRuntimeDispatchTriggers
from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from omnimarket.nodes.node_rsd_arm_outcomes_compute import runtime_rsd_arm_outcomes
from omnimarket.nodes.node_rsd_arm_outcomes_compute.adapters.readers import (
    load_rsd_arm_outcomes_config,
)
from tests.nodes.node_host_installer_registry_units import (
    test_registry_units_systemd as base,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _fixture_ledgers_hold_no_full_days(monkeypatch: pytest.MonkeyPatch) -> None:
    """These fixture ledgers are a few rows; the history floor has its own tests (test_rsd_arm_outcomes_history_floor)."""
    from omnimarket.nodes.node_rsd_arm_outcomes_compute import (
        runtime_rsd_arm_outcomes as runtime,
    )

    load = runtime.load_rsd_arm_outcomes_config
    monkeypatch.setattr(
        runtime,
        "load_rsd_arm_outcomes_config",
        lambda path: load(path).model_copy(update={"history_min_rows_per_day": 0}),
    )


NODE = "node_rsd_arm_outcomes_compute"
UNIT = "rsd-arm-outcomes-systemd"
TICK = f"omnimarket.nodes.{NODE}.runtime_rsd_arm_outcomes_tick"
CONTRACT = runtime_rsd_arm_outcomes.CONTRACT_PATH

_BUS_ROW = (
    "2026-12-21T10:00:00Z | CLAIM | lane=after | principal=p | ticket=OMN-30005 | actor=claude:sonnet:lane "
    "| model=m | arm=control | repo=omnimarket | worktree=none | est ~1 lane-hours; displaces nothing; (OMN-30005) | work"
)


def _tick() -> Any:
    return importlib.import_module(TICK)


def _contract() -> dict[str, Any]:
    loaded = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _fake_loader(calls: list[list[str]], code: int = 0) -> Any:
    def loader(argv: Sequence[str]) -> int:
        calls.append(list(argv))
        if code == 0:
            print(_BUS_ROW)
        return code

    return loader


def _accepting_stand_in(tmp_path: Path) -> dict[str, str]:
    """The whole environment of a run: an append command that accepts under the id it was asked with, and a host name."""
    script = tmp_path / "accepting_append.py"
    script.write_text(
        "import json, sys\n"
        "sys.stdin.read()\n"
        "asked = sys.argv[sys.argv.index('--request-id') + 1]\n"
        "print(json.dumps({'request_id': asked, 'status': 'accepted', 'exit_code': 0,\n"
        "    'message': 'appended', 'ledger_lines': [], 'ledger_host': 'a-ledger-host',\n"
        "    'duration_ms': 1}))\n",
        encoding="utf-8",
    )
    return {
        "ONEX_LEDGER_BUS_APPEND_COMMAND": shlex.join([sys.executable, str(script)]),
        "ONEX_LEDGER_HOST_NAME": "a-host",
    }


def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    calls: list[list[str]],
    loader_code: int = 0,
) -> tuple[int, str]:
    monkeypatch.setattr(
        runtime_rsd_arm_outcomes,
        "rows_loader_main",
        _fake_loader(calls, loader_code),
    )
    out = io.StringIO()
    code = _tick().main(
        [
            "--omni-home",
            str(tmp_path / "omni"),
            "--state-dir",
            str(tmp_path / "state"),
        ],
        stdout=out,
        environ=_accepting_stand_in(tmp_path),
    )
    return code, out.getvalue()


def test_the_contract_declares_a_daily_host_unit_that_runs_its_tick() -> None:
    dispatch = _contract()["runtime_dispatch"]
    trigger = ModelRuntimeDispatchTriggers.model_validate(dispatch).host_unit
    assert trigger is not None
    assert trigger.unit == UNIT
    units = load_units()
    assert trigger.runs_node(units, NODE)
    unit = units[UNIT]
    assert unit["module"] == TICK
    assert unit["platform"] == "systemd"
    assert unit["schedule"]["start_interval"] == 86400
    assert unit["probe_argv"] == ["--probe"]


def test_the_contract_no_longer_says_it_never_runs_on_a_timer() -> None:
    assert "never runs on a timer" not in CONTRACT.read_text(encoding="utf-8")


def test_the_installer_renders_a_daily_timer_that_runs_the_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        f"{base.HANDLER}.interpreter_present", lambda path: path == base.LINUX_PYTHON
    )
    monkeypatch.setattr(
        "shutil.which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )
    unit = load_units()[UNIT]
    checkout = tmp_path / "branch"
    base.make_checkout(checkout)
    (checkout / unit["entry_file"]).parent.mkdir(parents=True, exist_ok=True)
    (checkout / unit["entry_file"]).write_text("print('tick')\n", encoding="utf-8")
    base._git(["git", "-C", str(checkout), "add", "-A"], check=True)
    base._git(
        [
            *("git", "-C", str(checkout), "-c", "user.name=t"),
            *("-c", "user.email=t@e.com", "commit", "-q", "-m", "y"),
        ],
        check=True,
    )
    result = HandlerRegistryUnits(base.Recorder()).handle(
        base.request(
            tmp_path,
            unit=UNIT,
            mode="dry-run",
            project_path=str(checkout),
            workspace_config_root=str(tmp_path / "config"),
            path_overrides={},
        )
    )
    assert result.status == "success", result.stderr
    assert "OnUnitActiveSec=86400" in result.rendered
    assert f'"-m" "{TICK}"' in result.rendered
    assert f'"ONEX_WORKSPACE_CONFIG_ROOT={tmp_path}/config"' in result.rendered


def test_a_run_reads_the_comparison_window_and_keeps_the_baseline_and_arm_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []
    code, printed = _run(tmp_path, monkeypatch, calls)
    assert code == 0

    config = load_rsd_arm_outcomes_config(CONTRACT)
    since = config.adoption_at - timedelta(
        days=config.baseline_days + config.history_margin_days
    )
    assert calls[0][calls[0].index("--since") + 1] == since.strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )

    relpath = _contract()["scheduled_report"]["report_relpath"]
    kept = (tmp_path / "omni" / relpath).read_text(encoding="utf-8")
    assert kept == printed
    lines = kept.splitlines()
    assert lines[0].startswith("rsd_arm_outcomes now ")
    for arm in ("baseline", "rsd", "control"):
        assert any(arm in line for line in lines[1:]), arm
    record = json.loads((tmp_path / "state" / "last-run.json").read_text("utf-8"))
    assert record["exit_code"] == 0
    assert record["report"] == str(tmp_path / "omni" / relpath)


def test_an_unreadable_ledger_fails_the_run_and_keeps_the_last_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "omni"
    relpath = _contract()["scheduled_report"]["report_relpath"]
    (root / relpath).parent.mkdir(parents=True)
    (root / relpath).write_text("the last report\n", encoding="utf-8")
    code, _ = _run(tmp_path, monkeypatch, [], loader_code=69)
    assert code == 2
    assert (root / relpath).read_text(encoding="utf-8") == "the last report\n"
    record = json.loads((tmp_path / "state" / "last-run.json").read_text("utf-8"))
    assert record["exit_code"] == 2
    assert record["report"] is None


def test_the_probe_reads_and_writes_nothing(tmp_path: Path) -> None:
    out = io.StringIO()
    code = _tick().main(
        [
            "--omni-home",
            str(tmp_path / "omni"),
            "--state-dir",
            str(tmp_path / "state"),
            "--probe",
        ],
        stdout=out,
    )
    assert code == 0
    assert json.loads(out.getvalue()) == {"status": "probe_ok"}
    assert not (tmp_path / "state").exists()
    assert not (tmp_path / "omni").exists()
