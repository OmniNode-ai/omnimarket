# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_registry_units: the landing state mirror is a declared 60-second launchd unit (OMN-27594).

The unit pulls the lab landing controller's state to the readers' path. The lab copy is a required input of the
install, never a value in the contract, so the repository names no host.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from tests.nodes.node_host_installer_registry_units.test_registry_units import (
    BREW_PYTHON,
    Recorder,
    make_checkout,
    plist_of,
    request,
)

pytestmark = pytest.mark.unit

UNIT = "landing-state-mirror"
MODULE = "omnimarket.nodes.node_host_installer_landing_state_mirror_effect.runtime_landing_state_mirror"
ENTRY = "src/omnimarket/nodes/node_host_installer_landing_state_mirror_effect/runtime_landing_state_mirror.py"
SOURCE = "lab-host:.local/state/omni/landing"


@pytest.fixture
def canonical(tmp_path: Path) -> Path:
    path = tmp_path / "omni" / "omnimarket"
    make_checkout(path)
    return path


@pytest.fixture(autouse=True)
def brew_python(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units.interpreter_present",
        lambda path: path == BREW_PYTHON,
    )
    monkeypatch.setattr(
        shutil, "which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )


def test_the_unit_is_declared_every_minute_on_launchd_and_runs_the_mirror_module() -> (
    None
):
    unit = load_units()[UNIT]
    assert unit["platform"] == "launchd"
    assert unit["schedule"]["start_interval"] == 60
    assert unit["module"] == MODULE
    assert unit["entry_file"] == ENTRY
    assert unit["run_timeout_s"] < 600
    assert unit["required_environment_inputs"] == ["ONEX_LANDING_STATE_SOURCE"]


def test_the_contract_names_no_lab_copy() -> None:
    unit = load_units()[UNIT]
    assert "ONEX_LANDING_STATE_SOURCE" not in unit.get("environment", {})
    assert unit["environment_inputs"] == {
        "ONEX_LANDING_STATE_SOURCE": "landing_state_source"
    }


@pytest.mark.usefixtures("canonical")
def test_install_persists_the_declared_lab_copy_in_the_agent(tmp_path: Path) -> None:
    branch = tmp_path / "branch"
    revision = make_checkout(branch, entry=ENTRY)
    result = HandlerRegistryUnits(Recorder()).handle(
        request(
            tmp_path,
            unit=UNIT,
            mode="install",
            project_path=str(branch),
            expected_revision=revision,
            landing_state_source=SOURCE,
        )
    )
    assert result.status == "success", result.stderr
    plist = plist_of(result.rendered)
    assert plist["Label"] == "ai.omninode.landing-state-mirror"
    assert plist["StartInterval"] == 60
    args = plist["ProgramArguments"]
    assert args[args.index("-m") + 1] == MODULE
    assert plist["EnvironmentVariables"]["ONEX_LANDING_STATE_SOURCE"] == SOURCE


@pytest.mark.usefixtures("canonical")
def test_an_install_with_no_lab_copy_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ONEX_LANDING_STATE_SOURCE", raising=False)
    branch = tmp_path / "branch"
    revision = make_checkout(branch, entry=ENTRY)
    result = HandlerRegistryUnits(Recorder()).handle(
        request(
            tmp_path,
            unit=UNIT,
            mode="install",
            project_path=str(branch),
            expected_revision=revision,
            landing_state_source="",
        )
    )
    assert result.status != "success"
    assert "ONEX_LANDING_STATE_SOURCE" in (result.stderr or "")


def test_a_malformed_lab_copy_is_refused_by_the_request() -> None:
    with pytest.raises(ValueError, match="landing_state_source"):
        request(Path("/nonexistent"), unit=UNIT, landing_state_source="no colon here")
