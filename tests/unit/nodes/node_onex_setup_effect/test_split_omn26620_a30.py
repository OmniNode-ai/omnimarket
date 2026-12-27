# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 AC203: the onex TUI in files a person can read, and nothing else changed.

Failure modes:
  P1  one file grows again until nobody finds their way in it.
  P2  a part needs another one that needs it, so onex starts only when they happen to be
      loaded in the right order.
  P3  a name that a test or another module takes from ``cli_tui`` is not there any more.
  P4  what an earlier onex kept (the theme, the agents switched on, the number of starts,
      the last status) is looked for in another place and forgotten.
  P5  reading the list of commands leaves the switch on that shows the hidden ones, so
      every onex that the TUI starts afterwards shows them too.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import click
import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_tui, tui_base

__all__ = ["pytestmark"]

pytestmark = pytest.mark.unit

NODE = Path(cli_tui.__file__).parent
PACKAGE = "omnimarket.nodes.node_onex_setup_effect"
LONGEST = 3_000


def _run(code: str, home: Path) -> str:
    """What a new Python prints, with a home folder of its own."""
    done = subprocess.run(
        [sys.executable, "-c", code],
        env={
            "HOME": str(home),
            "PATH": "/usr/bin:/bin",
            "PYTHONPATH": ":".join(sys.path),
        },
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-1500:]
    return done.stdout


def test_ac203_no_file_of_the_tui_is_longer_than_3000_lines() -> None:
    """P1."""
    long = {
        path.name: lines
        for path in NODE.rglob("*.py")
        if (lines := len(path.read_text(encoding="utf-8").splitlines())) > LONGEST
    }
    assert long == {}


def test_each_part_loads_first(tmp_path: Path) -> None:
    """P2: each in a Python that has loaded none of the others."""
    parts = sorted(path.stem for path in NODE.glob("tui_*.py"))
    assert "tui_base" in parts
    code = (
        "import importlib, sys\n"
        f"before = set(sys.modules)\n"
        f"for part in {parts!r}:\n"
        "    for name in set(sys.modules) - before:\n"
        f"        if name.startswith({PACKAGE!r} + '.'):\n"
        "            del sys.modules[name]\n"
        f"    importlib.import_module({PACKAGE!r} + '.' + part)\n"
        f"    assert {PACKAGE!r} + '.cli_tui' not in sys.modules, part\n"
        "    print(part)\n"
    )
    assert _run(code, tmp_path).split() == parts


def test_a_name_that_moved_is_still_found_in_cli_tui() -> None:
    """P3."""
    names = ["DelegationScreen", "ModelTuiSelection", "ProvidersScreen", "ThemeStore"]
    assert [name for name in names if not hasattr(cli_tui, name)] == []
    assert sorted(set(cli_tui.__all__)) == sorted(cli_tui.__all__)
    assert [name for name in cli_tui.__all__ if not hasattr(cli_tui, name)] == []


def test_what_an_earlier_onex_kept_is_still_found(tmp_path: Path) -> None:
    """P4: the places onex 0.0.8 writes to."""
    kept = {
        ".cache/onex-tui-theme": "onex-light",
        ".cache/onex-tui-status.json": json.dumps({"model": "house-model:8b"}),
        ".config/onex/tui-agents.json": json.dumps({"kilo": True}),
        ".cache/onex-tui-launches": "7",
    }
    for place, text in kept.items():
        (tmp_path / place).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / place).write_text(text, encoding="utf-8")
    code = (
        f"from {PACKAGE}.cli_tui import AgentStore, LaunchStore, StatusStore, ThemeStore\n"
        "print(ThemeStore.load(), StatusStore.load().model, AgentStore.load(), LaunchStore.bump())\n"
    )
    assert _run(code, tmp_path).split("\n")[0] == (
        "onex-light house-model:8b {'kilo': True} 7"
    )


@pytest.mark.parametrize("before", [None, "0"])
def test_reading_the_commands_leaves_the_switch_as_it_was(
    before: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P5."""
    name = tui_base._CORE_SURFACE_SWITCH
    if before is None:
        monkeypatch.delenv(name, raising=False)
    else:
        monkeypatch.setenv(name, before)
    seen: list[str | None] = []

    class Commands(click.Group):
        def list_commands(self, ctx: click.Context) -> list[str]:
            seen.append(os.environ.get(name))
            return []

    assert tui_base.command_tree(Commands("onex")) == ()
    assert seen == ["1"]  # on while they are read
    assert os.environ.get(name) == before
