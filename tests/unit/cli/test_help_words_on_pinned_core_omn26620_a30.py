# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex --help`` is plain sentences on every omnibase_core a release can pin (OMN-26620 AC187).

A package names its help line by reference, ``module:ATTRIBUTE``. omnibase_core reads the
reference from 0.47.97 on; omnimarket allows 0.47.91, and there core's page prints the
reference itself.

Two ways to run it:

* here, on the core this checkout installs, with core's page put back to what 0.47.91 does;
* in the release workflow, on the package it is about to publish: ``ONEX_HELP_UNDER_TEST``
  names that package's own ``onex``, which runs on the core the package pins.

Failure modes, listed before the code:

W1 a line shows a code name such as ``omnimarket.models.model_cli_help_lines:CLOUD``
W2 a sentence is cut off with "..."
W3 a command has no words at all
W4 a reference that does not load stops the whole page
W5 a package built before the references, whose help line is the text itself, prints nothing
W6 the release workflow publishes without running this file on the package it built
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

BUILT = os.environ.get("ONEX_HELP_UNDER_TEST", "")
HERE = pytest.mark.skipif(bool(BUILT), reason="this checkout only, not a built package")
CODE_NAME = re.compile(r"[\w.]+\.\w+:\w+")

#: The customer's launcher, on core's own page as omnibase_core 0.47.91 writes it.
_ON_THE_OLDEST_CORE = """
import importlib.metadata, sys, types
import click
import omnibase_core.cli.cli_commands as core
from omnibase_core.models.cli import model_cli_command_surface as surface


def format_commands(self, ctx, formatter):
    helps = {
        e.name: click.Command(e.name, help=e.value)
        for e in importlib.metadata.entry_points(group="onex.cli.help")
        if e.name in self._lazy_extensions
    }
    self.commands.update(helps)
    try:
        surface.write_command_sections(self, ctx, formatter)
    finally:
        for name in helps:
            del self.commands[name]


type(core.cli).format_commands = format_commands
for name in ("omnibase_core.models.cli.model_cli_help_lines",):
    sys.modules[name] = None  # 0.47.91 has no such module: importing it fails

changed = dict(pair.split("=", 1) for pair in sys.argv.pop(1).split("|") if pair)
if changed:
    real = importlib.metadata.entry_points

    def entry_points(**asked):
        found = real(**asked)
        if asked.get("group") != "onex.cli.help":
            return found
        return importlib.metadata.EntryPoints(
            importlib.metadata.EntryPoint(e.name, changed.get(e.name, e.value), e.group)
            for e in found
        )

    importlib.metadata.entry_points = entry_points

from omnimarket.nodes.node_onex_sign_in_effect.launcher import main
main(sys.argv[1:])
"""


def _page(*typed: str, home: Path, changed: str = "") -> str:
    command = [BUILT] if BUILT else [sys.executable, "-c", _ON_THE_OLDEST_CORE, changed]
    done = subprocess.run(
        [*command, *typed],
        capture_output=True,
        text=True,
        check=False,
        timeout=240,
        stdin=subprocess.DEVNULL,
        env={"HOME": str(home), "PATH": "/usr/bin:/bin", "COLUMNS": "80"},
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def _rows(page: str) -> dict[str, str]:
    """Each listed command and its words, a wrapped line joined to the one before."""
    rows: dict[str, str] = {}
    listing, name = False, ""
    for line in page.splitlines():
        if re.fullmatch(r"\S.*:", line):
            listing, name = "commands" in line.lower(), ""
        elif listing and (row := re.match(r"  ([a-z][a-z-]*)(?:\s+(.*))?$", line)):
            name = row.group(1)
            rows[name] = row.group(2) or ""
        elif listing and name and line.strip():
            rows[name] = f"{rows[name]} {line.strip()}".strip()
        elif not line.strip():
            name = ""
    return rows


@pytest.mark.parametrize("typed", [("--help",), ("--help", "--all")], ids=" ".join)
def test_ac187_every_command_has_a_plain_sentence(
    typed: tuple[str, ...], tmp_path: Path
) -> None:
    """W1, W2, W3."""
    page = _page(*typed, home=tmp_path)
    rows = _rows(page)
    assert {"delegate", "models", "doctor"} <= set(rows)
    assert len(rows) >= (20 if "--all" in typed else 8), sorted(rows)
    assert CODE_NAME.findall(page) == []
    not_sentences = {
        name: words
        for name, words in rows.items()
        if not re.fullmatch(r"[A-Z].*[^.]\.", words)
    }
    assert not_sentences == {}


@HERE
def test_ac187_a_help_line_that_does_not_load_or_is_the_text_itself(
    tmp_path: Path,
) -> None:
    """W4, W5: the command's own help stands in; text from an older package is shown."""
    changed = (
        "cloud=no.such.module:CLOUD|stack=Runs the stack, said by an older package."
    )
    rows = _rows(_page("--help", "--all", home=tmp_path, changed=changed))
    assert (
        rows["cloud"] == "Delegate to the OmniNode platform with a dashboard API key."
    )
    assert rows["stack"] == "Runs the stack, said by an older package."


@HERE
def test_ac187_the_release_runs_this_file_on_the_package_it_built() -> None:
    """W6."""
    import yaml

    root = Path(__file__).resolve().parents[3]
    workflow = yaml.safe_load(
        (root / ".github/workflows/release-omninode-onex.yml").read_text("utf-8")
    )
    [steps] = [
        job["steps"]
        for job in workflow["jobs"].values()
        if any("uv publish" in str(step.get("run")) for step in job["steps"])
    ]
    runs = [str(step.get("run", "")) for step in steps]
    [build] = [i for i, run in enumerate(runs) if "uv build" in run]
    [publish] = [i for i, run in enumerate(runs) if "uv publish" in run]
    [check] = [i for i, run in enumerate(runs) if Path(__file__).name in run]
    assert build < check < publish
    assert "dist/*.whl" in runs[check]
    assert "ONEX_HELP_UNDER_TEST" in str(steps[check])
    assert not steps[check].get("continue-on-error")
    assert "|| true" not in runs[check]
