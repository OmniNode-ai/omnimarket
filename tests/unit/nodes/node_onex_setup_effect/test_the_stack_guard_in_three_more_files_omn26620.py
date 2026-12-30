# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The guard of the shipped stack stands in three more test files (OMN-26620).

Two failure modes:

- these files drive code that starts a stack or a container, and only a fake in each test
  keeps it off Docker. A test that loses its fake, or a new one without it, would run
  ``docker compose up`` or ``docker run`` on the computer that runs the tests;
- two of them replace ``shutil.which``, which the guard asked at each start of a program. The
  request was then not reported, and with a PATH of the test's own it reached docker.

The files are named one by one. ``tests/e2e`` as a whole must not get the guard: the
end-to-end test of the stack there has to reach Docker. No test of the three files is run
here, only planned, and the docker of the last test is a stand-in.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.shipped_stack_guard import ShippedStackGuard
from tests.unit.nodes.node_onex_setup_effect.test_run_never_starts_the_shipped_stack_omn26620 import (
    _machine,
)
from tests.unit.nodes.node_onex_setup_effect.test_the_stack_guard_is_everywhere_omn26620 import (
    test_every_onex_setup_test_outside_this_folder_has_the_guard as every_test_has_the_guard,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "file",
    [
        "tests/e2e/test_setup_local_stack.py",
        "tests/e2e/test_setup_stack_requirements.py",
        "tests/test_omn19454_install_canary.py",
    ],
)
def test_every_test_of_a_file_that_could_reach_docker_has_the_guard(file: str) -> None:
    every_test_has_the_guard(file)


@pytest.mark.parametrize(
    "replaced",
    [
        pytest.param(lambda _name: "/fixture/docker", id="finds a made-up docker"),
        pytest.param(lambda _name, **_more: None, id="finds nothing"),
    ],
)
def test_a_test_that_replaces_which_keeps_the_guard(
    replaced: Callable[..., str | None],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    shipped_stack_guard: ShippedStackGuard,
) -> None:
    machine, reached = _machine(tmp_path, "docker", shipped_stack_guard)
    monkeypatch.setenv("PATH", f"{machine}{os.pathsep}/usr/bin{os.pathsep}/bin")
    monkeypatch.setattr("shutil.which", replaced)

    done = subprocess.run(
        ["docker", "volume", "rm", "onex-test-no-such-volume"],
        capture_output=True,
        check=False,
    )

    assert not reached.exists(), "the refused command reached docker"
    assert done.returncode != 0
    assert shipped_stack_guard.take_refusals() == ["volume rm onex-test-no-such-volume"]
