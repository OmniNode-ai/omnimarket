# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Seam: the cold store class moves old files to an external volume, copy then verify then manifest then delete.

Every test has its control: the same tree with a target set moves the old file, so a zero count is not a missing glob.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention import (
    HandlerHostRetention,
)
from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_cold_store import (
    ColdStoreIO,
    copy_file,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelHostRetentionRequest,
    ModelHostRetentionResult,
)
from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    DAY,
    NOW,
    age,
    make_ports,
    overlay_file,
)

pytestmark = pytest.mark.unit


def write(path: Path, data: bytes, *, days: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    age(path, days)
    return path


def cold_fields(
    source_root: Path,
    target: Path | None,
    *,
    exclude: tuple[str, ...] = (),
    min_age_days: float = 30,
) -> dict[str, Any]:
    store: dict[str, Any] = {
        "sources": [
            {
                "name": "hooks",
                "glob": f"{source_root}/**",
                "min_age_days": min_age_days,
                "exclude": list(exclude),
            }
        ]
    }
    if target is not None:
        store["archive_target"] = str(target)
    return {"cold_store": store}


def run_cold(
    tmp_path: Path,
    fields: dict[str, Any],
    *,
    dry_run: bool = False,
    io: ColdStoreIO | None = None,
) -> ModelHostRetentionResult:
    handler = HandlerHostRetention(
        now=lambda: NOW, ports=make_ports(), cold_store_io=io
    )
    return handler.handle(
        ModelHostRetentionRequest(
            host_name="pool-a",
            overlay_file=overlay_file(tmp_path, **fields),
            dry_run=dry_run,
            classes=("cold_store",),
        )
    )


@pytest.fixture
def tree(tmp_path: Path) -> tuple[Path, Path]:
    source = tmp_path / "state"
    target = tmp_path / "ColdStore"
    target.mkdir()
    return source, target


def test_order_copy_verify_manifest_then_delete_the_source(
    tmp_path: Path, tree: tuple[Path, Path]
) -> None:
    source, target = tree
    old = write(source / "journal" / "a.jsonl", b"old-bytes", days=40)
    events: list[str] = []

    def copy(src: Path, dest: Path) -> None:
        assert src.exists()
        events.append("copy")
        copy_file(src, dest)

    def sha(path: Path) -> str:
        events.append(
            f"sha:{'target' if str(path).startswith(str(target)) else 'source'}"
        )
        return hashlib.sha256(path.read_bytes()).hexdigest()

    result = run_cold(tmp_path, cold_fields(source, target), io=ColdStoreIO(copy, sha))
    assert result.status == "ok"
    assert not old.exists(), "the source goes after the copy is verified"
    # the source is hashed, copied, then the copy on the target is hashed
    assert events == ["sha:source", "copy", "sha:target"]
    moved = target / "pool-a" / "hooks" / str(old).lstrip("/")
    assert moved.read_bytes() == b"old-bytes"
    lines = (target / "pool-a" / "manifest.jsonl").read_text().splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["source_path"] == str(old)
    assert record["size"] == len(b"old-bytes")
    assert record["sha256"] == hashlib.sha256(b"old-bytes").hexdigest()
    assert record["archived_at"].endswith("Z")
    (totals,) = result.totals
    assert (totals.removed_count, totals.archived_count) == (1, 1)


def test_a_failed_verify_deletes_nothing(
    tmp_path: Path, tree: tuple[Path, Path]
) -> None:
    source, target = tree
    old = write(source / "a.jsonl", b"precious", days=40)

    def corrupting_copy(src: Path, dest: Path) -> None:
        copy_file(src, dest)
        dest.write_bytes(b"corrupt!")

    result = run_cold(
        tmp_path,
        cold_fields(source, target),
        io=ColdStoreIO(corrupting_copy),
    )
    assert old.read_bytes() == b"precious", "a failed verify keeps the source"
    assert not list((target / "pool-a").rglob("a.jsonl*")), "the bad copy is removed"
    assert not (target / "pool-a" / "manifest.jsonl").exists()
    assert any(k.reason == "verify_failed" for k in result.kept)
    assert result.errors


def test_a_copy_that_raises_deletes_nothing(
    tmp_path: Path, tree: tuple[Path, Path]
) -> None:
    source, target = tree
    old = write(source / "a.jsonl", b"precious", days=40)

    def failing_copy(src: Path, dest: Path) -> None:
        raise OSError(28, "No space left on device")

    result = run_cold(
        tmp_path, cold_fields(source, target), io=ColdStoreIO(failing_copy)
    )
    assert old.exists()
    assert result.errors


def test_age_bound_moves_old_and_keeps_new_and_at_the_bound(
    tmp_path: Path, tree: tuple[Path, Path]
) -> None:
    source, target = tree
    old = write(source / "old", b"1", days=31)
    edge = write(source / "edge", b"2", days=30)
    new = write(source / "new", b"3", days=29)
    result = run_cold(tmp_path, cold_fields(source, target))
    assert not old.exists()
    assert edge.exists()
    assert new.exists()
    assert {k.reason for k in result.kept} == {"too_new"}


def test_excluded_and_protected_paths_are_never_moved(
    tmp_path: Path, tree: tuple[Path, Path]
) -> None:
    source, target = tree
    live = write(source / "ledger" / "rolling_work_ledger.md", b"live", days=90)
    cred = write(source / "creds" / "service-credentials.json", b"k", days=90)
    key = write(source / "x" / "id_ed25519", b"k", days=90)
    git = write(source / "clone" / ".git" / "config", b"g", days=90)
    keep = write(source / "pinned" / "keep.log", b"p", days=90)
    roll = write(source / "ledger" / "ledger_2026-10-12-split.md", b"r", days=90)
    result = run_cold(
        tmp_path,
        cold_fields(source, target, exclude=(f"{source}/pinned/*",)),
    )
    for path in (live, cred, key, git, keep):
        assert path.exists(), path
    assert not roll.exists(), "control: an old ledger roll is moved"
    reasons = {Path(k.path).name: k.reason for k in result.kept}
    assert reasons["keep.log"] == "excluded"
    assert reasons["rolling_work_ledger.md"] == "protected"
    assert reasons["config"] == "protected"
    assert reasons["service-credentials.json"] == "protected"


def test_symlinks_are_skipped_and_their_target_survives(
    tmp_path: Path, tree: tuple[Path, Path]
) -> None:
    source, target = tree
    real = write(tmp_path / "outside" / "real.txt", b"real", days=90)
    (source).mkdir(exist_ok=True)
    link = source / "link"
    link.symlink_to(real)
    os.utime(link, (NOW - 90 * DAY,) * 2, follow_symlinks=False)
    run_cold(tmp_path, cold_fields(source, target))
    assert link.is_symlink()
    assert real.exists()


def test_dry_run_reports_count_and_bytes_per_source_and_changes_nothing(
    tmp_path: Path, tree: tuple[Path, Path]
) -> None:
    source, target = tree
    a = write(source / "a", b"x" * 100, days=40)
    b = write(source / "b", b"y" * 50, days=40)
    write(source / "c", b"z", days=1)
    result = run_cold(tmp_path, cold_fields(source, target), dry_run=True)
    assert a.exists()
    assert b.exists()
    assert list(target.iterdir()) == []
    (totals,) = result.totals
    assert totals.class_name == "cold-store:hooks"
    assert (totals.would_remove_count, totals.would_remove_bytes) == (2, 150)
    assert totals.removed_count == 0


def test_an_unset_target_is_a_dry_run(tmp_path: Path, tree: tuple[Path, Path]) -> None:
    source, target = tree
    old = write(source / "a", b"x" * 10, days=40)
    result = run_cold(tmp_path, cold_fields(source, None))
    assert old.exists()
    (totals,) = result.totals
    assert (totals.would_remove_count, totals.would_remove_bytes) == (1, 10)
    assert totals.removed_count == 0
    assert list(target.iterdir()) == []


def test_a_target_that_is_not_mounted_moves_nothing(tmp_path: Path) -> None:
    source = tmp_path / "state"
    old = write(source / "a", b"x", days=40)
    missing = tmp_path / "Volumes" / "ColdStore"
    result = run_cold(tmp_path, cold_fields(source, missing))
    assert old.exists()
    assert not missing.exists(), "the volume folder is never created"
    assert any("not an existing folder" in e for e in result.errors)


def test_a_target_inside_a_source_is_refused(tmp_path: Path) -> None:
    source = tmp_path / "state"
    target = source / "cold"
    target.mkdir(parents=True)
    result = run_cold(tmp_path, cold_fields(source, target))
    assert result.status == "refused"
    assert "sits inside" in result.refusals[0]


def test_an_age_bound_below_the_contract_minimum_is_refused(
    tmp_path: Path, tree: tuple[Path, Path]
) -> None:
    source, target = tree
    result = run_cold(tmp_path, cold_fields(source, target, min_age_days=0.5))
    assert result.status == "refused"
