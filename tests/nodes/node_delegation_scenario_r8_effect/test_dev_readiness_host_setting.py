# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""R8 reads its dev readiness host from a declared overlay setting, not a bare environment variable (OMN-27653)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from omnimarket.handlers import delegation_readiness_scenario
from omnimarket.handlers.delegation_scenario_settings import (
    fill_overlay_settings,
    load_settings_overlay,
)
from omnimarket.nodes.node_delegation_scenario_r8_effect.handlers.handler_scenario_r8 import (
    CONTRACT_PATH,
    load_runtime,
)


def _filled(home: Path) -> dict[str, str]:
    runtime = load_runtime()
    return fill_overlay_settings(
        {"OMNI_HOME": str(home)},
        runtime.settings_overlay_relpath,
        node_dir=CONTRACT_PATH.parent,
        home=home,
    )


@pytest.mark.unit
def test_run_with_the_variable_unset_and_the_overlay_naming_a_host_reaches_the_readiness_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    readiness = load_runtime().dev_readiness
    assert readiness is not None
    (tmp_path / ".omnibase").mkdir()
    (tmp_path / ".omnibase" / ".env").write_text(f"{readiness.host_env}=hostx\n")
    monkeypatch.delenv(readiness.host_env, raising=False)
    table = SimpleNamespace(
        hosts=[SimpleNamespace(name="hostx", target="127.0.0.1", fallback_targets=())]
    )
    monkeypatch.setattr(
        delegation_readiness_scenario, "resolve_lab_hosts_table", lambda _env: table
    )
    urls: list[str] = []

    def probe(url: str, timeout: float) -> bool:
        urls.append(url)
        return True

    monkeypatch.setattr(delegation_readiness_scenario, "_probe_ready", probe)

    # The port comes from the unit's own environment (OMN-27963); this test is about the host setting.
    environment = {**_filled(tmp_path), readiness.port_env: "18085"}

    assert delegation_readiness_scenario.wait_for_dev_readiness(readiness, environment)
    assert urls == ["http://127.0.0.1:18085/ready"]


@pytest.mark.unit
def test_run_with_neither_the_variable_nor_the_overlay_value_refuses_naming_the_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    readiness = load_runtime().dev_readiness
    assert readiness is not None
    monkeypatch.delenv(readiness.host_env, raising=False)

    environment = {**_filled(tmp_path), readiness.port_env: "18085"}

    with pytest.raises(RuntimeError, match=f"set {readiness.host_env}$"):
        delegation_readiness_scenario.wait_for_dev_readiness(readiness, environment)


@pytest.mark.unit
def test_the_contract_readiness_host_variable_is_declared_in_the_overlay() -> None:
    readiness = load_runtime().dev_readiness
    assert readiness is not None
    overlay = load_settings_overlay(
        CONTRACT_PATH.parent / str(load_runtime().settings_overlay_relpath)
    )
    assert readiness.host_env in {s.env for s in overlay.settings}
