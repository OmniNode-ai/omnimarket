# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_registry_units: the delegation-check-probe unit declares the dev lane's secret resolver and login (OMN-26043).

Measured on h051 (q-fallthru-133000): the unit carried no ONEX_SECRET_RESOLVER_CONFIG_PATH and no login, so the reference
llm.openrouter.api_key resolved to nothing while the dev runtime resolves it through the resolver config it mounts plus the
lab key store. The unit now declares both; no path or secret is typed on a host.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from omnibase_infra.runtime.models.model_secret_resolver_config import (
    ModelSecretResolverConfig,
)

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from tests.nodes.node_host_installer_registry_units import (
    test_delegation_check_probe_bus_env as probe,
)
from tests.nodes.node_host_installer_registry_units import (
    test_registry_units_systemd as base,
)

REPO = Path(__file__).resolve().parents[3]
RESOLVER_VAR = "ONEX_SECRET_RESOLVER_CONFIG_PATH"
LOGIN_FILE = ".omnibase/.env"

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def linux_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        f"{base.HANDLER}.interpreter_present", lambda path: path == base.LINUX_PYTHON
    )
    monkeypatch.setattr(
        "shutil.which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )


def _declared_resolver_file() -> Path:
    template = load_units()[probe.UNIT]["environment"][RESOLVER_VAR]
    assert template.startswith("{registry_root}/omnimarket/")
    return REPO / template.removeprefix("{registry_root}/omnimarket/")


def test_the_unit_declares_the_resolver_config_and_the_store_login() -> None:
    unit = load_units()[probe.UNIT]
    assert RESOLVER_VAR in unit["environment"]
    assert "environment_file" not in unit
    assert unit["store_environment"]["identity_file"] == LOGIN_FILE
    assert RESOLVER_VAR in unit["environment_path_overrides"]


def test_the_declared_resolver_file_exists_and_maps_the_openrouter_reference_to_the_key_store() -> (
    None
):
    path = _declared_resolver_file()
    assert path.is_file(), f"{path} is not in the repository"
    config = ModelSecretResolverConfig.model_validate(
        yaml.safe_load(path.read_text(encoding="utf-8"))
    )
    by_name = {mapping.logical_name: mapping.source for mapping in config.mappings}
    source = by_name["llm.openrouter.api_key"]
    assert source.source_type == "infisical"
    assert source.source_path == "/shared/env/LAB_OPENROUTER_API_KEY"


def test_the_rendered_service_carries_the_resolver_path_and_reads_the_login_from_the_store(
    tmp_path: Path,
) -> None:
    path, revision = probe._checkout(tmp_path)
    result = HandlerRegistryUnits(base.Recorder()).handle(
        base.request(
            tmp_path,
            unit=probe.UNIT,
            mode="install",
            project_path=str(path),
            expected_revision=revision,
            path_overrides={},
            workspace_config_root=str(tmp_path / "config-root"),
            host_name="h201",
            marketplace_root=str(tmp_path / "market"),
        )
    )
    assert result.status == "success", result.stderr
    service = (
        tmp_path / "home/.config/systemd/user" / f"{probe.LABEL}.service"
    ).read_text(encoding="utf-8")
    declared = load_units()[probe.UNIT]["environment"][RESOLVER_VAR].replace(
        "{registry_root}", f"{tmp_path}/omni"
    )
    assert f'"{RESOLVER_VAR}={declared}"' in service
    assert "EnvironmentFile" not in service
    assert f'"{tmp_path}/home/{LOGIN_FILE}"' in service
    assert "INFISICAL_CLIENT_SECRET=H201_" in service  # a store key name, never a value
