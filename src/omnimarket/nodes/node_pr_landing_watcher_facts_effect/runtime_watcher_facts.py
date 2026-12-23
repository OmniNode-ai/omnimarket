# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One pass of the landing watcher facts node on its file backend (OMN-23507): the unit's tick.

    python -m omnimarket.nodes.node_pr_landing_watcher_facts_effect

Reads the overlay (<root>/node_pr_landing_watcher_facts_effect/overlay.yaml under
ONEX_SKILL_OVERLAY_ROOTS), reads the PR watcher's state, and writes the open pull requests of the
overlay's repositories as one tick of landing facts to facts_path, the file the snapshot step
reads. Each pass writes one chain (start, then success or failure) to the floor's emission journal
under the request's correlation id.

Exit 0: written. Exit 1: the pass ended in the typed failed event; nothing was written. Exit 3:
the overlay could not be read.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from uuid import uuid4

from pydantic import BaseModel, ConfigDict

from omnimarket.handlers.emission_sink import ChainEmitter, JsonlEmissionSink
from omnimarket.handlers.handler_lab_fill_live_tickets import (
    LabFillLiveReadError,
    linear_post,
)
from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    load_structured_overlay,
)
from omnimarket.handlers.tick_unit_arguments import (
    add_tick_arguments,
    write_tick_heartbeat,
)
from omnimarket.nodes.node_goal_scope_admission_compute.handlers.handler_goal_scope_admission import (
    HandlerGoalScopeAdmission,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.handlers.goal_admission_source import (
    GoalReadError,
    LiveGoalAdmissionSource,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.handlers.handler_pr_landing_watcher_facts import (
    HandlerPrLandingWatcherFacts,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.handlers.watcher_facts_sources import (
    build_watcher_facts_ports,
    resolve_path,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.models.model_watcher_facts import (
    EnumWatcherFactsStatus,
    ModelWatcherFactsRequest,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.models.model_watcher_facts_overlay import (
    OVERLAY_ID,
    ModelWatcherFactsOverlay,
)

NODE = "node_pr_landing_watcher_facts_effect"
PROBE_FLAG = "--probe"
WRITE_LOGINS_OVERLAY_ID = "node_github_repo_write_effect"
_log = logging.getLogger(__name__)
PROBE_STATUS = "probe_ok"


class _WriteLogins(BaseModel):
    """The one key this node reads of the repository write node's document."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    comment_author_logins: tuple[str, ...] = ()


def read_write_logins() -> frozenset[str]:
    """The declared write logins; empty (no writer treatment) when unreadable."""
    try:
        document = load_structured_overlay(WRITE_LOGINS_OVERLAY_ID, _WriteLogins)
    except (NodeOverlayError, ValueError) as exc:
        _log.warning("write logins unreadable: %s", type(exc).__name__)
        return frozenset()
    return frozenset(document.comment_author_logins)


def _linear_read(query: str, variables: Mapping[str, object]) -> Mapping[str, object]:
    """One Linear GraphQL read with the environment's LINEAR_API_KEY."""
    try:
        return linear_post(query, variables)
    except LabFillLiveReadError as exc:
        raise GoalReadError(str(exc)) from None


def run_once(
    overlay: ModelWatcherFactsOverlay,
    *,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> tuple[int, dict[str, object]]:
    """One pass: the exit code and the line it prints."""
    source, sink, publisher = build_watcher_facts_ports(overlay)
    if (
        overlay.emission_journal is None
    ):  # the overlay's validator refuses this for file
        raise ValueError("the file backend needs emission_journal")
    request = ModelWatcherFactsRequest(correlation_id=uuid4())
    chain = ChainEmitter(
        JsonlEmissionSink(resolve_path(overlay.emission_journal)),
        node=NODE,
        piece=overlay.floor_piece,
        correlation_id=request.correlation_id.hex,
        origin="real",
    )
    chain.start()
    result = HandlerPrLandingWatcherFacts(
        overlay=overlay,
        state_source=source,
        sink=sink,
        publisher=publisher,
        now=now,
        goal_admission=LiveGoalAdmissionSource(
            admission=HandlerGoalScopeAdmission().handle,
            post=_linear_read,
            write_logins=read_write_logins,
        ),
    ).handle(request)
    line: dict[str, object] = {
        "status": result.status.value,
        "correlation_id": str(request.correlation_id),
    }
    if result.status is EnumWatcherFactsStatus.WRITTEN and result.written:
        chain.success({"prs": result.written.prs})
        line.update(
            goal_held=len(result.written.goal_held),
            tick=result.written.tick,
            prs=result.written.prs,
            repositories=list(result.written.repositories),
            facts_path=result.written.facts_path,
        )
        return 0, line
    reason = result.failure_reason.value if result.failure_reason else "failed"
    chain.failure(reason, result.failure_detail or "")
    line.update(failure_reason=reason, detail=result.failure_detail)
    return 1, line


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="omnimarket.nodes.node_pr_landing_watcher_facts_effect.runtime_watcher_facts",
        description="One pass of the landing watcher facts node: write the open pull requests of the overlay's repositories",
    )
    parser.add_argument(
        PROBE_FLAG,
        action="store_true",
        help="Start check: exit 0 and print one status line without loading an overlay, reading the bus or writing a file",
    )
    add_tick_arguments(parser)
    return parser


def main(argv: list[str] | None = None) -> int:
    """--probe exits 0 after one status line; a pass accepts --omni-home and --state-dir and writes last-run.json, the unit heartbeat."""
    parser = _parser()
    args = parser.parse_args(argv)
    if args.probe:
        sys.stdout.write(json.dumps({"status": PROBE_STATUS}, sort_keys=True) + "\n")
        return 0
    try:
        overlay = load_structured_overlay(OVERLAY_ID, ModelWatcherFactsOverlay)
        code, line = run_once(overlay)
    except (NodeOverlayError, ValueError) as exc:
        code, line = 3, {"status": "overlay_refused", "detail": str(exc)}
    write_tick_heartbeat(args.state_dir, code=code, line=line)
    sys.stdout.write(json.dumps(line, sort_keys=True) + "\n")
    return code


__all__: list[str] = ["main", "run_once"]


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
