# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex --help`` reads this package's help strings without importing the commands (OMN-28020).

The reader lives in omnibase_core; these tests run it against the entries this package
declares, so a core pin that moves behind the reader, or a value that goes back to help
text, is caught here.
"""

from __future__ import annotations

import importlib.metadata
import os
import re
import subprocess
import sys

import pytest

pytestmark = pytest.mark.unit

HELP_GROUP = "onex.cli.help"
HELP_MODULE = "omnimarket.models.model_cli_help_lines"
COMMAND = "secret"
# The pattern importlib_metadata 8.x applies to an entry point value.
_REFERENCE = re.compile(r"[\w.]+\s*(:\s*[\w.]+\s*)?(\[.*\]\s*)?$")

_RENDER = r"""
import sys
from click.testing import CliRunner
import omnibase_core.cli.cli_commands as cc

result = CliRunner().invoke(cc.cli, ["--help"], terminal_width=200)
sys.stderr.write("MODULES " + " ".join(sys.modules) + "\n")
sys.stdout.write(result.output)
sys.exit(result.exit_code)
"""


def _entry(group: str, name: str) -> importlib.metadata.EntryPoint:
    (entry,) = [
        e for e in importlib.metadata.entry_points(group=group) if e.name == name
    ]
    return entry


def test_the_help_page_imports_the_help_module_and_not_the_command() -> None:
    declared = _entry(HELP_GROUP, COMMAND)
    command_module = _entry("onex.cli", COMMAND).value.split(":")[0]

    done = subprocess.run(
        [sys.executable, "-c", _RENDER],
        env={**os.environ, "ONEX_CLI_SHOW_ALL_COMMANDS": "1"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )

    assert done.returncode == 0, done.stderr
    assert declared.load() in done.stdout
    imported = done.stderr.rsplit("MODULES ", 1)[1].split()
    assert HELP_MODULE in imported
    assert command_module not in imported


def test_every_declared_help_value_parses_as_an_object_reference() -> None:
    declared = [
        e
        for e in importlib.metadata.entry_points(group=HELP_GROUP)
        if e.value.startswith(HELP_MODULE)
    ]
    assert declared, "this package declares help entries"
    for entry_point in declared:
        assert _REFERENCE.match(entry_point.value), entry_point.value
        assert isinstance(entry_point.load(), str), entry_point.name
    assert not _REFERENCE.match(
        "Send and read messages between agents on any platform, over the event bus."
    ), "the former help-text value must not pass"
