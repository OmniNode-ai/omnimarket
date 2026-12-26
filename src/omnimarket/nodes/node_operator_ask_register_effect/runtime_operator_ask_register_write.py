# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run the operator ask writer once from a request file (OMN-27725).

``python -m omnimarket.nodes.node_operator_ask_register_effect.runtime_operator_ask_register_write --input <request.json>``
appends one ledger MSG per ASK and RE_ASK and prints the result: one owner-cell text, ask id and due time per row.
Exit codes: 0 every ask written, 1 an ask was not written, 2 unreadable input.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence
from pathlib import Path

from omnibase_core.container import ModelONEXContainer
from pydantic import ValidationError

from omnimarket.nodes.node_operator_ask_register_compute.handlers.handler_operator_ask_register import (
    HandlerOperatorAskRegister,
)
from omnimarket.nodes.node_operator_ask_register_effect.adapters.bus_lane_ledger_appender import (
    CommandLedgerAppender,
)
from omnimarket.nodes.node_operator_ask_register_effect.handlers.handler_operator_ask_register_write import (
    APPENDER_PROTOCOL,
    DECIDER_PROTOCOL,
    HandlerOperatorAskRegisterWrite,
)
from omnimarket.nodes.node_operator_ask_register_effect.models.model_operator_ask_write import (
    ModelOperatorAskWriteRequest,
    ModelOperatorAskWriteResult,
)


async def build_container() -> ModelONEXContainer:
    """The container the writer reads its decider and its ledger appender from."""
    container = ModelONEXContainer()
    registry = container.service_registry
    await registry.register_instance(DECIDER_PROTOCOL, HandlerOperatorAskRegister())
    await registry.register_instance(APPENDER_PROTOCOL, CommandLedgerAppender())
    return container


async def run(request: ModelOperatorAskWriteRequest) -> ModelOperatorAskWriteResult:
    handler = HandlerOperatorAskRegisterWrite(await build_container())
    return await handler.handle(request)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="onex-operator-ask-register-write")
    parser.add_argument("--input", required=True, help="The request JSON file")
    args = parser.parse_args(argv)
    try:
        request = ModelOperatorAskWriteRequest.model_validate_json(
            Path(args.input).read_text("utf-8")
        )
    except (OSError, ValidationError) as exc:
        sys.stderr.write(f"operator-ask-write: unreadable input: {exc}\n")
        return 2
    result = asyncio.run(run(request))
    sys.stdout.write(result.model_dump_json() + "\n")
    return 0 if result.status == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
