# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_delegation_completion_rate_effect <verb>``.

``read``   (the default, what the hourly unit runs) read the window, run the completion-rate compute node and append the row.
``probe``  the same read, appending nothing.
``burn``   how fast the hosted-model credit goes (OMN-23756): the provider's balance, the spend since the paid rungs were
           switched on, dollars per hour, the projected hours until the balance and the cap are reached, and per-model calls
           and tokens from delegation_events (or ``unread`` with the reason). Reads only; exit 1 when the provider's credits
           cannot be read. ``--json`` prints the reading as JSON.

Exit codes: 0 the read ran and its row was written (NOT WORKING and UNKNOWN are still 0: a reading changes nothing and refuses
nothing); 1 the run failed (a row that did not land); 3 a deployment fact is missing (INDETERMINATE).
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

from omnibase_spi.protocols.storage import ProtocolOverlayStore
from pydantic import ValidationError

from omnimarket.handlers.node_overlay_reader import (
    PR_STATE_READ_NODE,
    NodeOverlayError,
    load_projection_api_url,
    load_structured_overlay,
)
from omnimarket.handlers.overlay_store.declared_source import (
    resolve_declared_or_lane_store,
)
from omnimarket.handlers.routing.paid_rungs import read_provider_credits
from omnimarket.handlers.routing.routing_tiers_path import (
    load_delegation_routing_overlay,
)
from omnimarket.models.model_delegation_completion_rate import (
    ModelDelegationRateOverlay,
)
from omnimarket.models.node_overlays.model_node_overlays import (
    ModelPrStateReadOverlay,
)
from omnimarket.nodes.node_delegation_completion_rate_effect.adapters.events_source import (
    ProjectionApiEventSource,
    SshPostgresEventSource,
)
from omnimarket.nodes.node_delegation_completion_rate_effect.adapters.paid_rung_calls_source import (
    SshPostgresPaidRungCallSource,
)
from omnimarket.nodes.node_delegation_completion_rate_effect.handlers.handler_delegation_completion_rate_run import (
    HandlerDelegationCompletionRateRun,
    load_decisions_exposure,
)
from omnimarket.nodes.node_delegation_completion_rate_effect.handlers.handler_paid_rung_burn_read import (
    HandlerPaidRungBurnRead,
    format_burn,
)
from omnimarket.nodes.node_delegation_completion_rate_effect.models.model_delegation_rate_run import (
    ModelDelegationRateCommand,
)
from omnimarket.nodes.node_delegation_completion_rate_effect.overlay import (
    NODE_NAME,
    ModelDelegationRateEffectOverlay,
    load_overlay,
    load_rate_overlay,
)
from omnimarket.nodes.node_delegation_completion_rate_effect.protocols import (
    ProtocolDelegationEventSource,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    LedgerRouteError,
    build_appender,
)


def build_source(
    overlay: ModelDelegationRateEffectOverlay,
    environ: Mapping[str, str],
    store: ProtocolOverlayStore | None = None,
) -> ProtocolDelegationEventSource:
    """The projection API when the overlay names it, else postgres over ssh."""
    projection = overlay.projection
    if projection is None:
        return SshPostgresEventSource(overlay.events_source, environ)
    return ProjectionApiEventSource(
        url_reader=lambda: (
            load_projection_api_url(environ)
            if store is None
            else load_structured_overlay(
                PR_STATE_READ_NODE,
                ModelPrStateReadOverlay,
                environ,
                store=store,
                declared_only=True,
            ).projection_api_url
        ),
        exposure=load_decisions_exposure(),
        tenant=projection.tenant,
        timeout_seconds=projection.timeout_seconds,
        max_pages=projection.max_pages,
        clock=lambda: datetime.now(UTC),
    )


def build_handler(
    overlay: ModelDelegationRateEffectOverlay,
    rate_overlay: ModelDelegationRateOverlay,
    environ: Mapping[str, str],
    write: bool,
    store: ProtocolOverlayStore | None = None,
) -> HandlerDelegationCompletionRateRun:
    return HandlerDelegationCompletionRateRun(
        rate_overlay=rate_overlay,
        source=build_source(overlay, environ, store),
        appender=build_appender(overlay.ledger_append, rate_overlay.row_lane, environ)
        if write
        else None,
        clock=lambda: datetime.now(UTC),
    )


def _run(write: bool) -> int:
    environ = os.environ  # ONEX_FLAG_EXEMPT: variable names are declared by the overlay
    # The declared store, else the lane's snapshot store: a host unit declares none (OMN-28167).
    store = resolve_declared_or_lane_store(NODE_NAME, environ)[0]
    overlay = load_overlay(store=store)
    rate_overlay = load_rate_overlay(store=store)
    handler = build_handler(overlay, rate_overlay, environ, write, store)
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    result = handler.handle(
        ModelDelegationRateCommand(correlation_id=f"delegation-rate-{now}", write=write)
    )
    if result.status == "failed":
        sys.stderr.write(f"DELEGATION-RATE-FAILED {result.failure}\n")
        return 1
    sys.stdout.write(
        f"READING verdict={result.verdict.value} r_all={result.r_all} r_dep={result.r_dep} "
        f"failed_rate={result.failed_rate} rows={result.rows_in_window} ledger={result.ledger} "
        f"unfinished_share={result.unfinished_share} failures_without_reason={result.failures_without_reason} "
        f"failures_without_reason_ids={','.join(result.failures_without_reason_ids) or 'none'} "
        f"synthetic_left_out={result.synthetic_left_out} "
        f"reason={','.join(result.reasons) or 'none'}\n"
    )
    return 0


def _burn(as_json: bool) -> int:
    overlay = load_overlay()
    paid = load_delegation_routing_overlay().paid_rungs
    if paid is None:
        sys.stderr.write(
            "INDETERMINATE: the routing overlay has no paid_rungs section\n"
        )
        return 3
    environ = os.environ  # ONEX_FLAG_EXEMPT: variable names are declared by the overlay
    result = HandlerPaidRungBurnRead(
        paid=paid,
        credits_reader=read_provider_credits,
        calls=SshPostgresPaidRungCallSource(overlay.events_source, environ),
        clock=lambda: datetime.now(UTC),
    ).handle()
    if result.reading is None:
        sys.stderr.write(f"PAID-RUNG-BURN-FAILED {result.failure}\n")
        return 1
    sys.stdout.write(format_burn(result, as_json))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    try:
        parser = argparse.ArgumentParser(prog=NODE_NAME, description=__doc__)
        parser.add_argument(
            "verb", nargs="?", default="read", choices=("read", "probe", "burn")
        )
        # The host installer's tick arguments; the reading takes nothing from them.
        parser.add_argument("--omni-home")
        parser.add_argument("--state-dir")
        parser.add_argument("--json", action="store_true", help="burn: print JSON")
        args = parser.parse_args(arguments)
        if args.verb == "burn":
            return _burn(as_json=args.json)
        return _run(write=args.verb == "read")
    except (
        NodeOverlayError,
        LedgerRouteError,
        ValidationError,
        ValueError,
        OSError,
    ) as exc:
        sys.stderr.write(f"INDETERMINATE: {type(exc).__name__}: {exc}\n")
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
