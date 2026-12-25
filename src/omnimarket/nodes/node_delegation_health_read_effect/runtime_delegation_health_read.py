# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The queue check's command: read the counts, judge them, print both (OMN-23552).

Exit codes are the compute's own: 0 OK, 1 DEGRADED, 2 UNREADABLE, 3 UNTRUSTED.
"""

from __future__ import annotations

import argparse
import sys
import uuid
from collections.abc import Sequence

from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.nodes.node_delegation_health_compute.handlers.handler_delegation_health import (
    HandlerDelegationHealth,
)
from omnimarket.nodes.node_delegation_health_compute.models.model_delegation_health import (
    ModelDelegationHealthRequest,
    ModelDelegationHealthVerdict,
)
from omnimarket.nodes.node_delegation_health_read_effect.handlers.handler_delegation_health_read import (
    HandlerDelegationHealthRead,
)
from omnimarket.nodes.node_delegation_health_read_effect.models.model_delegation_health_read import (
    ModelDelegationHealthReadCommand,
    ModelDelegationHealthReadResult,
)

EXIT_UNREADABLE = 2

# This read holds no routing contract and no hook events, so the rungs are not judged here.
NOT_READ = "routing rungs: this read takes the delegation table only, not the runtime's routing contract"


def judge(request: ModelDelegationHealthRequest) -> ModelDelegationHealthVerdict:
    compute = HandlerDelegationHealth()
    return compute.handle(request)


def render(
    result: ModelDelegationHealthReadResult, verdict: ModelDelegationHealthVerdict
) -> list[str]:
    request = result.request
    out: list[str] = []
    if not request.read_failure:
        out.append(
            f"DELEGATION-COUNTS db-now={result.db_now} window={request.quiet_minutes}m "
            f"rows total={request.total_rows} "
            f"24h={sum(m.counts.h24 for m in request.models)} "
            f"newest={result.newest_row or '-'}"
        )
        out += [
            f"model {m.model} 1h={m.counts.h1} window={m.counts.window} 24h={m.counts.h24}"
            for m in sorted(request.models, key=lambda m: m.model)
        ]
        out += [
            f"backend {b.backend_id} 1h={b.counts.h1} window={b.counts.window} "
            f"24h={b.counts.h24} accepted={b.accepted}"
            for b in sorted(request.backends, key=lambda b: b.backend_id)
        ]
    out += list(verdict.evidence)
    out.append(verdict.summary)
    out += [f"FIX: {finding.fix}" for finding in verdict.findings]
    out.append(f"not read: {NOT_READ}")
    return out


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="node_delegation_health_read_effect",
        description="Read the delegation counts on Kubernetes and print the delegation-health verdict.",
    )
    parser.add_argument(
        "--lanes-running",
        type=int,
        default=0,
        help="lanes with a live CLAIM, from the caller's ledger read",
    )
    args = parser.parse_args(argv)
    reader = HandlerDelegationHealthRead()
    try:
        result = reader.handle(
            ModelDelegationHealthReadCommand(
                correlation_id=str(uuid.uuid4()), lanes_running=args.lanes_running
            )
        )
    except NodeOverlayError as exc:
        sys.stdout.write(f"VERDICT: UNREADABLE settings not loaded: {exc}\n")
        return EXIT_UNREADABLE
    verdict = judge(result.request)
    sys.stdout.write("\n".join(render(result, verdict)) + "\n")
    return verdict.exit_code
