# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The guard of the shipped stack stands before every onex setup test (OMN-26620).

Two ways to lose it without a red test, found by a review on 2026-12-29:

- the guard was installed for one folder, and onex setup tests in four other places ran
  without it, one of them ``onex stack stop``;
- a guard that refuses a command but no longer fails the test that asked was not noticed.

No test of the four places is run here. The one command that asks docker for a change can
reach only a stand-in, with or without the guard: the child finds no other docker.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).parents[4]

# ``--setup-plan`` names each test on a line of its own, with the fixtures it would get. A
# name can hold a space, and a test without any fixture has no list.
_PLANNED = re.compile(
    r"^\s+(?P<test>tests/\S+\.py::.+?)(?: \(fixtures used: (?P<fixtures>[^)]*)\))?\.?$"
)


def _pytest(*arguments: str, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "pytest", *arguments, "-p", "no:cacheprovider"],
        cwd=_ROOT,
        env={**os.environ, "PYTEST_ADDOPTS": "", **env},
        capture_output=True,
        text=True,
        timeout=240,
        check=False,
    )


@pytest.mark.parametrize(
    "place",
    [
        "tests/unit/cli/test_cli_failure_static_omn26620_a25.py",
        "tests/unit/cli/test_setup_command.py",
        "tests/unit/test_setup_named_connections.py",
        "tests/nodes/node_onex_setup_effect",
    ],
)
def test_every_onex_setup_test_outside_this_folder_has_the_guard(place: str) -> None:
    done = _pytest(place, "--setup-plan", "-n", "0", "--no-cov")
    assert done.returncode == 0, done.stdout + done.stderr

    collected = re.search(r"^collected (\d+) items?", done.stdout, re.MULTILINE)
    planned = [
        found for line in done.stdout.splitlines() if (found := _PLANNED.match(line))
    ]
    assert collected, done.stdout
    assert planned, done.stdout
    # A skipped test is not planned: it runs nothing.
    skipped = re.search(r"\b(\d+) skipped\b", done.stdout.splitlines()[-1])
    left_out = int(skipped[1]) if skipped else 0
    assert len(planned) + left_out == int(collected[1]), done.stdout

    unguarded = [
        found["test"]
        for found in planned
        if "shipped_stack_guard" not in (found["fixtures"] or "").split(", ")
    ]
    assert not unguarded, f"these run without the stack guard: {unguarded}"


def test_a_refused_command_fails_the_test_that_asked(tmp_path: Path) -> None:
    """The test itself ignores the refusal, so only the guard can fail it. A guard that is
    gone must not cost anybody a volume: the stand-in is the only docker on PATH here."""
    record = tmp_path / "reached.log"
    docker = tmp_path / "bin" / "docker"
    docker.parent.mkdir()
    docker.write_text(f'#!/bin/sh\necho "$*" >> "{record}"\n', encoding="utf-8")
    docker.chmod(0o755)
    module = tmp_path / "test_asks_docker.py"
    module.write_text(
        "import subprocess\n"
        "from tests.shipped_stack_guard import shipped_stack_guard\n"
        "def test_asks():\n"
        "    subprocess.run(['docker', 'volume', 'rm', 'onex-test-no-such-volume'])\n"
        "def test_does_not_ask():\n"
        "    pass\n",
        encoding="utf-8",
    )

    done = _pytest(
        str(module),
        "--rootdir",
        str(tmp_path),
        "-c",
        os.devnull,
        PYTHONPATH=str(_ROOT),
        PATH=str(docker.parent),
        ONEX_TEST_REAL_DOCKER=str(docker),
    )

    assert not record.exists(), "the refused command reached docker"
    assert re.search(r"\b2 passed, (?:\d+ warnings?, )?1 error\b", done.stdout), (
        done.stdout + done.stderr
    )
    assert "ERROR at teardown of test_asks " in done.stdout, done.stdout
    assert "asked docker to start or change the shipped" in done.stdout, done.stdout
