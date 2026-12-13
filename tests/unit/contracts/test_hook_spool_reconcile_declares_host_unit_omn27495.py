# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hook spool reconcile declares the host unit that runs it, and its main runs as that unit's tick (OMN-27495).

The node subscribes to no topic and its contract named no trigger, so the repository's trigger declaration check judged it one
nothing runs. ``runtime_dispatch.host_unit`` names the unit of the host installer registry whose timer runs its tick module, and
the unit renders ``python -m <module> --omni-home <root> --state-dir <dir>`` with no verb.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.model_node_trigger import ModelRuntimeDispatchTriggers
from omnimarket.nodes.node_hook_spool_reconcile_effect.runtime_hook_spool_reconcile import (
    main,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)
from omnimarket.nodes.node_trigger_declaration_check_effect.handlers.handler_trigger_declaration_check import (
    HandlerTriggerDeclarationCheck,
)
from omnimarket.nodes.node_trigger_declaration_check_effect.models.model_trigger_declaration_check import (
    ModelTriggerCheckRequest,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
NODE = "node_hook_spool_reconcile_effect"
UNIT = "hook-spool-reconcile-systemd"
MODULE = (
    "omnimarket.nodes.node_hook_spool_reconcile_effect.runtime_hook_spool_reconcile"
)
ENTRY = "src/omnimarket/nodes/node_hook_spool_reconcile_effect/runtime_hook_spool_reconcile.py"
OVERLAY_EXAMPLE = (
    ROOT
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_hook_spool_reconcile_effect"
    / "overlay.example.yaml"
)


def _contract(node: str) -> dict[str, Any]:
    path = ROOT / "src" / "omnimarket" / "nodes" / node / "contract.yaml"
    with path.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def test_the_host_unit_timer_runs_the_node() -> None:
    host_unit = ModelRuntimeDispatchTriggers.model_validate(
        _contract(NODE)["runtime_dispatch"]
    ).host_unit
    assert host_unit is not None, f"{NODE} declares no runtime_dispatch.host_unit"
    assert host_unit.unit == UNIT
    units = load_units()
    assert host_unit.runs_node(units, NODE)
    declared = dict(units[UNIT])
    assert declared["platform"] == "systemd"
    assert dict(declared["schedule"])["start_interval"] == 900
    assert dict(declared["schedule"])["run_timeout_s"] == 150
    assert dict(declared["schedule"])["run_at_load"] is True
    assert (
        declared["evidence_file"]
        == ".local/state/omni/hook-spool-reconcile/last-run.json"
    )
    assert declared["state_directory"] == ".onex_state/hook-spool-reconcile"
    assert (ROOT / str(declared["entry_file"])).is_file()
    env_keys = list(declared.get("environment", {}))
    credential_keys = [
        k
        for k in env_keys
        if "credential" in k.lower()
        or "secret" in k.lower()
        or "password" in k.lower()
        or "token" in k.lower()
    ]
    assert credential_keys == [], (
        f"Unit declares credential-named environment keys: {credential_keys}"
    )
    assert declared.get("probe_argv") is None
    assert declared["environment"]["OMNIBASE_PATH"] == "{registry_root}"
    assert (
        declared["environment"]["ONEX_WORKSPACE_CONFIG_ROOT"]
        == "{workspace_config_root}"
    )


def test_the_trigger_declaration_check_finds_no_missing_trigger() -> None:
    result = HandlerTriggerDeclarationCheck().handle(
        ModelTriggerCheckRequest(
            root=str(ROOT),
            contracts=(f"src/omnimarket/nodes/{NODE}/contract.yaml",),
        )
    )
    assert result.findings == ()
    assert result.needing_trigger == 1


def test_the_unit_tick_writes_the_heartbeat_and_the_probe_writes_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    overlay_root = tmp_path / "settings_root"
    node_overlay_dir = overlay_root / NODE
    node_overlay_dir.mkdir(parents=True)
    overlay_dest = node_overlay_dir / "overlay.yaml"
    shutil.copy2(OVERLAY_EXAMPLE, overlay_dest)

    spool_dir = tmp_path / "spool"
    spool_dir.mkdir()
    drainer_status = spool_dir / "hook_emit_drainer_status.json"
    drainer_status.write_text(json.dumps({"refused_event_types": []}), encoding="utf-8")
    loss_log = spool_dir / "hook_emit_journal_losses.jsonl"
    loss_log.write_text("", encoding="utf-8")

    monkeypatch.setenv("EXAMPLE_STATE_HOME", str(spool_dir))
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(overlay_root))
    monkeypatch.delenv("ONEX_SETTINGS_STORE_KIND", raising=False)

    state_dir = tmp_path / "state"
    state_dir.mkdir()
    exit_code = main(["--omni-home", str(tmp_path), "--state-dir", str(state_dir)])
    assert exit_code == 0
    last_run = state_dir / "last-run.json"
    assert last_run.is_file()
    payload = json.loads(last_run.read_text(encoding="utf-8"))
    assert payload["exit_code"] == 0
    assert "ran_at" in payload
    assert "result" in payload

    probe_state_dir = tmp_path / "probe-state"
    probe_state_dir.mkdir()
    probe_exit = main(
        ["probe", "--omni-home", str(tmp_path), "--state-dir", str(probe_state_dir)]
    )
    assert probe_exit == 0
    assert not (probe_state_dir / "last-run.json").is_file()
