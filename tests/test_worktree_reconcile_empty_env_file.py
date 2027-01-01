# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An unreadable environment file of zero bytes names no path (OMN-28167).

Recorded case: on one lab host the reconcile pass kept 47 of 47 trees with
``facts_unreadable``. The environment file of the k3s system unit is owned by root,
mode 0600 and holds zero bytes, so the run user's read raised PermissionError and the
whole unit snapshot failed. The probe error did not name the file.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.handlers.rules_unit_roots import UnitRoots
from omnimarket.nodes.node_worktree_reconcile_effect.handlers.adapter_units import (
    UnitSnapshotError,
)
from omnimarket.nodes.node_worktree_reconcile_effect.handlers.handler_systemd_unit_roots import (
    SystemdUnitRootReader,
)
from tests.test_worktree_reconcile_effect import (
    FakeMergedPrReader,
    probe_for,
    run_with,
    squash_merged_then_moved_on,
)

pytestmark = pytest.mark.unit

UNIT = "k3s.service"
RUNS_FROM = "/srv/registry/omni_worktrees/OMN-1/omnimarket"
CONTENT_SENTINEL = "content-sentinel-never-in-a-probe-error"


class _Systemctl:
    """A scripted systemctl: one installed system unit that names one environment file."""

    def __init__(self, env_file: str, *, optional: bool = False) -> None:
        dash = "-" if optional else ""
        self.text = (
            f"# /etc/systemd/system/{UNIT}\n"
            f"[Service]\nEnvironmentFile={dash}{env_file}\n"
            f"ExecStart={RUNS_FROM}/.venv/bin/python\n"
        )

    def __call__(self, command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        scope, verb = command[1], command[2]
        out = ""
        if scope == "--system" and verb == "list-unit-files":
            out = f"{UNIT} enabled -\n"
        elif scope == "--system" and verb == "cat":
            out = self.text
        return subprocess.CompletedProcess(list(command), 0, out, "")


def _denied(_path: str) -> str:
    raise PermissionError(13, "Permission denied")


def _reader(
    env_file: Path,
    *,
    optional: bool = False,
    declared: dict[str, tuple[str, ...]] | None = None,
    read_file: Callable[[str], str] = _denied,
) -> SystemdUnitRootReader:
    return SystemdUnitRootReader(
        run=_Systemctl(str(env_file), optional=optional),
        declared_environment_files=declared,
        read_file=read_file,
    )


def _env_file(tmp_path: Path, content: str) -> Path:
    env_file = tmp_path / "k3s.service.env"
    env_file.write_text(content, encoding="utf-8")
    return env_file


@pytest.mark.parametrize("optional", [False, True])
def test_a_zero_byte_unreadable_file_names_no_path_and_reads_through(
    tmp_path: Path, optional: bool
) -> None:
    roots = _reader(_env_file(tmp_path, ""), optional=optional).read()
    assert roots.units_read == 1
    assert roots.naming(RUNS_FROM) == UNIT


def test_a_non_empty_unreadable_file_with_no_declared_paths_still_refuses(
    tmp_path: Path,
) -> None:
    env_file = _env_file(tmp_path, CONTENT_SENTINEL)
    with pytest.raises(UnitSnapshotError) as raised:
        _reader(env_file).read()
    assert str(env_file) in str(raised.value)
    assert CONTENT_SENTINEL not in str(raised.value)


def test_an_unreadable_file_whose_size_cannot_be_read_still_refuses(
    tmp_path: Path,
) -> None:
    with pytest.raises(UnitSnapshotError):
        _reader(tmp_path / "no-such-file.env").read()


def test_an_unreadable_zero_size_pipe_still_refuses(tmp_path: Path) -> None:
    """A pipe reports size 0 and may still hold bytes: only a regular file is empty."""
    pipe = tmp_path / "pipe.env"
    os.mkfifo(pipe)
    with pytest.raises(UnitSnapshotError):
        _reader(pipe).read()


def test_declared_paths_of_a_zero_byte_file_still_count(tmp_path: Path) -> None:
    env_file = _env_file(tmp_path, "")
    declared = "/srv/registry/omni_worktrees/OMN-2/omnimarket"
    roots = _reader(env_file, declared={str(env_file): (declared,)}).read()
    assert roots.naming(declared) == UNIT


def test_one_zero_byte_unreadable_file_keeps_no_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run chain: the merged tree is judged and removed, and the run counts no failure."""
    root, path, head = squash_merged_then_moved_on(tmp_path)
    reader = FakeMergedPrReader(frozenset({head}))
    units = _reader(_env_file(tmp_path, ""))
    result = run_with(probe_for(reader, monkeypatch, units=units), root, monkeypatch)
    row = result.decided_events[0]
    assert row.facts.probe_errors == ()
    assert row.outcome == "removed"
    assert not path.exists()
    assert result.completed_event.failures == 0


def test_a_failed_snapshot_names_the_file_in_every_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Error chain: the tree is kept and its probe error names the file, not its content."""
    root, path, head = squash_merged_then_moved_on(tmp_path)
    reader = FakeMergedPrReader(frozenset({head}))
    env_file = _env_file(tmp_path, CONTENT_SENTINEL)
    result = run_with(
        probe_for(reader, monkeypatch, units=_reader(env_file)), root, monkeypatch
    )
    assert result.decided_events
    for row in result.decided_events:
        assert "unit_snapshot_failed" in row.facts.probe_errors
        assert (
            f"unit_snapshot_error: environment file {env_file}: PermissionError"
            in row.facts.probe_errors
        )
        assert CONTENT_SENTINEL not in " ".join(row.facts.probe_errors)
        assert row.decision.reasons == ("facts_unreadable",)
    assert path.exists()


class _FailsAfterDiscovery:
    def __init__(self, error: Exception) -> None:
        self.error = error
        self.reads = 0

    def read(self) -> UnitRoots:
        self.reads += 1
        if self.reads > 1:
            raise self.error
        return UnitRoots()


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            UnitSnapshotError("environment file /etc/x.env: PermissionError"),
            "unit_revalidation_error: environment file /etc/x.env: PermissionError",
        ),
        # An error of another class may quote what it read, so only its class is carried.
        (ValueError(CONTENT_SENTINEL), "unit_revalidation_error: ValueError"),
    ],
)
def test_the_revalidation_error_carries_only_a_path_message(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    expected: str,
) -> None:
    root, path, head = squash_merged_then_moved_on(tmp_path)
    reader = FakeMergedPrReader(frozenset({head}))
    probe = probe_for(reader, monkeypatch, units=_FailsAfterDiscovery(error))
    result = run_with(probe, root, monkeypatch)
    revalidated = probe.revalidate(
        result.decided_events[0].facts, datetime(2100, 1, 1, tzinfo=UTC)
    )
    assert "unit_revalidation_failed" in revalidated.probe_errors
    assert expected in revalidated.probe_errors
    assert CONTENT_SENTINEL not in " ".join(revalidated.probe_errors)
    assert path.exists()
