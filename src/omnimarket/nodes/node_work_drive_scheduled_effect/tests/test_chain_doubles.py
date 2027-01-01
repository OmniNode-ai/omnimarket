# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Doubles the chain scenarios of node_work_drive_scheduled_effect bind into its handler."""

from __future__ import annotations

from collections.abc import Callable

from omnimarket.handlers.chain_scenarios.doubles import BindingContext
from omnimarket.handlers.schedule_gate import ScheduleGate
from omnimarket.models.lane_settlement import ModelHostRuns
from omnimarket.models.ledger_read.model_ledger_read_route import (
    ModelCommandLedgerReadRoute,
)
from omnimarket.models.pr_state.model_pr_state_page_fetch import (
    ModelPrStatePageRequest,
    ModelPrStatePageResult,
)
from omnimarket.models.pr_state.model_pr_state_projection_page import (
    ModelPrStateProjectionPage,
)
from omnimarket.models.pr_state.model_pr_state_row import ModelPrStateRow
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)
from omnimarket.nodes.node_work_drive_scheduled_effect.models import (
    ModelWorkDriveScheduleOverlay,
)

#: The rows the work drive scenarios read: a writer claimed, then ended with a draft at a head.
_DRIVE_HEAD = "a" * 40
_DRIVE_ROWS = (
    "2026-12-30T18:00:00Z | CLAIM | lane=alpha | ticket=OMN-1 | started",
    "2026-12-30T20:22:40Z | TERMINAL | lane=alpha | ticket=OMN-1 | outcome=done | "
    f"pr=alpha#7 | head={_DRIVE_HEAD} | ended",
)


def work_drive_gate(_ctx: BindingContext) -> ScheduleGate:
    return ScheduleGate(
        "node_work_drive_scheduled_effect",
        declaration=ModelWorkDriveScheduleOverlay(
            job_id="work_drive",
            run_interval_seconds=900,
            grace_seconds=0,
            window_seconds=86400,
            ended_with_draft=frozenset({"done"}),
            repositories=("example-org/alpha",),
            planned_authors=frozenset({"writer"}),
            ledger_read=ModelCommandLedgerReadRoute(
                route="command", command_env="UNUSED", timeout_seconds=1, row_limit=1
            ),
        ),
    )


def work_drive_record(_ctx: BindingContext) -> Callable[..., InMemoryLedger]:
    return lambda _route, _environ: InMemoryLedger(_DRIVE_ROWS)


def work_drive_record_down(_ctx: BindingContext) -> Callable[..., InMemoryLedger]:
    ledger = InMemoryLedger(_DRIVE_ROWS)
    ledger.read_error = "record-down"
    return lambda _route, _environ: ledger


class _ChangePage:
    def handle(self, request: ModelPrStatePageRequest) -> ModelPrStatePageResult:
        row = ModelPrStateRow.model_validate(
            {
                "repo": "example-org/alpha",
                "pr_number": 7,
                "state": "open",
                "head_sha": _DRIVE_HEAD,
                "base": "dev",
                "head_ref": "work",
                "title": "a draft",
                "draft": True,
                "author": "writer",
                "author_is_bot": False,
                "labels": [],
                "armed": False,
                "queued": False,
                "watcher_class": "draft",
                "required_verdict": "NONE",
                "red_contexts": [],
                "pending_contexts": [],
                "ci_read_at": "2026-12-30T21:00:00Z",
                "merged_at": "",
                "observed_at": "2026-12-30T21:00:00Z",
            }
        )
        return ModelPrStatePageResult(
            result=ModelPrStateProjectionPage(
                topic=request.topic, rows=(row,), truncated=False
            )
        )


class _ChangeClient:
    def close(self) -> None:
        return None


def work_drive_change_page(_ctx: BindingContext) -> Callable[..., _ChangePage]:
    return lambda _client: _ChangePage()


def work_drive_change_client(_ctx: BindingContext) -> Callable[..., _ChangeClient]:
    return lambda _url: _ChangeClient()


def work_drive_address(_ctx: BindingContext) -> dict[str, str]:
    return {"projection_api_url": "projection.invalid"}


def work_drive_workers(
    _ctx: BindingContext,
) -> Callable[..., tuple[ModelHostRuns, ...]]:
    return lambda _environ: ()
