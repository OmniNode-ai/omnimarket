# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_registry_units: the hook-cloud-forward unit reads its settings from the settings store (OMN-27051).

Operator rulings 2026-12-08T13:10:12Z and 13:15:15Z move every host env file into the settings store (umbrella OMN-24239).
The unit used to load the broker login of the host env file through an EnvironmentFile line. It now starts its program
through the host store reader (omnibase_infra#6592), which reads the two login names from store keys under the host prefix
and starts the program only when both answer.
"""

from __future__ import annotations

import shlex
from pathlib import Path

import pytest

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

UNIT = "hook-cloud-forward-systemd"
LABEL = "onex-hook-cloud-forward"
ENTRY = "src/omnimarket/nodes/node_hook_cloud_forward_effect/runtime_hook_cloud_forward_tick.py"
LOGIN_NAMES = ("DEV_KAFKA_SASL_PASSWORD", "DEV_KAFKA_SASL_USERNAME")

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def linux_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        f"{base.HANDLER}.interpreter_present", lambda path: path == base.LINUX_PYTHON
    )
    monkeypatch.setattr(
        "shutil.which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )


def _service(tmp_path: Path, unit: dict | None = None) -> str:
    path, revision = probe._checkout(tmp_path, ENTRY)
    units = {UNIT: unit} if unit is not None else None
    result = HandlerRegistryUnits(base.Recorder(), units=units).handle(
        base.request(
            tmp_path,
            unit=UNIT,
            mode="install",
            project_path=str(path),
            expected_revision=revision,
            path_overrides={
                "ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "overlay-roots" / "store")
            },
            workspace_config_root=str(tmp_path / "config-root"),
            marketplace_root=str(tmp_path / "market"),
            host_name="alpha",
        )
    )
    assert result.status == "success", result.stderr
    return (tmp_path / "home/.config/systemd/user" / f"{LABEL}.service").read_text(
        encoding="utf-8"
    )


def test_the_unit_declares_store_names_and_no_environment_file() -> None:
    unit = load_units()[UNIT]
    assert "environment_file" not in unit
    store = unit["store_environment"]
    assert store["folder"] == "/shared/env"
    assert sorted(store["names"]) == sorted(LOGIN_NAMES)
    assert all(
        key.startswith("{host_prefix}_HOOK_CLOUD_FORWARD_")
        for key in store["names"].values()
    )


def test_the_rendered_service_has_no_environment_file_line(tmp_path: Path) -> None:
    service = _service(tmp_path)
    assert "EnvironmentFile" not in service


def test_the_rendered_service_starts_its_program_through_the_reader(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path)
    exec_line = next(
        line for line in service.splitlines() if line.startswith("ExecStart=")
    )
    words = shlex.split(exec_line.removeprefix("ExecStart="))
    assert words[1].endswith("/runtime_host_store_env.py")
    split = words.index("--")
    asked = [w for w in words[:split] if w.split("=")[0] in LOGIN_NAMES]
    assert sorted(w.split("=")[0] for w in asked) == sorted(LOGIN_NAMES)
    assert all(w.split("=")[1].startswith("ALPHA_HOOK_CLOUD_FORWARD_") for w in asked)
    assert words[split + 1].endswith("/uv")
    assert "runtime_hook_cloud_forward_tick" in " ".join(words[split + 1 :])


def test_adding_an_environment_file_line_is_refused() -> None:
    unit = load_units()[UNIT] | {"environment_file": ".omnibase/.env"}
    handler = HandlerRegistryUnits(base.Recorder(), units={UNIT: unit})
    request = base.request(Path("/nonexistent"), unit=UNIT, host_name="alpha")
    with pytest.raises(ValueError, match="environment_file"):
        handler.store_reader(request, unit)
