# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hook-cloud-forward unit starts its program through the host store reader, with no env file (OMN-27051).

Operator rulings 2026-12-08T13:10:12Z and 13:15:15Z move every host env file into the settings store. The unit
used to load the broker login of the host env file through an EnvironmentFile line. It now starts through the
host store reader (omnibase_infra runtime_host_store_env.py, omnibase_infra#6592, OMN-24239), which reads the two
login names from store keys under the host prefix and starts the program only when every name answers (the
reader's own test pins that: its command never starts when a name is unanswered). Every name here is a key
name; no value appears.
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

pytestmark = pytest.mark.unit

UNIT = "hook-cloud-forward-systemd"
LABEL = "onex-hook-cloud-forward"
ENTRY = "src/omnimarket/nodes/node_hook_cloud_forward_effect/runtime_hook_cloud_forward_tick.py"
OVERRIDES = {"ONEX_SKILL_OVERLAY_ROOTS": "/tmp/settings-roots"}
LOGIN_NAMES = (
    "HOOK_CLOUD_FORWARD_BROKER_PASSWORD",
    "HOOK_CLOUD_FORWARD_BROKER_USERNAME",
)


@pytest.fixture(autouse=True)
def linux_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        f"{base.HANDLER}.interpreter_present", lambda path: path == base.LINUX_PYTHON
    )
    monkeypatch.setattr(
        "shutil.which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )


def _install(tmp_path: Path, **extra: str) -> tuple[str, str, str]:
    path, revision = probe._checkout(tmp_path, ENTRY)
    result = HandlerRegistryUnits(base.Recorder()).handle(
        base.request(
            tmp_path,
            unit=UNIT,
            mode="install",
            project_path=str(path),
            expected_revision=revision,
            path_overrides=OVERRIDES,
            workspace_config_root=str(tmp_path / "config-root"),
            marketplace_root=str(tmp_path / "market"),
            **extra,
        )
    )
    service = tmp_path / "home/.config/systemd/user" / f"{LABEL}.service"
    text = service.read_text(encoding="utf-8") if service.exists() else ""
    return result.status, result.stderr, text


def test_the_unit_declares_store_names_and_no_environment_file() -> None:
    unit = load_units()[UNIT]
    assert "environment_file" not in unit
    store = unit["store_environment"]
    assert store["folder"] == "/shared/env"
    assert sorted(store["names"]) == sorted(LOGIN_NAMES)
    assert all(key.startswith("{host_prefix}_") for key in store["names"].values())


def test_the_rendered_service_starts_its_program_through_the_reader_with_no_env_file(
    tmp_path: Path,
) -> None:
    status, error, service = _install(tmp_path, host_name="alpha")
    assert status == "success", error
    assert "EnvironmentFile" not in service
    exec_line = next(
        line for line in service.splitlines() if line.startswith("ExecStart=")
    )
    words = shlex.split(exec_line.removeprefix("ExecStart="))
    assert words[0] == "/usr/bin/python3"
    assert words[1].endswith("/runtime_host_store_env.py")
    assert "--" in words
    program = words[words.index("--") + 1 :]
    assert program[0].endswith("/uv")
    assert program[1] == "run"
    asked = [w for w in words[: words.index("--")] if w.startswith("HOOK_CLOUD_")]
    assert sorted(w.split("=")[0] for w in asked) == sorted(LOGIN_NAMES)
    assert all(w.split("=")[1].startswith("ALPHA_") for w in asked)


def test_an_install_naming_no_host_starts_nothing(tmp_path: Path) -> None:
    status, error, service = _install(tmp_path)
    assert status != "success"
    assert "host_name" in error
    assert service == ""


def test_adding_an_environment_file_line_to_the_unit_is_refused(
    tmp_path: Path,
) -> None:
    unit = load_units()[UNIT] | {"environment_file": ".omnibase/.env"}
    handler = HandlerRegistryUnits(base.Recorder(), units={UNIT: unit})
    path, revision = probe._checkout(tmp_path, ENTRY)
    with pytest.raises(ValueError, match="environment_file"):
        handler.render_systemd(
            base.request(
                tmp_path,
                unit=UNIT,
                host_name="alpha",
                project_path=str(path),
                expected_revision=revision,
                path_overrides=OVERRIDES,
                marketplace_root=str(tmp_path / "market"),
                workspace_config_root=str(tmp_path / "config-root"),
            ),
            unit,
            path,
            "/usr/bin/uv",
            base.LINUX_PYTHON,
        )
