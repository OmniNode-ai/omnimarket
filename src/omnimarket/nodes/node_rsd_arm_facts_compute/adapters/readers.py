# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reads the command makes for the handler: the PR watcher's state file, the ledger rows, a ticket history file (OMN-28005)."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from omnimarket.nodes.node_rsd_arm_facts_compute.models.model_rsd_arm_facts import (
    ModelBaseProtection,
    ModelCheckRun,
    ModelHeadChecks,
    ModelMergedPr,
    ModelOpenPr,
    ModelTicketHistory,
)

_STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def parse_stamp(text: str) -> datetime:
    return datetime.strptime(text, _STAMP_FORMAT).replace(tzinfo=UTC)


def _optional_stamp(text: object) -> datetime | None:
    return parse_stamp(text) if isinstance(text, str) and text else None


def read_text(path: Path, load: Callable[..., str] = Path.read_text) -> str:
    return load(path, encoding="utf-8", errors="replace")


def read_json(path: Path) -> dict[str, Any]:
    data = json.loads(read_text(path))
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} holds no JSON object")
    return data


def watcher_facts(
    state: dict[str, Any], default_read_at: datetime
) -> tuple[
    datetime,
    tuple[ModelMergedPr, ...],
    tuple[ModelOpenPr, ...],
    tuple[ModelHeadChecks, ...],
    tuple[ModelBaseProtection, ...],
]:
    """The merges, open pull requests, last head check reads and base-branch protection of a PR watcher state file.

    Only a record whose ``state`` is OPEN is an open pull request: the watcher keeps merged and closed ones in ``prs`` too, and a closed
    one is neither open nor merged."""
    read_at = _optional_stamp(state.get("last_tick")) or default_read_at
    merged = tuple(
        ModelMergedPr(
            repository=record["repo"],
            number=record["number"],
            title=record.get("title", ""),
            base=record["base"],
            head_sha=record["head_sha"],
            merged_at=parse_stamp(record["merged_at"]),
        )
        for record in state.get("merges", {}).values()
        if record.get("merged_at") and record.get("head_sha") and record.get("base")
    )
    open_prs: list[ModelOpenPr] = []
    checks: list[ModelHeadChecks] = []
    for record in state.get("prs", {}).values():
        facts = record.get("facts", {})
        repo, number = facts.get("repo"), facts.get("number")
        if not repo or not number:
            continue
        if facts.get("state") == "OPEN":
            open_prs.append(
                ModelOpenPr(
                    repository=repo, number=number, title=facts.get("title", "")
                )
            )
        ci = record.get("ci") or {}
        ci_read = _optional_stamp(ci.get("read_at"))
        if ci.get("sha") and ci_read is not None:
            checks.append(
                ModelHeadChecks(
                    repository=repo,
                    number=number,
                    sha=ci["sha"],
                    read_at=ci_read,
                    runs=tuple(
                        ModelCheckRun(
                            name=run[0],
                            status=run[1],
                            conclusion=run[2],
                            at=_optional_stamp(run[3]),
                        )
                        for run in ci.get("runs", [])
                    ),
                )
            )
    protections: list[ModelBaseProtection] = []
    for repo, setting in state.get("settings", {}).items():
        for branch, item in (setting.get("branches") or {}).items():
            branch_read = _optional_stamp(item.get("read_at"))
            if branch_read is None:
                continue
            protections.append(
                ModelBaseProtection(
                    repository=repo,
                    branch=branch,
                    protected=item.get("protection") == "protected",
                    enforce_admins=bool(item.get("enforce_admins")),
                    contexts=tuple(item.get("contexts") or ()),
                    rule_contexts=tuple(item.get("rule_contexts") or ()),
                    readable=not item.get("unread"),
                    read_at=branch_read,
                )
            )
    return read_at, merged, tuple(open_prs), tuple(checks), tuple(protections)


def read_history(path: Path) -> ModelTicketHistory:
    """A ticket history file: ``ModelTicketHistory`` JSON (``read_at``, ``basis``, ``tickets_read``, ``changes``)."""
    return ModelTicketHistory.model_validate_json(read_text(path))
