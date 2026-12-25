# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Derive the line of a merged change that has no runner overlay row, from the node contracts its merge touched.

A merge whose changed paths include ``src/omnimarket/nodes/<node>/`` reads the kind of that node's contract: schedule
when it subscribes the runtime tick, topic when it subscribes any other topic, route when it subscribes nothing, and
library when the contract is absent. An overlay row for the same change wins. A merge that touches no node path is the
typed ``no_node_in_change`` state. A derived node in the runtime's lazy_start dormant set with no ``smoke_request`` is
NOT_RUNNING with gap class ``needs_reader`` (missing step ``needs_trigger``): nothing sends its first request. Everything here is read only.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from omnimarket.models.model_merged_change_reading import ModelMcrReading
from omnimarket.nodes.node_merged_change_runner_read_workflow.models.model_runner_read import (
    ModelChangedPaths,
    ModelDerivedLine,
    ModelDerivedRunEvidence,
    ModelRunnerLineOutcome,
)

SOURCE_OVERLAY = "overlay"
SOURCE_DERIVED = "derived"
SOURCE_NO_NODE = "no_node_in_change"
GAP_NEEDS_READER = "needs_reader"
MISSING_NEEDS_TRIGGER = "needs_trigger"
VERDICT_NOT_RUNNING = "NOT_RUNNING"
VERDICT_RUNNING = "SEEN_RUNNING"
VERDICT_UNREAD = "UNREAD"
MISSING_NO_RESULT_DECLARED = "no_result_declared"
MISSING_NOT_IN_BUILD = "not_in_build"
MISSING_NO_RUN = "no_run_since_build"
READABLE_KINDS = frozenset({"schedule", "topic", "route"})
_PR_NUMBER = re.compile(r"\(#(\d+)\)\s*$")


def touched_nodes(paths: tuple[str, ...], nodes_dir: str) -> tuple[str, ...]:
    prefix = nodes_dir.rstrip("/") + "/"
    found = {
        path[len(prefix) :].split("/", 1)[0]
        for path in paths
        if path.startswith(prefix) and "/" in path[len(prefix) :]
    }
    return tuple(sorted(found))


def _subscribed(contract: Mapping[str, Any]) -> list[str]:
    bus = contract.get("event_bus")
    topics = bus.get("subscribe_topics") if isinstance(bus, Mapping) else None
    return [str(t) for t in topics] if isinstance(topics, list) else []


def _node_kind(contract: Mapping[str, Any] | None, tick_mark: str) -> str:
    if contract is None:
        return "library"
    topics = _subscribed(contract)
    if any(tick_mark in topic for topic in topics):
        return "schedule"
    return "topic" if topics else "route"


def derive_line(
    change: ModelChangedPaths,
    declared_keys: frozenset[str],
    contracts: Mapping[str, Mapping[str, Any]],
    dormant_nodes: frozenset[str],
    *,
    nodes_dir: str,
    tick_mark: str,
) -> ModelDerivedLine:
    base = {
        "repo": change.repo,
        "number": change.number,
        "merge_sha": change.merge_sha,
        "title": change.title,
        "merged_at": change.merged_at,
    }
    if change.key in declared_keys:
        return ModelDerivedLine(source=SOURCE_OVERLAY, **base)
    nodes = touched_nodes(change.paths, nodes_dir)
    if not nodes:
        return ModelDerivedLine(source=SOURCE_NO_NODE, **base)
    kinds = [_node_kind(contracts.get(node), tick_mark) for node in nodes]
    kind = next(
        (k for k in ("schedule", "topic", "route") if k in kinds),
        "library",
    )
    asleep = [
        node
        for node in nodes
        if node in dormant_nodes
        and node in contracts
        and "smoke_request" not in contracts[node]
    ]
    if asleep:
        return ModelDerivedLine(
            source=SOURCE_DERIVED,
            kind=kind,
            nodes=nodes,
            verdict=VERDICT_NOT_RUNNING,
            gap_class=GAP_NEEDS_READER,
            missing_step=MISSING_NEEDS_TRIGGER,
            **base,
        )
    return ModelDerivedLine(source=SOURCE_DERIVED, kind=kind, nodes=nodes, **base)


class HandlerDerivedLine:
    """Contract binding for the derived line read.

    The derived line runs inside the runner-read runtime, which calls ``derive_line`` with the
    registry clone's contracts. A runtime dispatch carries none of them, so it is refused loudly.
    """

    def handle(self, request: ModelChangedPaths) -> ModelDerivedLine:
        raise RuntimeError(
            "The derived line is read inside the runner-read runtime; "
            "it has no runtime-dispatched form"
        )


def _reading(
    line: ModelDerivedLine,
    *,
    verdict: str,
    missing_step: str = "",
    next_action: str = "",
    detail: str = "",
    last_run_at: datetime | None = None,
    last_result: str = "",
    in_build: bool | None = None,
) -> ModelMcrReading:
    return ModelMcrReading(
        repo=line.repo,
        number=line.number,
        merge_sha=line.merge_sha,
        kind=line.kind,
        in_build=in_build,
        nodes=(),
        last_run_at=last_run_at,
        last_result=last_result,
        verdict=verdict,
        missing_step=missing_step,
        next_action=next_action,
        detail=detail,
    )


def _read_evidence(
    line: ModelDerivedLine, evidence: ModelDerivedRunEvidence | None
) -> ModelMcrReading:
    """The reading of a derived line from its node's run record: the last output event on its result topics."""
    names = ", ".join(line.nodes)
    if (
        evidence is None
        or evidence.published_unread
        or evidence.build_holds_merge is None
    ):
        return _reading(
            line,
            verdict=VERDICT_UNREAD,
            detail=f"the runtime run record of {names} could not be read",
            in_build=None if evidence is None else evidence.build_holds_merge,
        )
    in_build = evidence.build_holds_merge
    wanted = set(evidence.result_topics)
    shared = set(evidence.shared_topics)
    own = set(line.nodes)
    last = max(
        (
            p
            for p in evidence.published
            if p.topic in wanted and (p.topic not in shared or p.source in own)
        ),
        key=lambda p: p.last_at,
        default=None,
    )
    last_run_at = None if last is None else last.last_at
    last_result = "" if last is None else last.topic
    if not wanted:
        return _reading(
            line,
            verdict=VERDICT_NOT_RUNNING,
            missing_step=MISSING_NO_RESULT_DECLARED,
            next_action=f"declare a result topic in the contract of {names}",
            detail=f"the contract of {names} publishes on no topic, so no run can be read",
            in_build=in_build,
        )
    if not in_build:
        return _reading(
            line,
            verdict=VERDICT_NOT_RUNNING,
            missing_step=MISSING_NOT_IN_BUILD,
            next_action="roll dev with the merge",
            detail=f"the running build does not hold merge {line.merge_sha[:10]}",
            last_run_at=last_run_at,
            last_result=last_result,
            in_build=in_build,
        )
    if last_run_at is None or line.merged_at is None or last_run_at <= line.merged_at:
        return _reading(
            line,
            verdict=VERDICT_NOT_RUNNING,
            missing_step=MISSING_NO_RUN,
            next_action="nothing ran it since the merge; the schedule or the caller does not exist yet",
            detail=f"{names} has no output event after the merge time",
            last_run_at=last_run_at,
            last_result=last_result,
            in_build=in_build,
        )
    return _reading(
        line,
        verdict=VERDICT_RUNNING,
        detail=f"{names} ran after the merge in a build holding it",
        last_run_at=last_run_at,
        last_result=last_result,
        in_build=in_build,
    )


def derived_outcome(
    line: ModelDerivedLine,
    *,
    read_at: datetime,
    evidence: ModelDerivedRunEvidence | None = None,
) -> ModelRunnerLineOutcome:
    """The outcome of a derived line.

    A dormant node with no smoke_request reads NOT_RUNNING (needs_trigger). A derived node of kind schedule, topic or
    route reads its run record: SEEN_RUNNING when it ran after the merge time in a build holding the merge, else
    NOT_RUNNING with the missing step. A line with no node to read (library, no node in the change) keeps its cause.
    """
    if line.verdict == VERDICT_NOT_RUNNING:
        names = ", ".join(line.nodes)
        return ModelRunnerLineOutcome(
            repo=line.repo,
            number=line.number,
            read_at=read_at,
            reading=_reading(
                line,
                verdict=VERDICT_NOT_RUNNING,
                missing_step=line.missing_step,
                next_action=f"declare a smoke_request in the contract of {names}",
                detail=f"dormant in the runtime lazy_start set with no smoke_request: {names}",
            ),
        )
    if line.source == SOURCE_DERIVED and line.kind in READABLE_KINDS:
        return ModelRunnerLineOutcome(
            repo=line.repo,
            number=line.number,
            read_at=read_at,
            reading=_read_evidence(line, evidence),
        )
    if line.source == SOURCE_NO_NODE:
        cause = f"{SOURCE_NO_NODE}: the merge touches no node directory"
    else:
        cause = f"{SOURCE_DERIVED} kind={line.kind}: a library has no run to read"
    return ModelRunnerLineOutcome(
        repo=line.repo, number=line.number, unread_cause=cause, read_at=read_at
    )


def list_merge_changes(
    home: Path,
    repo: str,
    *,
    ref: str,
    since: datetime,
    until: datetime,
    timeout: int,
) -> tuple[ModelChangedPaths, ...]:
    """The squash merges of ``ref`` in the registry clone with ``since < commit time <= until``, with changed paths."""
    proc = subprocess.run(
        [
            "git",
            "-C",
            str(home / repo),
            "log",
            "--first-parent",
            "--no-renames",
            "--name-only",
            "--format=%x01%H%x00%cI%x00%s",
            ref,
        ],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=True,
    )
    out: list[ModelChangedPaths] = []
    for block in proc.stdout.split("\x01")[1:]:
        head, _, names = block.partition("\n")
        sha, stamp, subject = head.split("\x00", 2)
        number = _PR_NUMBER.search(subject)
        merged_at = datetime.fromisoformat(stamp).astimezone(UTC)
        if number is None or not since < merged_at <= until:
            continue
        out.append(
            ModelChangedPaths(
                repo=repo,
                number=int(number.group(1)),
                merge_sha=sha,
                paths=tuple(p for p in names.splitlines() if p),
                title=subject,
                merged_at=merged_at,
            )
        )
    return tuple(out)


__all__ = [
    "derive_line",
    "derived_outcome",
    "list_merge_changes",
    "touched_nodes",
]
