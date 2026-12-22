# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex dashboard start`` works on a Linux image that ships no ``ps`` (OMN-28064).

On such an image the start crashed with ``FileNotFoundError: /bin/ps`` after the server had printed its address.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_onex_setup_effect.handlers import (
    handler_setup_dashboard as setup,
)

pytestmark = pytest.mark.unit


def _proc_entry(root: Path, pid: int, comm: str, start: int) -> None:
    fields = ["S", *["0"] * 18, str(start), "0", "0"]
    entry = root / str(pid)
    entry.mkdir()
    (entry / "stat").write_text(f"{pid} ({comm}) {' '.join(fields)}\n")


def test_stamp_reads_proc_when_ps_is_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(setup, "_PS", tmp_path / "no-ps")
    monkeypatch.setattr(setup, "_PROC", tmp_path)
    _proc_entry(tmp_path, 41, "python (dash) 3", 98765)
    assert setup._stamp(41) == "98765 python (dash) 3"


def test_a_reused_pid_reads_a_different_stamp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(setup, "_PS", tmp_path / "no-ps")
    monkeypatch.setattr(setup, "_PROC", tmp_path)
    _proc_entry(tmp_path, 41, "python", 100)
    first = setup._stamp(41)
    (tmp_path / "41" / "stat").unlink()
    (tmp_path / "41").rmdir()
    assert setup._stamp(41) is None
    _proc_entry(tmp_path, 41, "python", 200)
    assert setup._stamp(41) != first
