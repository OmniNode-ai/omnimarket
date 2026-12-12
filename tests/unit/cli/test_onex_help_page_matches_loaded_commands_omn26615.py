# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex --help`` lists the commands onex really registers, with their own help (OMN-26615 AC2).

The help page reads each extension command's one-line help from the ``onex.cli.help``
entry-point group instead of importing the command. This test renders the page in the
real onex environment (omnibase_core, omnibase_infra and omnimarket installed, no fixture
commands) twice: the fast way, and with the ``onex.cli.help`` group withheld so every
listed command is imported and prints its own help. The two pages must be identical.

Failure modes covered:
- a declared help line differs from what the loaded command prints
- a command is listed by one path and missing from the other
- the all-commands view (ONEX_CLI_SHOW_ALL_COMMANDS=1) drifts while the customer view holds
- the "loaded" render silently stops loading commands, so the comparison proves nothing
  (guarded by the module-count assertion)
- the comparison cannot see a changed line (guarded by the mutation test; click keeps only
  the first sentence of a help text, so the mutation is a prefix)
"""

from __future__ import annotations

import importlib.metadata
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

HELP_GROUP = "onex.cli.help"
MARK = "OMN26615MUTATED "

_RENDER = r"""
import sys
mode, target = sys.argv[1], sys.argv[2]
import omnibase_core.cli.cli_commands as cc

real = cc._entry_points


class _Changed:
    def __init__(self, entry, value):
        self.name, self.value, self.group, self.dist = entry.name, value, entry.group, entry.dist


def _patched(**kwargs):
    entries = list(real(**kwargs))
    if kwargs.get("group") != cc._HELP_GROUP:
        return entries
    if mode == "loaded":
        return []
    if mode == "mutated":
        return [_Changed(e, sys.argv[3] + e.value) if e.name == target else e for e in entries]
    return entries


cc._entry_points = _patched
from click.testing import CliRunner

before = len(sys.modules)
result = CliRunner().invoke(cc.cli, ["--help"], terminal_width=100)
sys.stderr.write(f"modules {len(sys.modules) - before}\n")
sys.stdout.write(result.output)
sys.exit(result.exit_code)
"""


def _render(mode: str, view: str, home: Path, target: str = "-") -> tuple[str, int]:
    env = {k: v for k, v in os.environ.items() if k != "ONEX_CLI_SHOW_ALL_COMMANDS"}
    env.update(HOME=str(home), COLUMNS="100")
    if view == "all":
        env["ONEX_CLI_SHOW_ALL_COMMANDS"] = "1"
    proc = subprocess.run(
        [sys.executable, "-c", _RENDER, mode, target, MARK],
        capture_output=True,
        text=True,
        env=env,
        stdin=subprocess.DEVNULL,
        timeout=180,
        check=False,
    )
    assert proc.returncode == 0, (
        f"{mode}/{view} render exited {proc.returncode}: {proc.stderr[-2000:]}"
    )
    loaded = int(proc.stderr.rsplit("modules ", 1)[1].split()[0])
    return proc.stdout, loaded


@pytest.mark.parametrize("view", ["customer", "all"])
def test_the_fast_help_page_equals_the_page_with_every_command_loaded(
    view: str, tmp_path: Path
) -> None:
    fast, fast_modules = _render("fast", view, tmp_path)
    loaded, loaded_modules = _render("loaded", view, tmp_path)
    assert fast.count("\n") > 10, f"the {view} help page is nearly empty:\n{fast}"
    # The loaded render must really import the commands, or equal pages prove nothing.
    assert loaded_modules > fast_modules + 500, (
        f"the loaded render imported {loaded_modules} modules against {fast_modules}; "
        "withholding the help group no longer forces the commands to load"
    )
    assert fast == loaded


def test_a_changed_declared_help_line_changes_the_page(tmp_path: Path) -> None:
    fast, _ = _render("fast", "customer", tmp_path)
    listed = {
        line.split()[0]
        for line in fast.splitlines()
        if line.startswith("  ") and line.split()
    }
    declared = sorted(
        e.name
        for e in importlib.metadata.entry_points(group=HELP_GROUP)
        if e.name in listed
    )
    assert declared, "no command on the customer help page has a declared help line"
    mutated, _ = _render("mutated", "customer", tmp_path, declared[0])
    loaded, _ = _render("loaded", "customer", tmp_path)
    assert MARK.strip() in mutated
    assert mutated != loaded
