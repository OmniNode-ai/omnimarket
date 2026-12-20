# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Seam: a plain-delete run-folder class that keeps a lane's small evidence files before the folder goes (OMN-27964).

A pool host's second data volume holds thousands of lane run folders of about 290 MB each, and archiving each whole could not keep up
with the lanes. The operator's consent names the run folders of ended lanes removable, so the class deletes them plain, but first
copies the lane's small evidence files (declared as ``evidence_globs``, at most ``evidence_max_bytes`` in all) under the archive
root, read back by checksum. A copy that fails keeps the folder; a secret-named file, a symlink and a file past the byte bound are
never copied; with no archive root the folder is kept. Every control is the same class without the declaration.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_ports import (
    ProcessReferences,
    copy_evidence,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelAgeClass,
)
from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    FakeArchive,
    entry,
    make_ports,
    run,
)

pytestmark = pytest.mark.unit

CONSENT = "OPERATOR-CONSENT 2026-11-29T23:09:21Z"
GLOBS = ("run.out", "run.rc", "*.pr-body.md", "pr-body.md")


def evidence_class(root: Path, **fields: Any) -> dict[str, Any]:
    return {
        "name": "lane-runs",
        "kind": "lane_results",
        "root": str(root),
        "keep_days": 3,
        "plain_delete_consent": CONSENT,
        "evidence_globs": list(GLOBS),
        **fields,
    }


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def lane_folder(root: Path, name: str, *, days: float = 5) -> Path:
    folder = entry(root, name, days=days)
    (folder / "run.out").write_bytes(b"lane log " * 100)
    (folder / "run.rc").write_text("0")
    (folder / "lane.pr-body.md").write_text("body")
    (folder / "store-secrets.env").write_text("PLACEHOLDER=1")
    return folder


# ------------------------------------------------------------------------ the model


def test_evidence_globs_need_the_plain_delete_declaration() -> None:
    fields = evidence_class(Path("/x/runs"))
    assert ModelAgeClass.model_validate(fields).evidence_globs == GLOBS
    for bad in (
        {k: v for k, v in fields.items() if k != "plain_delete_consent"},
        {**fields, "evidence_globs": ["../x"]},
        {**fields, "evidence_globs": ["/etc/passwd"]},
        {**fields, "evidence_max_bytes": 0},
    ):
        with pytest.raises(ValidationError):
            ModelAgeClass.model_validate(bad)


# ----------------------------------------------------------------- the copy function


def test_copy_evidence_copies_declared_files_and_leaves_out_secrets_and_links(
    tmp_path: Path,
) -> None:
    source = lane_folder(tmp_path / "runs", "lane-a")
    (source / "run.out.link").symlink_to(source / "run.out")
    (source / "pr-body.md").symlink_to("/etc/hostname")
    dest = tmp_path / "archive" / "lane-a.evidence"

    copied = copy_evidence(source, dest, (*GLOBS, "*.env", "run.out.link"), 5_000_000)

    assert sorted(p.name for p in dest.iterdir()) == [
        "lane.pr-body.md",
        "run.out",
        "run.rc",
    ]
    assert copied == sum(p.stat().st_size for p in dest.iterdir())
    for name in ("run.out", "run.rc", "lane.pr-body.md"):
        assert sha(dest / name) == sha(source / name)


def test_copy_evidence_skips_a_file_that_would_pass_the_byte_bound(
    tmp_path: Path,
) -> None:
    source = tmp_path / "runs" / "lane-b"
    source.mkdir(parents=True)
    (source / "run.out").write_bytes(b"x" * 600)
    (source / "run.rc").write_text("0")
    dest = tmp_path / "archive" / "lane-b.evidence"

    copied = copy_evidence(source, dest, GLOBS, 100)

    assert [p.name for p in dest.iterdir()] == ["run.rc"]
    assert copied == 1


# ---------------------------------------------------------------- through the pass


def test_pass_copies_evidence_then_removes_the_old_run_folder_only(
    tmp_path: Path,
) -> None:
    root = tmp_path / "runs"
    root.mkdir()
    old = lane_folder(root, "lane-old")
    new = lane_folder(root, "lane-new", days=1)
    held = lane_folder(root, "lane-held")
    archive_root = tmp_path / "archive"
    archive_root.mkdir()
    refs = ProcessReferences(directories=[held / "deeper"], blobs=[])

    result = run(
        tmp_path,
        {"age_classes": [evidence_class(root)]},
        ports=make_ports(archive=FakeArchive(archive_root)),
        refs=refs,
    )

    assert result.status == "ok", (result.refusals, result.errors)
    assert not old.exists()
    assert new.exists(), "a folder newer than keep_days is kept"
    assert held.exists(), "a folder a live process holds is kept"
    saved = archive_root / "pool-a" / "lane-runs" / "lane-old.evidence"
    assert sorted(p.name for p in saved.iterdir()) == [
        "lane.pr-body.md",
        "run.out",
        "run.rc",
    ]
    assert not (archive_root / "pool-a" / "lane-runs" / "lane-new.evidence").exists()


def test_pass_keeps_the_folder_when_the_evidence_copy_fails(tmp_path: Path) -> None:
    root = tmp_path / "runs"
    root.mkdir()
    old = lane_folder(root, "lane-old")
    archive_root = tmp_path / "archive"
    archive_root.mkdir()

    class FailingArchive(FakeArchive):
        def save_evidence(self, *args: Any) -> int:
            raise OSError("copy refused")

    result = run(
        tmp_path,
        {"age_classes": [evidence_class(root)]},
        ports=make_ports(archive=FailingArchive(archive_root)),
    )

    assert old.exists()
    assert any("copy refused" in error for error in result.errors), result.errors


def test_pass_keeps_every_folder_when_there_is_no_archive_root(tmp_path: Path) -> None:
    root = tmp_path / "runs"
    root.mkdir()
    old = lane_folder(root, "lane-old")

    result = run(
        tmp_path,
        {"age_classes": [evidence_class(root)]},
        ports=make_ports(archive=FakeArchive(None)),
    )

    assert old.exists()
    assert {k.reason for k in result.kept} == {"archive_unavailable"}


def test_dry_run_copies_nothing_and_removes_nothing(tmp_path: Path) -> None:
    root = tmp_path / "runs"
    root.mkdir()
    old = lane_folder(root, "lane-old")
    archive_root = tmp_path / "archive"
    archive_root.mkdir()

    result = run(
        tmp_path,
        {"age_classes": [evidence_class(root)]},
        ports=make_ports(archive=FakeArchive(archive_root)),
        dry_run=True,
    )

    assert old.exists()
    assert list(archive_root.iterdir()) == []
    assert [item.path for item in result.items] == [str(old)]


def test_control_without_the_declaration_the_folder_goes_with_no_copy(
    tmp_path: Path,
) -> None:
    root = tmp_path / "runs"
    root.mkdir()
    old = lane_folder(root, "lane-old")
    archive_root = tmp_path / "archive"
    archive_root.mkdir()

    run(
        tmp_path,
        {"age_classes": [evidence_class(root, evidence_globs=[])]},
        ports=make_ports(archive=FakeArchive(archive_root)),
    )

    assert not old.exists()
    assert list(archive_root.iterdir()) == []
