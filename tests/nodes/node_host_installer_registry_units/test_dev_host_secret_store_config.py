# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The dev host installer renders the secret_store block and the workspace config root (OMN-26464).

On the dev host the tenant key mint reads the ``secret_store`` block of ``~/.onex/config.yaml`` and the
tenant commands read ``config/lab/ci_bus_lanes.yaml`` under a workspace config root. Nothing declared wrote
either, so both were absent. The render below feeds ``onex bootstrap apply`` (which writes the whole
document it is piped, so the existing blocks must ride along) and the doctor fails when either is absent.
The controls: a config that carries both passes the doctor, and a render never holds a credential value.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_dev_host_config import (
    doctor_dev_host_config,
    render_dev_host_config,
    workspace_root_binding,
)

pytestmark = pytest.mark.unit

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
EXISTING = (
    "lanes:\n  dev:\n    sasl_username: dev-user\ngateway:\n  address: http://gw:1\n"
)


def _config_root(tmp_path: Path) -> Path:
    lanes = tmp_path / "cfg" / "config" / "lab"
    lanes.mkdir(parents=True)
    (lanes / "ci_bus_lanes.yaml").write_text("lanes: {}\n", encoding="utf-8")
    return tmp_path / "cfg"


def test_doctor_fails_when_secret_store_and_config_root_are_absent(
    tmp_path: Path,
) -> None:
    findings = doctor_dev_host_config(yaml.safe_load(EXISTING), tmp_path / "none")
    assert any("secret_store" in f for f in findings)
    assert any("ci_bus_lanes.yaml" in f for f in findings)


def test_render_keeps_existing_blocks_and_adds_both(tmp_path: Path) -> None:
    root = _config_root(tmp_path)
    text = render_dev_host_config(EXISTING, STORE, root)
    rendered = yaml.safe_load(text)
    assert rendered["lanes"]["dev"]["sasl_username"] == "dev-user"
    assert rendered["gateway"]["address"] == "http://gw:1"
    assert rendered["secret_store"]["environment"] == "dev"
    assert workspace_root_binding(root) == f"ONEX_WORKSPACE_CONFIG_ROOT={root}"
    assert doctor_dev_host_config(rendered, root) == []


def test_binding_refuses_a_root_without_the_lane_declaration(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"ci_bus_lanes\.yaml"):
        workspace_root_binding(tmp_path)


def test_render_refuses_a_non_dev_environment_and_a_credential_value(
    tmp_path: Path,
) -> None:
    root = _config_root(tmp_path)
    with pytest.raises(ValueError, match="dev"):
        render_dev_host_config(EXISTING, {**STORE, "environment": "prod"}, root)
    with pytest.raises(ValueError, match="client_secret"):
        render_dev_host_config(EXISTING, {**STORE, "client_secret": "x"}, root)
