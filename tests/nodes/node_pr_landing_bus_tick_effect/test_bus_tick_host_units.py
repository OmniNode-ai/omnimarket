"""The landing bus tick has its two host timers: a pass on every host and one producer of the request (OMN-27144).

omnimarket#7574 shipped the node's pass and its ``--request`` mode with no unit that ever runs either, so the request topic
had no producer and no host served a tick. The host installer registry declares both units: the pass runs on each
capable host and the request unit publishes one request per interval. The installer renders every unit as
``python -m <module> --omni-home <root> --state-dir <dir>`` and has no per-unit extra argument, so the producer is its own
module whose main asks for one tick. Each control feeds the check the wrong document and expects the failure.
"""

from __future__ import annotations

import copy
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from omnimarket.nodes.node_host_installer_registry_units.models.model_registry_units import (
    ModelRegistryUnitsRequest,
)
from omnimarket.nodes.node_pr_landing_bus_tick_effect import (
    runtime_bus_tick,
    runtime_bus_tick_request,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
NODE_DIR = ROOT / "src" / "omnimarket" / "nodes" / "node_pr_landing_bus_tick_effect"
INSTALLER = (
    ROOT
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_host_installer_registry_units"
    / "contract.yaml"
)
PASS_UNIT = "landing-bus-tick-pass-systemd"
REQUEST_UNIT = "landing-bus-tick-request-systemd"
PASS_MODULE = "omnimarket.nodes.node_pr_landing_bus_tick_effect.runtime_bus_tick"
REQUEST_MODULE = (
    "omnimarket.nodes.node_pr_landing_bus_tick_effect.runtime_bus_tick_request"
)


def _units() -> dict[str, Any]:
    return yaml.safe_load(INSTALLER.read_text(encoding="utf-8"))["units"]


def unit_problems(units: dict[str, Any]) -> list[str]:
    """What is wrong with the two bus tick units in a registry document, empty when both are sound."""
    problems: list[str] = []
    for name, module in ((PASS_UNIT, PASS_MODULE), (REQUEST_UNIT, REQUEST_MODULE)):
        unit = units.get(name)
        if unit is None:
            problems.append(f"{name} is not declared")
            continue
        if unit.get("platform") != "systemd":
            problems.append(f"{name} is not a systemd unit")
        if unit.get("module") != module:
            problems.append(f"{name} runs {unit.get('module')}, not {module}")
        entry = unit.get("entry_file")
        if not entry or not (ROOT / entry).is_file():
            problems.append(f"{name} entry_file {entry} is not a file")
        schedule = unit.get("schedule") or {}
        interval = schedule.get("start_interval")
        timeout = schedule.get("run_timeout_s")
        if not isinstance(interval, int) or not isinstance(timeout, int):
            problems.append(f"{name} declares no interval and run timeout")
        elif timeout >= interval:
            problems.append(
                f"{name} run timeout {timeout} is not under its interval {interval}"
            )
    passes = (units.get(PASS_UNIT) or {}).get("schedule", {}).get("start_interval")
    asks = (units.get(REQUEST_UNIT) or {}).get("schedule", {}).get("start_interval")
    if isinstance(passes, int) and isinstance(asks, int) and passes >= asks:
        problems.append(
            f"the pass interval {passes} is not shorter than the request interval {asks}, so a request waits a whole interval"
        )
    return problems


def test_both_bus_tick_units_are_declared_and_sound() -> None:
    assert unit_problems(_units()) == []


def test_the_node_contract_names_the_pass_unit() -> None:
    contract = yaml.safe_load((NODE_DIR / "contract.yaml").read_text(encoding="utf-8"))
    assert contract["runtime_dispatch"]["host_unit"]["unit"] == PASS_UNIT


def test_control_missing_request_unit_fails_the_check() -> None:
    units = copy.deepcopy(_units())
    del units[REQUEST_UNIT]
    assert unit_problems(units) == [f"{REQUEST_UNIT} is not declared"]


def test_control_slow_pass_fails_the_check() -> None:
    units = copy.deepcopy(_units())
    units[PASS_UNIT]["schedule"]["start_interval"] = 900
    units[PASS_UNIT]["schedule"]["run_timeout_s"] = 600
    problems = unit_problems(units)
    assert len(problems) == 1
    assert "not shorter" in problems[0]


def test_the_request_module_asks_for_one_tick(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[list[str]] = []

    def fake_main(argv: list[str] | None = None) -> int:
        seen.append(list(argv or []))
        return 0

    monkeypatch.setattr(runtime_bus_tick, "main", fake_main)
    code = runtime_bus_tick_request.main(
        ["--omni-home", str(tmp_path), "--state-dir", str(tmp_path / "state")]
    )
    assert code == 0
    assert seen == [
        [
            "--request",
            "--requested-by",
            "landing-bus-tick-request-unit",
            "--omni-home",
            str(tmp_path),
            "--state-dir",
            str(tmp_path / "state"),
        ]
    ]


def test_the_request_module_probe_serves_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert runtime_bus_tick_request.main(["--probe"]) == 0
    assert "probe_ok" in capsys.readouterr().out


def _rendered(unit: str, tmp_path: Path, **overrides: str) -> str:
    request = ModelRegistryUnitsRequest(
        unit=unit,
        home=str(tmp_path),
        registry_root=str(tmp_path),
        workspace_config_root=str(tmp_path),
        plans_path=str(tmp_path),
        marketplace_root=str(tmp_path),
        runtime_ssh_host="lab-runtime",
        host_name="h201",
        ledger_host_name="h201",
        path_overrides=overrides,
    )
    handler = HandlerRegistryUnits(
        lambda argv: subprocess.CompletedProcess(argv, 0, "test-user", "")
    )
    service, timer = handler.render_systemd(
        request, load_units()[unit], tmp_path, "uv", "python"
    )
    return service + timer


def test_the_pass_unit_renders_with_the_host_name_its_overlay_reads(
    tmp_path: Path,
) -> None:
    text = _rendered(PASS_UNIT, tmp_path)
    assert '"ONEX_HOST_NAME=h201"' in text
    assert f'"python" "-m" "{PASS_MODULE}"' in text
    assert "OnUnitActiveSec=120" in text


def test_the_request_unit_renders_the_request_module_on_its_own_interval(
    tmp_path: Path,
) -> None:
    text = _rendered(REQUEST_UNIT, tmp_path)
    assert f'"python" "-m" "{REQUEST_MODULE}"' in text
    assert "OnUnitActiveSec=300" in text
