# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26961: the argv that runs onex lives under handlers/, a canonical location."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from omnimarket.handlers import onex_launcher
from omnimarket.handlers.onex_launcher import ONEX_MODULE, onex_argv

pytestmark = pytest.mark.unit


def test_no_launcher_beside_the_interpreter_runs_the_module(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    python = tmp_path / "python"
    monkeypatch.setattr(sys, "executable", str(python))
    assert onex_argv()[0] == str(python)
    assert onex_argv()[-2:] == ["-m", ONEX_MODULE]


def test_a_launcher_beside_the_interpreter_is_the_argv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "onex").write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python"))
    assert onex_argv() == [str(tmp_path / "onex")]


def test_the_helper_is_not_under_the_retired_runtime_folder() -> None:
    assert "omnimarket/handlers/" in Path(onex_launcher.__file__).as_posix()
    assert not (
        Path(onex_launcher.__file__).parents[1] / "runtime" / "onex_launcher.py"
    ).exists()


def test_the_module_run_prints_nothing_but_the_command_output() -> None:
    """The module fallback must not put a runpy warning beside the JSON a caller reads."""
    done = subprocess.run(
        [*onex_argv(), "--help"],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert "RuntimeWarning" not in done.stderr
    assert "RuntimeWarning" not in done.stdout
