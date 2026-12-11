# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_registry_units: the dev host unit applies the secret_store block and binds the workspace root (OMN-26464).

On the dev host the tenant key mint reads the ``secret_store`` block of ``~/.onex/config.yaml`` and the tenant commands
read ``config/lab/ci_bus_lanes.yaml`` under ``$ONEX_WORKSPACE_CONFIG_ROOT``. Nothing declared wrote either. The
``dev-host-config`` unit renders the block from a node overlay (references only), pipes the whole document through
``onex bootstrap apply`` and carries the workspace root as its own environment entry: an environment variable, never a
``config.yaml`` key. The controls: an install on a non-dev store or a root without the lane declaration applies nothing,
and a status read passes once both are in place.
"""

from __future__ import annotations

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

pytestmark = pytest.mark.unit

UNIT = "dev-host-config"
OVERLAY_NODE = "node_dev_signed_in_read_effect"
STORE = {
    "provider": "infisical",
    "address": "http://store.example.test:8880",
    "project_id": "872e00f4-1279-49a4-8e16-a2bd961f4996",
    "environment": "dev",
    "plain_http_hosts": ["store.example.test"],
    "client_id_ref": "INFISICAL_CLIENT_ID",
    "client_secret_ref": "INFISICAL_CLIENT_SECRET",
    "identity_file": ".omnibase/.env",
}
EXISTING = "lanes:\n  dev:\n    sasl_username: dev-user\n"


class Applier:
    """Records every ``onex bootstrap apply`` call: the argv and the document piped to it."""

    def __init__(self, code: int = 0) -> None:
        self.code = code
        self.calls: list[tuple[list[str], str]] = []

    def __call__(self, argv: list[str], text: str) -> subprocess.CompletedProcess[str]:
        self.calls.append((argv, text))
        return subprocess.CompletedProcess(argv, self.code, "", "")


def _setup(tmp_path: Path, store: dict[str, Any] | None = None) -> dict[str, Path]:
    skill_roots = tmp_path / "roots" / "skill-overlays"
    (skill_roots / OVERLAY_NODE).mkdir(parents=True)
    (skill_roots / OVERLAY_NODE / "overlay.yaml").write_text(
        yaml.safe_dump({"secret_store": STORE if store is None else store}),
        encoding="utf-8",
    )
    root = tmp_path / "config-root"
    (root / "config" / "lab").mkdir(parents=True)
    (root / "config" / "lab" / "ci_bus_lanes.yaml").write_text(
        "lanes: {}\n", encoding="utf-8"
    )
    home = tmp_path / "home"
    (home / ".onex").mkdir(parents=True)
    (home / ".onex" / "config.yaml").write_text(EXISTING, encoding="utf-8")
    return {"skill_roots": skill_roots, "root": root, "home": home}


def _request(paths: dict[str, Path], **kw: Any) -> ModelRegistryUnitsRequest:
    fields: dict[str, Any] = {
        "unit": UNIT,
        "home": str(paths["home"]),
        "registry_root": str(paths["home"] / "omni"),
        "workspace_config_root": str(paths["root"]),
        "host_name": "h201",
        "path_overrides": {"ONEX_SKILL_OVERLAY_ROOTS": str(paths["skill_roots"])},
    }
    fields.update(kw)
    return ModelRegistryUnitsRequest(**fields)


def _handler(applier: Applier) -> HandlerRegistryUnits:
    return HandlerRegistryUnits(
        lambda argv: subprocess.CompletedProcess(argv, 0, "", ""), apply=applier
    )


def test_the_unit_gives_the_workspace_root_its_own_environment_entry() -> None:
    unit = load_units()[UNIT]
    assert unit["kind"] == "dev_host_config"
    assert (
        unit["environment"]["ONEX_WORKSPACE_CONFIG_ROOT"] == "{workspace_config_root}"
    )
    assert "ONEX_SKILL_OVERLAY_ROOTS" in unit["environment_path_overrides"]
    assert unit["overlay_node"] == OVERLAY_NODE
    assert unit["apply_argv"] == ["onex", "bootstrap", "apply"]


def test_dry_run_renders_and_applies_nothing(tmp_path: Path) -> None:
    paths = _setup(tmp_path)
    applier = Applier()
    result = _handler(applier).handle(_request(paths, mode="dry-run"))
    assert result.exit_code == 0, result.stderr
    assert applier.calls == []
    assert "secret_store" in result.rendered
    # the rest of config.yaml may hold a credential value, so the dry run shows the block and the binding only
    assert "dev-user" not in result.rendered
    assert f"ONEX_WORKSPACE_CONFIG_ROOT={paths['root']}" in result.rendered
    assert (paths["home"] / ".onex" / "config.yaml").read_text() == EXISTING


def test_install_pipes_the_whole_document_to_bootstrap_apply(tmp_path: Path) -> None:
    paths = _setup(tmp_path)
    applier = Applier()
    result = _handler(applier).handle(_request(paths, mode="install"))
    assert result.exit_code == 0, result.stderr
    argv, text = applier.calls[0]
    assert argv == ["onex", "bootstrap", "apply"]
    document = yaml.safe_load(text)
    assert document["lanes"]["dev"]["sasl_username"] == "dev-user"
    assert document["secret_store"]["environment"] == "dev"
    assert "ONEX_WORKSPACE_CONFIG_ROOT" not in text
    binding = paths["home"] / ".onex" / "workspace.env"
    # the tenant commands also need the overlay roots and the workspace root the unit's environment declares
    assert binding.read_text().splitlines() == [
        f"ONEX_WORKSPACE_CONFIG_ROOT={paths['root']}",
        f"ONEX_SKILL_OVERLAY_ROOTS={paths['skill_roots']}",
        f"OMNIBASE_PATH={paths['home'] / 'omni'}",
    ]


@pytest.mark.parametrize(
    "store",
    [{**STORE, "environment": "prod"}, {**STORE, "client_secret": "x"}],
    ids=["non-dev-environment", "credential-value"],
)
def test_install_refuses_a_bad_store_and_applies_nothing(
    tmp_path: Path, store: dict[str, Any]
) -> None:
    paths = _setup(tmp_path, store)
    applier = Applier()
    result = _handler(applier).handle(_request(paths, mode="install"))
    assert result.exit_code == 1
    assert applier.calls == []
    assert not (paths["home"] / ".onex" / "workspace.env").exists()


def test_install_refuses_a_root_without_the_lane_declaration(tmp_path: Path) -> None:
    paths = _setup(tmp_path)
    (paths["root"] / "config" / "lab" / "ci_bus_lanes.yaml").unlink()
    applier = Applier()
    result = _handler(applier).handle(_request(paths, mode="install"))
    assert result.exit_code == 1
    assert "ci_bus_lanes.yaml" in result.stderr
    assert applier.calls == []


def test_a_failed_apply_is_a_failed_install(tmp_path: Path) -> None:
    paths = _setup(tmp_path)
    result = _handler(Applier(code=3)).handle(_request(paths, mode="install"))
    assert result.exit_code == 3
    assert not (paths["home"] / ".onex" / "workspace.env").exists()


def test_status_fails_before_the_install_and_passes_after(tmp_path: Path) -> None:
    paths = _setup(tmp_path)
    handler = _handler(Applier())
    before = handler.handle(_request(paths, mode="status"))
    assert before.exit_code == 1
    assert "no secret_store block" in before.stderr
    config = paths["home"] / ".onex" / "config.yaml"
    config.write_text(
        yaml.safe_dump({**yaml.safe_load(EXISTING), "secret_store": STORE}),
        encoding="utf-8",
    )
    binding = paths["home"] / ".onex" / "workspace.env"
    binding.write_text(
        f"ONEX_WORKSPACE_CONFIG_ROOT={paths['root']}\n", encoding="utf-8"
    )
    partial = handler.handle(_request(paths, mode="status"))
    assert partial.exit_code == 1
    assert "OMNIBASE_PATH" in partial.stderr
    binding.write_text(
        f"ONEX_WORKSPACE_CONFIG_ROOT={paths['root']}\n"
        f"OMNIBASE_PATH={paths['home'] / 'omni'}\n"
        f"ONEX_SKILL_OVERLAY_ROOTS={paths['skill_roots']}\n",
        encoding="utf-8",
    )
    after = handler.handle(_request(paths, mode="status"))
    assert after.exit_code == 0, after.stderr


def test_uninstall_is_refused_and_removes_nothing(tmp_path: Path) -> None:
    paths = _setup(tmp_path)
    result = _handler(Applier()).handle(_request(paths, mode="uninstall"))
    assert result.exit_code == 1
    assert (paths["home"] / ".onex" / "config.yaml").read_text() == EXISTING


# The daily cold store launchd unit of the operator Mac (node_host_installer_registry_units).
COLD_UNIT = "host-retention-cold-store-launchd"
COLD_MODULE = (
    "omnimarket.nodes.node_host_retention_effect.runtime_host_retention_cold_store_tick"
)
COLD_ENTRY = "src/omnimarket/nodes/node_host_retention_effect/runtime_host_retention_cold_store_tick.py"


def test_the_unit_runs_the_cold_store_tick_once_a_day_with_no_move_flag() -> None:
    unit = load_units()[COLD_UNIT]
    assert unit["platform"] == "launchd"
    assert unit["module"] == COLD_MODULE
    assert unit["entry_file"] == COLD_ENTRY
    assert (Path(__file__).parents[3] / COLD_ENTRY).is_file()
    assert unit["schedule"]["start_interval"] == 86400
    assert unit["schedule"]["run_at_load"] is False
    # Dry run until the operator names the drive is the overlay's unset archive_target; the unit carries no flag that moves files.
    assert "args" not in unit
    assert "dry_run" not in str(unit).lower()
    assert unit["environment_inputs"] == {"ONEX_HOST_NAME": "ledger_host_name"}


def test_the_unit_does_not_share_a_label_or_state_with_the_uv_cache_unit() -> None:
    units = load_units()
    cold, uv = units[COLD_UNIT], units["host-retention-uv-cache-launchd"]
    assert cold["label"] != uv["label"]
    assert cold["state_directory"] != uv["state_directory"]
    assert cold["evidence_file"] != uv["evidence_file"]
