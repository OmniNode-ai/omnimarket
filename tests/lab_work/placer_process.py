# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One placer process: it plans one item for the host it is given and prints the event."""

from __future__ import annotations

import json
import sys

from omnimarket.models.model_lab_fill_fire_headroom import ModelLabFillDecidedRecord
from omnimarket.nodes.node_lab_fill_orchestrator.handlers.handler_lab_fill_fire_headroom import (
    HandlerLabFillFireHeadroom,
)


def main() -> None:
    item = json.loads(sys.argv[1])
    plan = ModelLabFillDecidedRecord.model_validate({"dispatch": [item]})
    (event,) = HandlerLabFillFireHeadroom().handle(plan).events
    print(json.dumps(event.payload.model_dump(mode="json")))


if __name__ == "__main__":
    main()
