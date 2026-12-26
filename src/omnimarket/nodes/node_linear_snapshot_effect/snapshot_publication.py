# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Coordinate local Linear publications and bind each v1 state to the exact payload."""

from __future__ import annotations

import contextlib
import fcntl
import json
import re
import stat
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from omnimarket.models.model_linear_snapshot import (
    ModelLinearSnapshot,
)
from omnimarket.nodes.node_linear_snapshot_effect.models.model_linear_snapshot import (
    ModelGenerationProof,
    ModelLinearSnapshotState,
)

SNAPSHOT_FILE = re.compile(r"^linear-(\d{4}-\d{2}-\d{2})\.json$")
PROOF_FILE = ".linear-generation-v1.json"
STATE_FILE = "linear-snapshot-state.json"


def file_signature(path: Path) -> tuple[int, ...]:
    """Detect replacement and edits without treating reads as writes."""
    meta = path.lstat()
    if not stat.S_ISREG(meta.st_mode):
        raise ValueError("expected a regular snapshot file")
    return meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns, meta.st_ctime_ns


def optional_signature(path: Path) -> tuple[int, ...] | None:
    try:
        return file_signature(path)
    except FileNotFoundError:
        return None


def matches_generation(path: Path, state: bytes, payload: bytes) -> bool:
    """For legacy publishers without proofs, refuse status older than its data."""
    proof_path = path.with_name(PROOF_FILE)
    before = optional_signature(proof_path)
    if before is None:
        return path.with_name(STATE_FILE).stat().st_mtime_ns >= path.stat().st_mtime_ns
    try:
        proof = ModelGenerationProof.model_validate_json(proof_path.read_bytes())
    except ValidationError:
        return False
    return before == file_signature(
        proof_path
    ) and proof == ModelGenerationProof.from_bytes(state, payload)


def iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def load_state(out_dir: Path) -> ModelLinearSnapshotState | None:
    try:
        return ModelLinearSnapshotState.model_validate_json(
            (out_dir / STATE_FILE).read_text(encoding="utf-8")
        )
    except (OSError, ValidationError):
        return None


def has_ancestors(path: Path) -> bool:
    """Whether the snapshot file carries the `ancestors` key (a file written before the key existed does not)."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(doc, dict) and "ancestors" in doc


def _load_base(out_dir: Path, date: str) -> tuple[Path, ModelLinearSnapshot] | None:
    """The newest snapshot file dated ``date`` or earlier, when it reads back as the typed model."""
    try:
        names = sorted(
            (m.group(1), m.group(0))
            for m in (SNAPSHOT_FILE.match(n.name) for n in out_dir.iterdir())
            if m
        )
    except OSError:
        return None
    dated = [name for day, name in names if day <= date]
    if not dated:
        return None
    path = out_dir / dated[-1]
    try:
        return path, ModelLinearSnapshot.model_validate_json(
            path.read_text(encoding="utf-8")
        )
    except (OSError, ValidationError):
        return None


@contextlib.contextmanager
def lock(directory: Path) -> Iterator[None]:
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / ".linear-publication.lock").open("ab") as token:
        fcntl.flock(token, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(token, fcntl.LOCK_UN)


def generation(directory: Path) -> dict[str, tuple[int, ...]]:
    """File identity distinguishes repeated identical publications within one second."""
    return {
        p.name: file_signature(p)
        for p in directory.iterdir()
        if p.name in (STATE_FILE, PROOF_FILE) or SNAPSHOT_FILE.fullmatch(p.name)
    }


def confirmed_base(
    out_dir: Path,
    date: str,
    state: ModelLinearSnapshotState | None,
) -> tuple[Path, ModelLinearSnapshot] | None:
    base = _load_base(out_dir, date)
    if base is None:
        return None
    if state is None:
        if (out_dir / STATE_FILE).exists() or (out_dir / PROOF_FILE).exists():
            return None
        return base
    if state.last_attempt_status == "failed":
        return None
    if not matches_generation(
        base[0], (out_dir / STATE_FILE).read_bytes(), base[0].read_bytes()
    ):
        return None
    return base


def failure_marker(
    state: ModelLinearSnapshotState | None, started: datetime, reason: str
) -> str:
    """Retain the previous good observation while preventing any incremental merge."""
    epoch = datetime.fromtimestamp(0, UTC)
    good = parse_iso(state.last_good_read_at) if state else epoch
    return ModelLinearSnapshotState(
        last_attempt_status="failed",
        last_attempt_reason=reason,
        last_good_read_at=iso(good),
        last_attempt_at=iso(started),
        last_full_read_at=iso(epoch),
        age_s=max(0, int((started - good).total_seconds())),
    ).model_dump_json(by_alias=True)


def record(
    write: Callable[[Path, str], None],
    out_dir: Path,
    state: ModelLinearSnapshotState | None,
    started: datetime,
    unrecorded: datetime,
    status: str,
    reason: str,
    *,
    good_at: datetime | None = None,
    full_at: datetime | None = None,
    payload: bytes | None = None,
) -> None:
    """Publish the v1 state last, after checking the matching proof."""
    good = good_at or (parse_iso(state.last_good_read_at) if state else unrecorded)
    full = full_at or (parse_iso(state.last_full_read_at) if state else unrecorded)
    age = max(0, int((started - good).total_seconds()))
    sidecar = ModelLinearSnapshotState.model_validate(
        {
            "last_good_read_at": iso(good),
            "last_full_read_at": iso(full),
            "last_attempt_at": iso(started),
            "last_attempt_status": status,
            "last_attempt_reason": reason,
            "age_s": age,
        }
    )
    text = sidecar.model_dump_json(by_alias=True)
    try:
        if payload is not None:
            proof = ModelGenerationProof.from_bytes(
                text.encode(), payload
            ).model_dump_json()
            write(out_dir / PROOF_FILE, proof)
            if (out_dir / PROOF_FILE).read_bytes() != proof.encode():
                raise OSError("proof confirmation failed")
        write(out_dir / STATE_FILE, text)
        if (out_dir / STATE_FILE).read_bytes() != text.encode():
            raise OSError("state confirmation failed")
    except OSError:
        # The v1 reader can resume from any state carrying a full watermark.
        # On interrupted publication force a full refresh without certifying new data.
        with contextlib.suppress(OSError):
            write(
                out_dir / STATE_FILE,
                failure_marker(state, started, "publication failed"),
            )
        raise


def incremental(
    *,
    complete: bool,
    previous: str,
    full: datetime,
    good: datetime,
    attempt: datetime,
    started: datetime,
    interval: int,
) -> bool:
    """An interrupted or incomplete generation must be rebuilt in full."""
    return (
        complete
        and previous in ("written", "stale")
        and full.timestamp() > 0
        and full <= good <= attempt <= started
        and (started - full).total_seconds() < interval
    )
