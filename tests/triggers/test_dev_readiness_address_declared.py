# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The R8 and R9 dev readiness address is declared, never typed (OMN-27963 AC5).

Each scenario contract names the variables that carry the dev host and the dev port and types no port of its own. The
host install declaration persists both in the unit, and a scheduled tick with either one missing exits 65 naming it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from omnimarket.handlers import delegation_readiness_scenario
from omnimarket.models.overlay_keys.model_overlay_documents import (
    ModelLabHostRow,
    ModelLabHostsTable,
)
from omnimarket.nodes.node_delegation_scenario_r8_effect import runtime_scenario_r8_tick
from omnimarket.nodes.node_delegation_scenario_r9_effect import runtime_scenario_r9_tick
from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from tests.nodes.conftest import installer_default_overlays_root
from tests.nodes.node_host_installer_registry_units import (
    test_registry_units_systemd as base,
)
from tests.nodes.node_host_installer_registry_units.test_scenario_r3_r5_r8_units import (
    UNITS,
    _checkout,
)

pytestmark = pytest.mark.unit

__all__ = ["installer_default_overlays_root"]

HOST_ENV = "ONEX_DEV_READINESS_HOST"
PORT_ENV = "ONEX_DEV_READINESS_PORT"
NODES = Path(__file__).resolve().parents[2] / "src" / "omnimarket" / "nodes"
TICKS = {
    "r8": runtime_scenario_r8_tick,
    "r9": runtime_scenario_r9_tick,
}
SCENARIO_UNITS = ("scenario-r8-systemd", "scenario-r9-systemd")


def _readiness(scenario: str) -> dict[str, object]:
    path = NODES / f"node_delegation_scenario_{scenario}_effect" / "contract.yaml"
    block = yaml.safe_load(path.read_text(encoding="utf-8"))["runtime"]["dev_readiness"]
    assert isinstance(block, dict)
    return block


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (HOST_ENV, PORT_ENV, "ONEX_BUS_EMIT_COMMAND"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ONEX_LEDGER_BUS_APPEND_COMMAND", "test-append")
    monkeypatch.setattr(runtime_scenario_r8_tick, "r8_settings_store", lambda: None)


@pytest.mark.parametrize("scenario", sorted(TICKS))
def test_the_contract_types_no_port_and_names_both_variables(scenario: str) -> None:
    block = _readiness(scenario)
    assert "port" not in block
    assert block["host_env"] == HOST_ENV
    assert block["port_env"] == PORT_ENV


@pytest.mark.parametrize("scenario", sorted(TICKS))
@pytest.mark.parametrize(
    ("present", "missing"),
    [
        ({PORT_ENV: "9999"}, (HOST_ENV,)),
        ({HOST_ENV: "dev"}, (PORT_ENV,)),
        ({}, (HOST_ENV, PORT_ENV)),
    ],
)
def test_a_tick_missing_either_value_is_refused_and_names_it(
    scenario: str,
    present: dict[str, str],
    missing: tuple[str, ...],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("ONEX_SKILL_OVERLAY_ROOTS", raising=False)
    for name, value in present.items():
        monkeypatch.setenv(name, value)
    state = tmp_path / "state"

    code = TICKS[scenario].main(
        ["--omni-home", str(tmp_path), "--state-dir", str(state)]
    )

    assert code == 65
    refused = json.loads((state / "last-run.json").read_text(encoding="utf-8"))
    assert refused["conclusion"] == "refused"
    stderr = capsys.readouterr().err
    for name in (HOST_ENV, PORT_ENV):
        assert (name in refused["refused"]) is (name in missing)
        assert (name in stderr) is (name in missing)


@pytest.mark.parametrize("scenario", sorted(TICKS))
@pytest.mark.parametrize("port", ["0", "65536", "http", "80/x"])
def test_a_value_that_is_no_port_is_refused_and_names_the_variable(
    scenario: str, port: str
) -> None:
    config = delegation_readiness_scenario.ModelDevReadiness.model_validate(
        _readiness(scenario)
    )
    with pytest.raises(RuntimeError, match=PORT_ENV):
        delegation_readiness_scenario.wait_for_dev_readiness(
            config, {HOST_ENV: "dev", PORT_ENV: port}
        )


@pytest.mark.parametrize("scenario", sorted(TICKS))
def test_the_wait_asks_the_declared_host_on_the_declared_port(
    scenario: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    urls: list[str] = []

    def probe(url: str, timeout: float) -> bool:
        urls.append(url)
        return True

    hosts = ModelLabHostsTable(
        hosts=(ModelLabHostRow(name="dev", target="dev.example.test"),)
    )
    monkeypatch.setattr(
        delegation_readiness_scenario, "resolve_lab_hosts_table", lambda _: hosts
    )
    monkeypatch.setattr(delegation_readiness_scenario, "_probe_ready", probe)
    config = delegation_readiness_scenario.ModelDevReadiness.model_validate(
        _readiness(scenario)
    )

    assert delegation_readiness_scenario.wait_for_dev_readiness(
        config, {HOST_ENV: "dev", PORT_ENV: "9999"}
    )
    assert urls == ["http://dev.example.test:9999/ready"]


@pytest.fixture
def linux_host(
    monkeypatch: pytest.MonkeyPatch, installer_default_overlays_root: None
) -> None:
    monkeypatch.setattr(
        f"{base.HANDLER}.interpreter_present", lambda path: path == base.LINUX_PYTHON
    )
    monkeypatch.setattr(
        "shutil.which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )


@pytest.mark.parametrize("unit", SCENARIO_UNITS)
def test_the_install_declaration_requires_both_values(unit: str) -> None:
    spec = load_units()[unit]
    for name in (HOST_ENV, PORT_ENV):
        assert name in spec["environment_inputs"]
        assert name in spec["required_environment_inputs"]


def _install(tmp_path: Path, unit: str, **inputs: str) -> object:
    spec = UNITS[unit]
    path, revision = _checkout(tmp_path, spec["entry"])
    return HandlerRegistryUnits(base.Recorder()).handle(
        base.request(
            tmp_path,
            unit=unit,
            mode="install",
            project_path=str(path),
            expected_revision=revision,
            path_overrides={},
            ledger_host_name="ledger-row",
            workspace_config_root=str(tmp_path / "config"),
            **inputs,
        )
    )


@pytest.mark.parametrize("unit", SCENARIO_UNITS)
def test_the_install_persists_the_declared_address(
    tmp_path: Path, unit: str, linux_host: None
) -> None:
    result = _install(
        tmp_path, unit, dev_readiness_host="dev-row", dev_readiness_port="9999"
    )
    assert result.status == "success", result.stderr
    service = (
        tmp_path / "home/.config/systemd/user" / f"{UNITS[unit]['label']}.service"
    ).read_text(encoding="utf-8")
    assert f'"{HOST_ENV}=dev-row"' in service
    assert f'"{PORT_ENV}=9999"' in service


@pytest.mark.parametrize("unit", SCENARIO_UNITS)
def test_an_install_without_the_port_is_refused_and_names_it(
    tmp_path: Path, unit: str, linux_host: None
) -> None:
    result = _install(tmp_path, unit, dev_readiness_host="dev-row")
    assert result.status == "failure"
    assert PORT_ENV in result.stderr
