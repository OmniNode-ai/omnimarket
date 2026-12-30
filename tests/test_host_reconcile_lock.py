# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""onex-host-reconcile --check takes no registry-root lock; repair keeps it."""

import os
import socket
from pathlib import Path

import pytest

from tests.test_host_reconcile_effect import (
    RecordingEvaluator,
    RecordingPublisher,
    command,
    handler,
    setup_workspace,
)

pytestmark = pytest.mark.unit


def tree_snapshot(root: Path) -> dict[str, bytes | str]:
    snapshot: dict[str, bytes | str] = {}
    for path in sorted(root.rglob("*")):
        rel = str(path.relative_to(root))
        if rel == "verifier.calls" or rel.startswith(".git/") or "/.git/" in rel:
            continue
        if path.is_symlink():
            snapshot[rel] = f"link:{os.readlink(path)}"
        elif path.is_file():
            snapshot[rel] = path.read_bytes()
        else:
            snapshot[rel] = "dir"
    return snapshot


def test_check_on_read_only_root_returns_verdict_without_taking_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch, behind=True)
    root.chmod(0o555)
    try:
        result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
            command(root, "check")
        )
        assert result.exit_code == 2
        assert not (root / ".onex-reconcile-host.lock").exists()
    finally:
        root.chmod(0o755)


def test_repair_on_read_only_root_still_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    root.chmod(0o555)
    try:
        result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
            command(root, "repair")
        )
        assert result.exit_code == 3
        assert not (root / ".onex-reconcile-host.lock").exists()
    finally:
        root.chmod(0o755)


def test_check_reports_the_live_holder_and_leaves_its_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    lock = root / ".onex-reconcile-host.lock"
    lock.mkdir()
    holder = f"pid={os.getpid()}\nhost={socket.gethostname()}\nstarted_at=2026-12-03T00:00:00Z\n"
    (lock / "holder").write_text(holder)
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "check")
    )
    assert result.exit_code == 4
    assert (lock / "holder").read_text() == holder
    assert any(
        f"held by pid {os.getpid()}" in line and "does not take it" in line
        for line in result.diagnostics
    )


@pytest.mark.parametrize("behind", [False, True])
def test_check_leaves_root_identical(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, behind: bool
) -> None:
    """With no receipt requested, which is what `--check` sends by default."""
    root = setup_workspace(tmp_path, monkeypatch, behind=behind)
    before = tree_snapshot(root)
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "check")
    )
    assert tree_snapshot(root) == before
    receipt_lines = [line for line in result.diagnostics if "receipt:" in line]
    assert receipt_lines == (["  receipt: none requested"] if behind else [])


def test_check_leaves_root_identical_and_writes_a_requested_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch, behind=True)
    before = tree_snapshot(root)
    receipt = tmp_path / "receipt.json"
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "check", receipt=str(receipt))
    )
    assert tree_snapshot(root) == before
    assert receipt.exists()
    assert f"  receipt: {receipt}" in result.diagnostics
