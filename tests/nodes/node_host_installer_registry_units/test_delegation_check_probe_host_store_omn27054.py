# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_registry_units: the delegation-check-probe unit reads its login from the settings store (OMN-27054).

Operator rulings 2026-12-08T13:10:12Z and 13:15:15Z move every host env file into the settings store. The unit used to
load the INFISICAL_* login of the host env file through an EnvironmentFile line. It now starts its program through the
host store reader (omnibase_infra runtime_host_store_env.py), which reads the five login names from store keys under the
host prefix and starts the program only when every name answers. The reader forwards the names it read to the program,
so the secret resolver the probe uses finds its login.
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

LOGIN_NAMES = (
    "INFISICAL_ADDR",
    "INFISICAL_CLIENT_ID",
    "INFISICAL_CLIENT_SECRET",
    "INFISICAL_ENVIRONMENT_SLUG",
    "INFISICAL_PROJECT_ID",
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
            marketplace_root=str(tmp_path / "market"),
            **extra,
        )
    )
    service = tmp_path / "home/.config/systemd/user" / f"{probe.LABEL}.service"
    text = service.read_text(encoding="utf-8") if service.exists() else ""
    return result.status, result.stderr, text


def test_the_unit_declares_store_names_and_no_environment_file() -> None:
    unit = load_units()[probe.UNIT]
    assert "environment_file" not in unit
    store = unit["store_environment"]
    assert store["folder"] == "/shared/env"
    assert sorted(store["names"]) == sorted(LOGIN_NAMES)
    assert all(key.startswith("{host_prefix}_") for key in store["names"].values())


def test_the_rendered_service_starts_its_program_through_the_reader_with_no_env_file(
    tmp_path: Path,
) -> None:
    status, error, service = _install(tmp_path, host_name="h201")
    assert status == "success", error
    assert "EnvironmentFile" not in service
    exec_line = next(
        line for line in service.splitlines() if line.startswith("ExecStart=")
    )
    words = shlex.split(exec_line.removeprefix("ExecStart="))
    assert words[0] == "/usr/bin/python3"
    assert words[1].endswith("/runtime_host_store_env.py")
    identity = load_units()[probe.UNIT]["store_environment"]["identity_file"]
    assert words[2] == f"{tmp_path}/home/{identity}"
    assert "--" in words
    program = words[words.index("--") + 1 :]
    assert program[0].endswith("/uv")
    assert program[1] == "run"
    asked = [w for w in words[: words.index("--")] if w.startswith("INFISICAL_")]
    assert sorted(w.split("=")[0] for w in asked) == sorted(LOGIN_NAMES)
    assert all(w.split("=")[1].startswith("H201_") for w in asked)
    assert "INFISICAL_CLIENT_SECRET=" in " ".join(asked)  # the key name, never a value


def test_an_install_naming_no_host_is_refused_before_a_unit_is_written(
    tmp_path: Path,
) -> None:
    status, error, service = _install(tmp_path)
    assert status != "success"
    assert "host_name" in error
    assert service == ""


def test_a_unit_declaring_both_an_env_file_and_store_names_is_refused(
    tmp_path: Path,
) -> None:
    unit = load_units()[probe.UNIT] | {"environment_file": ".omnibase/.env"}
    handler = HandlerRegistryUnits(base.Recorder(), units={probe.UNIT: unit})
    path, revision = probe._checkout(tmp_path)
    with pytest.raises(ValueError, match="environment_file"):
        handler.render_systemd(
            base.request(
                tmp_path,
                unit=probe.UNIT,
                host_name="h201",
                project_path=str(path),
                expected_revision=revision,
                path_overrides={},
                marketplace_root=str(tmp_path / "market"),
                workspace_config_root=str(tmp_path / "config-root"),
            ),
            unit,
            path,
            "/usr/bin/uv",
            base.LINUX_PYTHON,
        )
