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

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_handover_check import (
    EnumHandoverVerdict,
    ModelRsdHandoverCheckOverlay,
    ModelRsdHandoverCheckPolicy,
    ModelRsdHandoverCheckRequest,
    ModelRsdHandoverCheckResult,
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


def resolve_time_limit_s(
    policy: ModelRsdHandoverCheckPolicy, store: ProtocolOverlayStore | None = None
) -> float:
    """The settings store's value when a declared store holds one, else the contract's default.

    A declared store that cannot be read raises, so the command answers CANNOT-CHECK.
    """
    overlay = load_store_setting(
        policy.overlay_id,
        ModelRsdHandoverCheckOverlay,
        store=store,
        default=ModelRsdHandoverCheckOverlay(),
    )
    return policy.time_limit_s if overlay.time_limit_s is None else overlay.time_limit_s


def build_request(
    ticket: str,
    worktree: str,
    base: str,
    policy: ModelRsdHandoverCheckPolicy | None = None,
    store: ProtocolOverlayStore | None = None,
) -> ModelRsdHandoverCheckRequest:
    """The command's request, with the time limit resolved from the store and contract."""
    policy = policy or load_policy()
    return ModelRsdHandoverCheckRequest(
        ticket=ticket,
        worktree=str(Path(worktree).resolve()),
        base=base,
        time_limit_s=resolve_time_limit_s(policy, store),
        output_tail_lines=policy.output_tail_lines,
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
        if result.tail:
            sys.stdout.write(f"{result.tail}\n")
        sys.stdout.write(f"{result.line}\n")
        return _EXIT_CODES[result.verdict]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ticket", required=True)
    parser.add_argument("--worktree", required=True)
    parser.add_argument("--base", required=True)
    args = parser.parse_args(argv)
    try:
        request = build_request(args.ticket, args.worktree, args.base)
        timeout_s = math.ceil(request.time_limit_s) + _RUNTIME_MARGIN_S
        return asyncio.run(_run(request, timeout_s))
    except Exception as exc:  # no verdict was reached, which is never READY
        return _cannot_check(f"{type(exc).__name__}: {exc}")
