# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The command of the hand-over check: dispatch through the contract and print the verdict line."""

from __future__ import annotations

import argparse
import asyncio
import math
import sys
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from omnibase_core.runtime.runtime_local import RuntimeLocal

from omnimarket.handlers.declared_setting import declared_setting
from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.nodes.node_rsd_handover_check_effect.handlers.handler_rsd_handover_check import (
    origin_url_of,
    repository_of,
)
from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_handover_check import (
    EnumHandoverVerdict,
    ModelRsdHandoverCheckOverlay,
    ModelRsdHandoverCheckPolicy,
    ModelRsdHandoverCheckRequest,
    ModelRsdHandoverCheckResult,
    ModelRsdJobRecord,
    ModelRsdRepositoryChecks,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

_NODE = "node_rsd_handover_check_effect"
_EXIT_CODES = {
    EnumHandoverVerdict.READY: 0,
    EnumHandoverVerdict.NOT_READY: 1,
    EnumHandoverVerdict.CANNOT_CHECK: 2,
}
# Room for the runtime's own start and publish around the handler's time limit.
_RUNTIME_MARGIN_S = 120


def load_policy() -> ModelRsdHandoverCheckPolicy:
    return ModelRsdHandoverCheckPolicy.model_validate(
        load_packaged_contract_section(_NODE, "handover_check")
    )


def resolve_policy(
    policy: ModelRsdHandoverCheckPolicy, store: ProtocolOverlayStore | None = None
) -> ModelRsdHandoverCheckPolicy:
    """The contract's defaults with the settings store's document over them.

    A declared store that cannot be read raises, so the command answers CANNOT-CHECK.
    """
    overlay = load_store_setting(
        policy.overlay_id,
        ModelRsdHandoverCheckOverlay,
        store=store,
        default=ModelRsdHandoverCheckOverlay(),
    )
    update = {
        name: value
        for name in (
            "time_limit_s",
            "workers",
            "direct_test_seconds",
            "heavy_test_seconds",
            "clause_fault_time_limit_s",
            "clause_faults_per_criterion_max",
        )
        if (value := getattr(overlay, name)) is not None
    }
    repositories = {**policy.repositories, **overlay.repositories}
    return policy.model_copy(update={**update, "repositories": repositories})


def build_request(
    ticket: str,
    worktree: str,
    base: str,
    policy: ModelRsdHandoverCheckPolicy | None = None,
    store: ProtocolOverlayStore | None = None,
    arm: str = "",
) -> ModelRsdHandoverCheckRequest:
    """The command's request, with the settings resolved from the store and the contract."""
    settings = resolve_policy(policy or load_policy(), store)
    names = settings.job_record
    root = Path(worktree).resolve()
    return ModelRsdHandoverCheckRequest(
        ticket=ticket,
        worktree=str(root),
        base=base,
        time_limit_s=settings.time_limit_s,
        output_tail_lines=settings.output_tail_lines,
        workers=settings.workers,
        direct_test_seconds=settings.direct_test_seconds,
        heavy_test_seconds=settings.heavy_test_seconds,
        ticket_bus_lane=settings.ticket_bus_lane,
        ticket_read_timeout_s=settings.ticket_read_timeout_s,
        checks=settings.repositories.get(
            repository_of(root), ModelRsdRepositoryChecks()
        ),
        arm=arm,
        clause_fault_time_limit_s=settings.clause_fault_time_limit_s,
        clause_faults_per_criterion_max=settings.clause_faults_per_criterion_max,
        job_record=ModelRsdJobRecord(
            lane=declared_setting(names.lane_env),
            host=declared_setting(names.host_env),
        ),
        origin_url=origin_url_of(root),
    )


def _cannot_check(why: str) -> int:
    sys.stdout.write(f"RSD-HANDOVER CANNOT-CHECK why={' '.join(why.split())}\n")
    return _EXIT_CODES[EnumHandoverVerdict.CANNOT_CHECK]


async def _run(request: ModelRsdHandoverCheckRequest, timeout_s: int) -> int:
    with TemporaryDirectory(prefix="rsd-handover-run-") as scratch:
        root = Path(scratch)
        input_path = root / "request.json"
        input_path.write_text(request.model_dump_json(), encoding="utf-8")
        runtime = RuntimeLocal(
            workflow_path=Path(
                str(files(f"omnimarket.nodes.{_NODE}") / "contract.yaml")
            ),
            input_path=input_path,
            state_root=root / "state",
            timeout=timeout_s,
        )
        await runtime.run_async()
        result = runtime.handler_result
        if not isinstance(result, ModelRsdHandoverCheckResult):
            return _cannot_check(f"the node runtime failed: {runtime.last_error}")
        for note in result.notes:
            sys.stdout.write(f"note: {note}\n")
        for line in result.clause_report:
            sys.stdout.write(f"{line}\n")
        if result.tail:
            sys.stdout.write(f"{result.tail}\n")
        sys.stdout.write(f"note: the check took {result.seconds}s\n")
        sys.stdout.write(f"{result.line}\n")
        return _EXIT_CODES[result.verdict]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ticket", required=True)
    parser.add_argument("--worktree", required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument(
        "--time-limit-s",
        type=float,
        help="Replaces the time limit. The version 2 steps, a setting, carry it to a lab host, "
        "whose jobs declare no settings store.",
    )
    parser.add_argument(
        "--arm",
        default="",
        help="The job's arm cell. The clause-fault report is taken for `none` only.",
    )
    parser.add_argument(
        "--pr",
        default="",
        help="This change's own pull request, [owner/]repo#n; it wins over the CLAIM's pr= cell.",
    )
    args = parser.parse_args(argv)
    try:
        request = build_request(args.ticket, args.worktree, args.base, arm=args.arm)
        request = request.model_copy(update={"own_pull_request": args.pr})
        if args.time_limit_s is not None:
            request = ModelRsdHandoverCheckRequest.model_validate(
                {**request.model_dump(), "time_limit_s": args.time_limit_s}
            )
        timeout_s = math.ceil(request.time_limit_s) + _RUNTIME_MARGIN_S
        return asyncio.run(_run(request, timeout_s))
    except Exception as exc:  # no verdict was reached, which is never READY
        return _cannot_check(f"{type(exc).__name__}: {exc}")
