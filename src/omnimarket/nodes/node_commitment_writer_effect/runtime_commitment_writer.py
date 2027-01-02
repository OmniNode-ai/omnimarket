# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_commitment_writer_effect``: the ledger row that records an operator's ask.

What the ledger skills call to write a COMMITMENT. The command hands the ask to the append handler, which builds the row
with node_commitment_ledger_compute. Without ``--append`` the row is printed and nothing is appended. With ``--append``
the row is appended once per ``--request-id`` over the route of this node's overlay (``ONEX_COMMITMENT_WRITER_OVERLAY``
pins the file), then printed. ``--ask-file`` ``-`` is stdin; ``--due`` is a UTC stamp; ``--withdraw`` names a commitment
to withdraw. The rules are the ledger node's overlay (``ONEX_COMMITMENT_OVERLAY`` pins the file, else
``node_commitment_ledger_compute/overlay.yaml`` under ``ONEX_SKILL_OVERLAY_ROOTS``).

Exit codes: 0 the row is on stdout, or the request id was already appended; 1 the ledger did not take the row;
65 the row was refused (each reason on stderr); 3 an overlay or an append route is missing.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID, uuid4

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    load_structured_overlay,
)
from omnimarket.models.commitment import ModelCommitmentRules
from omnimarket.nodes.node_commitment_ledger_compute.handlers.handler_commitment_ledger import (
    HandlerCommitmentLedger,
)
from omnimarket.nodes.node_commitment_writer_effect.handlers.handler_commitment_append import (
    HandlerCommitmentAppend,
)
from omnimarket.nodes.node_commitment_writer_effect.models import (
    ModelCommitmentAppendRequest,
    ModelCommitmentWriterRoutes,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    LedgerRouteError,
    build_appender,
)

LEDGER_NODE = "node_commitment_ledger_compute"
NODE = "node_commitment_writer_effect"
OVERLAY_ENV = "ONEX_COMMITMENT_OVERLAY"
ROUTES_ENV = "ONEX_COMMITMENT_WRITER_OVERLAY"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=f"python -m omnimarket.nodes.{NODE}")
    parser.add_argument("--lane", required=True)
    for text_flag in ("--owner", "--check", "--due"):
        parser.add_argument(text_flag, default="")
    for optional_flag in ("--ask-file", "--ticket", "--withdraw"):
        parser.add_argument(optional_flag)
    parser.add_argument("--requires", default="", dest="requires_csv")
    parser.add_argument("--append", action="store_true")
    parser.add_argument("--request-id", type=UUID)
    arguments = parser.parse_args(argv)
    if arguments.withdraw is None and arguments.ask_file is None:
        parser.error("--ask-file is required unless --withdraw names a commitment")
    try:
        rules = load_structured_overlay(
            LEDGER_NODE, ModelCommitmentRules, file_env=OVERLAY_ENV
        )
        appender = (
            build_appender(
                load_structured_overlay(
                    NODE, ModelCommitmentWriterRoutes, file_env=ROUTES_ENV
                ).ledger_append,
                arguments.lane,
            )
            if arguments.append
            else None
        )
    except (NodeOverlayError, LedgerRouteError) as exc:
        sys.stderr.write(f"commitment: refused ({type(exc).__name__}: {exc})\n")
        return 3
    result = HandlerCommitmentAppend(
        ledger=HandlerCommitmentLedger(), appender=appender
    ).handle(
        ModelCommitmentAppendRequest.model_validate(
            vars(arguments)
            | {
                "request_id": arguments.request_id or uuid4(),
                "rules": rules,
                "now": datetime.now(UTC),
            }
        )
    )
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr)
    return result.exit_code


__all__ = ["main"]
