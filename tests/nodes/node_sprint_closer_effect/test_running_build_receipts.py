# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The closer's receipt from the running dev build: one only when the pod, the roll row and the clone agree (OMN-28273)."""

import inspect
import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

import omnimarket.handlers.overlay_store.declared_source as declared_source
from omnimarket.handlers.ledger_rows_unreadable_error import LedgerRowsUnreadableError
from omnimarket.handlers.overlay_store.keep_list import KEEP_LIST_OVERLAY_ID
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.handlers.overlay_store.snapshot_root import FileOverlaySnapshot
from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.models.runtime_proof.model_runtime_proof_close import (
    EnumRuntimeReceiptKind,
    ModelRuntimeReceipt,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_running_build import (
    JoinedRuntimeReceipts,
    ModelRunningBuildSettings,
    RunningBuildReceipts,
    RunningBuildUnreadError,
    read_running_build_settings,
)

pytestmark = pytest.mark.unit

OVERLAY_ID = "node_dev_deploy_reading_effect"
NOW = datetime(2026, 12, 25, 1, 17, 2, tzinfo=UTC)
SETTINGS_DOCUMENT = {
    "deploy_agent": {
        "kubectl_command": ["kubectl"],
        "namespace": "dev-ns",
        "deployment": "runtime",
        "timeout_seconds": 5,
    }
}


@pytest.fixture(autouse=True)
def _unwrap_declared_overlay_store(monkeypatch):
    monkeypatch.setattr(
        declared_source,
        "resolve_declared_overlay_store",
        inspect.unwrap(declared_source.resolve_declared_overlay_store),
    )


def _make_clone(tmp_path: Path) -> tuple[Path, str]:
    clone = tmp_path / "omnimarket"
    clone.mkdir()

    def _git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-C", str(clone), *args],
            check=True,
            capture_output=True,
            text=True,
            env=scrub_git_location_env(os.environ),
        )

    _git("init", "-q")
    _git("config", "user.email", "test@example.com")
    _git("config", "user.name", "Test")
    (clone / "file.txt").write_text("initial\n", encoding="utf-8")
    _git("add", ".")
    _git("commit", "-q", "-m", "initial")
    commit = _git("rev-parse", "HEAD").stdout.strip()
    assert len(commit) == 40
    return clone, commit


def _pod(tag: str, *, ready: bool = True) -> dict:
    return {
        "metadata": {
            "name": "runtime-abc",
            "labels": {"app.kubernetes.io/name": "runtime"},
        },
        "spec": {
            "containers": [
                {"name": "runtime", "image": f"registry.example/runtime:{tag}"}
            ]
        },
        "status": {
            "conditions": [{"type": "Ready", "status": "True" if ready else "False"}]
        },
    }


def _fake_run(items: list[dict]):
    def _run(argv, timeout_s):
        return subprocess.CompletedProcess(
            list(argv), 0, stdout=json.dumps({"items": items}), stderr=""
        )

    return _run


def _rows_for(tag: str, verdict: str = "rolled"):
    def _rows(since):
        return [
            "2026-12-25T01:17:02Z | STATUS | lane=lab-rollout | namespace=dev-ns "
            f"| from_tag=a | to_tag={tag} | verdict={verdict} | text"
        ]

    return _rows


def _settings() -> ModelRunningBuildSettings:
    return ModelRunningBuildSettings(
        kubectl_command=("kubectl",),
        namespace="dev-ns",
        deployment="runtime",
        timeout_seconds=5,
    )


def _write_snapshot_copy(
    root: Path, overlay_id: str, document: dict, *, written_at: datetime
) -> None:
    root.mkdir(parents=True, exist_ok=True)
    FileOverlaySnapshot(root).write(
        ModelOverlayStoreRecord(
            overlay_id=overlay_id,
            digest=document_digest(document),
            document=document,
            source_ref="x@1",
            loaded_by="loader",
            loaded_at=NOW,
        ),
        written_at=written_at,
    )


def _write_keep_list_and_settings(snapshot_root: Path, *, written_at: datetime) -> None:
    _write_snapshot_copy(
        snapshot_root,
        KEEP_LIST_OVERLAY_ID,
        {"kept": {OVERLAY_ID: {"stale_after_s": 3600, "on_stale": "read"}}},
        written_at=written_at,
    )
    _write_snapshot_copy(
        snapshot_root, OVERLAY_ID, SETTINGS_DOCUMENT, written_at=written_at
    )


class _RaisingDeclaredStore:
    async def read_current(self, *args, **kwargs):
        raise NodeOverlayError("declared store unavailable")


class _FakeReceiptSource:
    def __init__(self, result, unread_cause: str = ""):
        self._result = result
        self.unread_cause = unread_cause

    def read(self):
        return self._result


def test_running_build_one_ready_pod_matching_rolled_row_and_held_commit(tmp_path):
    clone, commit = _make_clone(tmp_path)
    tag = f"20261225T001201Z-{commit[:8]}"
    reader = RunningBuildReceipts(
        settings=_settings,
        rows=_rows_for(tag),
        clone=clone,
        rows_lane="lab-rollout",
        run=_fake_run([_pod(tag)]),
    )

    result = reader.read()

    assert result is not None
    assert len(result) == 1
    assert result[0].kind == EnumRuntimeReceiptKind.DEPLOY_AGENT_INSTANCE
    assert result[0].passed is True
    assert result[0].revision == commit
    assert len(result[0].revision) == 40
    assert result[0].host == "dev-ns/runtime"


def test_running_build_no_roll_row_gives_no_receipt(tmp_path):
    clone, commit = _make_clone(tmp_path)
    tag = f"20261225T001201Z-{commit[:8]}"

    def _no_rows(since):
        return []

    reader = RunningBuildReceipts(
        settings=_settings,
        rows=_no_rows,
        clone=clone,
        rows_lane="lab-rollout",
        run=_fake_run([_pod(tag)]),
    )

    assert reader.read() == ()


def test_running_build_newer_rolled_back_row_gives_no_receipt(tmp_path):
    clone, commit = _make_clone(tmp_path)
    tag = f"20261225T001201Z-{commit[:8]}"

    def _rows(since):
        return [
            "2026-12-25T01:17:02Z | STATUS | lane=lab-rollout | namespace=dev-ns "
            f"| from_tag=a | to_tag={tag} | verdict=rolled | text",
            "2026-12-25T01:18:02Z | STATUS | lane=lab-rollout | namespace=dev-ns "
            f"| from_tag={tag} | to_tag={tag} | verdict=rolled_back | text",
        ]

    reader = RunningBuildReceipts(
        settings=_settings,
        rows=_rows,
        clone=clone,
        rows_lane="lab-rollout",
        run=_fake_run([_pod(tag)]),
    )

    assert reader.read() == ()


@pytest.mark.parametrize("case", ["zero", "two", "not_ready"])
def test_running_build_pod_count_or_readiness_gives_no_receipt(tmp_path, case):
    clone, commit = _make_clone(tmp_path)
    tag = f"20261225T001201Z-{commit[:8]}"
    if case == "zero":
        items = []
    elif case == "two":
        items = [_pod(tag), _pod(tag)]
    else:
        items = [_pod(tag, ready=False)]

    reader = RunningBuildReceipts(
        settings=_settings,
        rows=_rows_for(tag),
        clone=clone,
        rows_lane="lab-rollout",
        run=_fake_run(items),
    )

    assert reader.read() == ()


def test_running_build_tag_with_no_commit_gives_no_receipt(tmp_path):
    clone, _commit = _make_clone(tmp_path)
    tag = "20261225T001201Z-latest"
    reader = RunningBuildReceipts(
        settings=_settings,
        rows=_rows_for(tag),
        clone=clone,
        rows_lane="lab-rollout",
        run=_fake_run([_pod(tag)]),
    )

    assert reader.read() == ()


def test_running_build_clone_not_holding_commit_gives_no_receipt(tmp_path):
    clone, _commit = _make_clone(tmp_path)
    tag = "20261225T001201Z-ffffffff"
    reader = RunningBuildReceipts(
        settings=_settings,
        rows=_rows_for(tag),
        clone=clone,
        rows_lane="lab-rollout",
        run=_fake_run([_pod(tag)]),
    )

    assert reader.read() == ()


def test_running_build_command_exit_one_is_unread(tmp_path):
    clone, commit = _make_clone(tmp_path)
    tag = f"20261225T001201Z-{commit[:8]}"

    def _failing_run(argv, timeout_s):
        return subprocess.CompletedProcess(list(argv), 1, stdout="", stderr="boom")

    reader = RunningBuildReceipts(
        settings=_settings,
        rows=_rows_for(tag),
        clone=clone,
        rows_lane="lab-rollout",
        run=_failing_run,
    )

    assert reader.read() is None
    assert "exited 1" in reader.unread_cause


def test_running_build_rows_unreadable_is_unread(tmp_path):
    clone, commit = _make_clone(tmp_path)
    tag = f"20261225T001201Z-{commit[:8]}"

    def _raising_rows(since):
        raise LedgerRowsUnreadableError("ledger unreadable")

    reader = RunningBuildReceipts(
        settings=_settings,
        rows=_raising_rows,
        clone=clone,
        rows_lane="lab-rollout",
        run=_fake_run([_pod(tag)]),
    )

    assert reader.read() is None


def test_running_build_declared_store_error_is_unread_and_kept_copy_not_used(tmp_path):
    snapshot_root = tmp_path / "snapshots"
    _write_keep_list_and_settings(snapshot_root, written_at=NOW - timedelta(minutes=1))

    with pytest.raises(RunningBuildUnreadError):
        read_running_build_settings(
            OVERLAY_ID,
            _RaisingDeclaredStore(),
            now=NOW,
            environ={},
            snapshot_root=str(snapshot_root),
        )


def test_running_build_no_store_and_no_copy_is_unread(tmp_path):
    with pytest.raises(RunningBuildUnreadError):
        read_running_build_settings(
            OVERLAY_ID,
            None,
            now=NOW,
            environ={},
            snapshot_root=str(tmp_path / "snapshots"),
        )


def test_running_build_stale_copy_is_unread(tmp_path):
    snapshot_root = tmp_path / "snapshots"
    _write_keep_list_and_settings(snapshot_root, written_at=NOW - timedelta(hours=2))

    with pytest.raises(RunningBuildUnreadError):
        read_running_build_settings(
            OVERLAY_ID,
            None,
            now=NOW,
            environ={},
            snapshot_root=str(snapshot_root),
        )


def test_running_build_fresh_copy_is_read(tmp_path):
    snapshot_root = tmp_path / "snapshots"
    _write_keep_list_and_settings(snapshot_root, written_at=NOW - timedelta(minutes=1))

    settings = read_running_build_settings(
        OVERLAY_ID,
        None,
        now=NOW,
        environ={},
        snapshot_root=str(snapshot_root),
    )

    assert settings.namespace == "dev-ns"
    assert settings.deployment == "runtime"
    assert settings.kubectl_command == ("kubectl",)
    assert settings.timeout_seconds == 5


def test_running_build_joined_both_unread_keeps_both_causes():
    joined = JoinedRuntimeReceipts(
        _FakeReceiptSource(None, "first cause"),
        _FakeReceiptSource(None, "second cause"),
    )

    assert joined.read() is None
    assert joined.unread_cause == "first cause; second cause"


def test_running_build_joined_one_receipt_and_one_unread_returns_receipt():
    receipt = ModelRuntimeReceipt(
        kind=EnumRuntimeReceiptKind.DEPLOY_AGENT_INSTANCE,
        passed=True,
        revision="a" * 40,
        host="dev-ns/runtime",
    )
    joined = JoinedRuntimeReceipts(
        _FakeReceiptSource((receipt,), ""),
        _FakeReceiptSource(None, "other unread"),
    )

    assert joined.read() == (receipt,)


def test_running_build_joined_empty_and_unread_is_unread():
    joined = JoinedRuntimeReceipts(
        _FakeReceiptSource((), ""),
        _FakeReceiptSource(None, "unread cause"),
    )

    assert joined.read() is None


def test_running_build_roll_row_of_another_namespace_is_not_read(
    tmp_path: Path,
) -> None:
    clone, commit = _make_clone(tmp_path)
    tag = f"20261225T001201Z-{commit[:8]}"

    def _rows(since: datetime) -> list[str]:
        return [
            "2026-12-25T01:17:02Z | STATUS | lane=lab-rollout | namespace=other-ns "
            f"| from_tag=a | to_tag={tag} | verdict=rolled | text"
        ]

    reader = RunningBuildReceipts(
        settings=_settings,
        rows=_rows,
        clone=clone,
        rows_lane="lab-rollout",
        run=_fake_run([_pod(tag)]),
    )

    assert reader.read() == ()
    assert "no roll row" in reader.unread_cause


def test_running_build_rows_are_read_from_the_build_time_in_the_tag(
    tmp_path: Path,
) -> None:
    clone, commit = _make_clone(tmp_path)
    tag = f"20261225T001201Z-{commit[:8]}"
    asked: list[datetime] = []

    def _rows(since: datetime) -> list[str]:
        asked.append(since)
        return []

    RunningBuildReceipts(
        settings=_settings,
        rows=_rows,
        clone=clone,
        rows_lane="lab-rollout",
        run=_fake_run([_pod(tag)]),
    ).read()

    assert asked == [datetime(2026, 12, 25, 0, 12, 1, tzinfo=UTC)]
