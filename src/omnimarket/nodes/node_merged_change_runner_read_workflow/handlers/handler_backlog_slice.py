# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The backlog slice of one windowed read: merges at or before the previous build that no reading shows running.

A read of the merges inside one dev-build window never reaches a merge that landed before the window, so a merge that
read NOT RUNNING or was never read stays so. Each windowed read therefore also takes the ``backlog_slice`` such merges
that were read least recently (never read first, then oldest merge), each published with the read's own time, so a
merge that stays unread rotates to the back and the slice visits every merge in turn. A merge of a repository with no reader reads UNREAD with its cause.
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from omnimarket.handlers.floor_projection import fold_publications
from omnimarket.models.floor_projection import (
    ModelFloorProjectionEnvelope,
    ModelFloorProjectionReadOverlay,
)
from omnimarket.models.integration_reading import ModelIntegrationProjection
from omnimarket.models.model_merged_change_reading import ModelMcrChange
from omnimarket.nodes.node_floor_projection_read_effect.runtime_floor_projection_read import (
    build_source,
)
from omnimarket.nodes.node_merged_change_runner_read_workflow.models.model_runner_read import (
    ModelMergeFacts,
    ModelRunnerSelectedLine,
)

logger = logging.getLogger(__name__)
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

# One projection row as the backlog reads it: the state, the merge time, the title and the time it was last read.
ProjectionRows = Mapping[str, tuple[str, datetime, str, datetime]]


def step_argv(template: list[str]) -> tuple[str, ...]:
    return tuple(sys.executable if part == "{python}" else part for part in template)


def resolve_merge_shas(
    cfg: dict[str, Any], changes: tuple[ModelMcrChange, ...]
) -> tuple[ModelMcrChange, ...]:
    argv = [*step_argv(cfg["steps"]["read_line"]), "--resolve-only"]
    for change in changes:
        argv.extend(("--change", f"{change.repo}#{change.number}"))
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            timeout=int(cfg["step_timeout_seconds"]),
            check=True,
        )
        resolved = TypeAdapter(tuple[ModelMcrChange, ...]).validate_json(proc.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise RuntimeError(f"merge resolution failed: {type(exc).__name__}") from exc
    if [(c.repo, c.number) for c in changes] != [(c.repo, c.number) for c in resolved]:
        raise RuntimeError("merge resolution returned different runner rows")
    return resolved


def merge_facts(home: Path, repo: str, sha: str, timeout: int) -> ModelMergeFacts:
    """The merge commit's subject and commit time from the canonical clone; empty when either cannot be read."""
    if not sha:
        return ModelMergeFacts()
    try:
        proc = subprocess.run(
            ["git", "-C", str(home / repo), "log", "-1", "--format=%cI%x00%s", sha],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ModelMergeFacts()
    stamp, _, subject = proc.stdout.strip().partition("\x00")
    if proc.returncode != 0 or not stamp:
        return ModelMergeFacts()
    return ModelMergeFacts(
        title=subject, merged_at=datetime.fromisoformat(stamp).astimezone(UTC)
    )


async def _latest_snapshot(
    cfg: Mapping[str, Any],
    overlay: ModelFloorProjectionReadOverlay,
    environ: Mapping[str, str],
) -> bytes | None:
    spec = cfg["backlog"]
    source = build_source(overlay, environ, str(spec["group_prefix"]))
    folded = fold_publications(
        await source.publications(str(spec["topic"])), str(spec["projection_id"])
    )
    if folded.unparsable:
        raise ValueError(f"{folded.unparsable} publications are not envelopes")
    if folded.incomplete:
        raise ValueError(folded.incomplete)
    latest = folded.envelope
    return None if latest is None else latest.model_dump_json().encode()


def projection_rows(
    cfg: Mapping[str, Any],
    overlay: ModelFloorProjectionReadOverlay,
    environ: Mapping[str, str],
) -> ProjectionRows | None:
    """The newest reading of each change on the integration projection; None when the projection cannot be read."""
    try:
        raw = asyncio.run(_latest_snapshot(cfg, overlay, environ))
        if raw is None:
            return None
        envelope = ModelFloorProjectionEnvelope.model_validate_json(raw)
        projection = ModelIntegrationProjection.model_validate(envelope.payload)
    except Exception as exc:
        logger.warning("Integration projection unread: %s: %s", type(exc).__name__, exc)
        return None
    return {
        key: (str(row.state), row.merged_at, row.title, row.read_at)
        for key, row in projection.rows.items()
    }


def backlog_lines(
    cfg: Mapping[str, Any],
    home: Path,
    boundary: datetime,
    as_of: datetime,
    *,
    rows: ProjectionRows | None,
    declared: Mapping[str, ModelRunnerSelectedLine],
    listing: Callable[..., Sequence[Any]],
    derive: Callable[..., Sequence[ModelRunnerSelectedLine]],
) -> tuple[ModelRunnerSelectedLine, ...]:
    """The ``backlog_slice`` least recently read merges at or before ``boundary`` whose newest reading is not running.

    ``declared`` holds the overlay rows resolved to their merge (no window bound). ``derive`` reads the registry
    repository's merges by key. Every line carries ``as_of`` as its read time.
    """
    size = int(cfg["backlog_slice"])
    if size < 1 or rows is None:
        return ()
    derived_cfg = cfg["derived_lines"]
    repo = str(derived_cfg["repo"])
    running = str(cfg["backlog"]["running_state"])
    open_merges = {
        key: (merged_at, title)
        for key, (state, merged_at, title, _read_at) in rows.items()
        if state != running and merged_at <= boundary
    }
    last_read = {key: row[3] for key, row in rows.items()}
    for change in listing(
        home,
        repo,
        ref=str(derived_cfg["ref"]),
        since=EPOCH,
        until=boundary,
        timeout=int(cfg["git_timeout_seconds"]) * 6,
    ):
        if change.key not in rows and change.merged_at is not None:
            open_merges[change.key] = (change.merged_at, change.title)
    chosen = sorted(
        open_merges,
        key=lambda key: (last_read.get(key, EPOCH), open_merges[key][0], key),
    )[:size]
    registry = frozenset(key for key in chosen if key.rpartition("#")[0] == repo)
    derived = {line.key: line for line in derive(registry, boundary) if registry}
    out: list[ModelRunnerSelectedLine] = []
    for key in chosen:
        found = declared.get(key) or derived.get(key)
        if found is None:
            name, _, number = key.rpartition("#")
            merged_at, title = open_merges[key]
            found = ModelRunnerSelectedLine(
                repo=name,
                number=int(number),
                merge=ModelMergeFacts(title=title, merged_at=merged_at),
                unread_cause=str(cfg["backlog"]["unread_cause"]),
            )
        if found.derived_outcome is not None:
            found = found.model_copy(
                update={
                    "derived_outcome": found.derived_outcome.model_copy(
                        update={"read_at": as_of}
                    )
                }
            )
        out.append(found)
    return tuple(out)


class HandlerBacklogSlice:
    """Contract binding for the backlog slice read.

    The slice runs inside the runner-read runtime, which calls ``backlog_lines`` with the projection rows and
    the registry clone. A runtime dispatch carries neither, so it is refused loudly.
    """

    def handle(self, request: ModelMcrChange) -> ModelRunnerSelectedLine:
        raise RuntimeError(
            "The backlog slice is read inside the runner-read runtime; "
            "it has no runtime-dispatched form"
        )
