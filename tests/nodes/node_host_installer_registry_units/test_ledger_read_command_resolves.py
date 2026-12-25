# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every unit's rendered ledger read command names a launcher that exists in a venv of the pinned lock.

The contract once rendered ``<venv>/bin/onex ledger query --stdin``; no package in those venvs declares an ``onex`` console
script, so the floor's lab fill refused with exit 69 every tick. The command is now ``<venv>/bin/python -m
omnibase_core.cli.cli_commands ledger query --stdin``. The falsifier: the check below fails on the ``bin/onex`` form.
"""

from __future__ import annotations

import os
import subprocess
import sys
import venv
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)

pytestmark = pytest.mark.unit

MODULE = "omnibase_core.cli.cli_commands"
KEY = "ONEX_LEDGER_BUS_READ_COMMAND"


def rendered_commands() -> list[tuple[str, str]]:
    out = []
    for name, unit in load_units().items():
        command = (unit.get("environment") or {}).get(KEY)
        if command:
            out.append((name, str(command)))
    return out


def test_golden_the_contract_declares_read_commands() -> None:
    assert len(rendered_commands()) >= 8


@pytest.mark.parametrize(("name", "command"), rendered_commands())
def test_error_a_rendered_read_command_is_never_a_bin_onex_console_script(
    name: str, command: str
) -> None:
    words = command.split()
    assert words[0].endswith("/bin/python"), f"{name}: {words[0]}"
    assert words[1:3] == ["-m", MODULE], f"{name}: {command}"


@pytest.fixture(scope="module")
def fresh_venv(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A venv with the pinned omnibase-core and omnibase-infra (which registers the ``ledger`` group), as the unit's venv holds them."""
    root = tmp_path_factory.mktemp("lock") / "venv"
    venv.EnvBuilder(with_pip=False).create(root)
    exported = subprocess.run(
        ["uv", "export", "--frozen", "--no-hashes", "--no-emit-project", "--no-dev"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    pins = [
        line.split(";")[0].strip()
        for line in exported.splitlines()
        if line.startswith(("omnibase-core @ ", "omnibase-infra @ "))
    ]
    assert len(pins) == 2, pins
    subprocess.run(
        ["uv", "pip", "install", "--python", str(root / "bin" / "python"), *pins],
        check=True,
        capture_output=True,
        text=True,
    )
    return root


def test_golden_every_unit_read_command_resolves_in_a_fresh_venv_of_the_pinned_lock(
    fresh_venv: Path,
) -> None:
    assert sys.platform != "win32"
    for name, command in rendered_commands():
        words = command.split()
        local = [str(fresh_venv / "bin" / "python"), *words[1:]]
        launcher = fresh_venv / "bin" / Path(words[0]).name
        assert launcher.is_file(), f"{name}: {launcher.name} is not in the venv"
        switch = str(
            load_units()[name]["environment"].get("ONEX_CLI_SHOW_ALL_COMMANDS", "")
        )
        done = subprocess.run(
            [*local[:-1], "--help"],
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, "ONEX_CLI_SHOW_ALL_COMMANDS": switch},
        )
        assert done.returncode == 0, f"{name}: {done.stderr[-300:]}"
        assert "query" in done.stdout, name
