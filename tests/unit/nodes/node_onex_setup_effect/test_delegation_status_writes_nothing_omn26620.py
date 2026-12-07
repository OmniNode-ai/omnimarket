# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex delegation status`` creates and changes no file (OMN-26620 AC58).

Real Claude Code writes ``~/.claude.json``, ``~/.claude/`` and a backup as soon
as it is run, even for ``auth status``. The stand-in here does the same, so a
status that runs it is caught.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_PLUGIN = "onex@omninode-tools"
_ONEX = Path(sys.executable).parent / "onex"
_CLAUDE = """#!/bin/sh
mkdir -p "$HOME/.claude/backups"
echo "$*" >> "$HOME/.claude.json"
echo '{"loggedIn": false}'
"""


def _snapshot(root: Path) -> dict[str, tuple[int, bytes]]:
    return {
        str(path.relative_to(root)): (
            path.lstat().st_mtime_ns,
            path.read_bytes() if path.is_file() else b"",
        )
        for path in sorted(root.rglob("*"))
    }


def _install(home: Path, *, enabled: bool | None, signed_in: bool = True) -> None:
    """The files real Claude Code keeps for a user-scope plugin."""
    config = home / ".claude"
    package = home / "package"
    (package / ".claude-plugin").mkdir(parents=True)
    (package / ".claude-plugin/plugin.json").write_text(
        json.dumps({"name": "onex", "version": "1"})
    )
    (package / "hooks").mkdir()
    (package / "hooks/hooks.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "UserPromptSubmit": [
                        {
                            "hooks": [
                                {"type": "command", "command": "onex delegation-hook"}
                            ]
                        }
                    ]
                }
            }
        )
    )
    (config / "plugins").mkdir(parents=True)
    (config / "plugins/installed_plugins.json").write_text(
        json.dumps(
            {
                "version": 2,
                "plugins": {
                    _PLUGIN: [
                        {"scope": "user", "installPath": str(package), "version": "1"}
                    ]
                },
            }
        )
    )
    flags = {} if enabled is None else {"enabledPlugins": {_PLUGIN: enabled}}
    (config / "settings.json").write_text(json.dumps(flags))
    account = {"oauthAccount": {"accountUuid": "test"}} if signed_in else {}
    (home / ".claude.json").write_text(json.dumps(account))


def _status(tmp_path: Path, home: Path, *args: str) -> tuple[int, str]:
    tools = tmp_path / "tools"
    tools.mkdir(exist_ok=True)
    (tools / "claude").write_text(_CLAUDE)
    (tools / "claude").chmod(0o755)
    env = {
        "HOME": str(home),
        "PATH": os.pathsep.join((str(tools), "/usr/bin", "/bin")),
        "LANG": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "ONEX_CLI_SHOW_ALL_COMMANDS": "1",
    }
    done = subprocess.run(
        [str(_ONEX), "delegation", "status", *args],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    return done.returncode, done.stdout


@pytest.mark.parametrize("flags", [(), ("--json",)])
def test_delegation_status_writes_nothing(
    tmp_path: Path, flags: tuple[str, ...]
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    code, out = _status(tmp_path, home, *flags)
    assert code == 0, out
    assert _snapshot(home) == {}


@pytest.mark.parametrize(
    ("enabled", "word"), [(True, "on"), (False, "off"), (None, "off")]
)
def test_status_reads_the_plugin_without_writing(
    tmp_path: Path, enabled: bool | None, word: str
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    _install(home, enabled=enabled)
    before = _snapshot(home)
    code, out = _status(tmp_path, home, "--json")
    assert code == 0, out
    report = json.loads(out)
    assert (report["plugin"], report["claude_code"]) == (word, "ready"), out
    assert _snapshot(home) == before


def test_status_says_signed_out_without_writing(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    _install(home, enabled=True, signed_in=False)
    before = _snapshot(home)
    code, out = _status(tmp_path, home, "--json")
    assert code == 0, out
    report = json.loads(out)
    assert (report["claude_code"], report["plugin"]) == ("signed_out", "on"), out
    assert _snapshot(home) == before
