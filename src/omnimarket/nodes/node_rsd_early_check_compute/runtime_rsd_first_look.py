# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``first-look`` and ``first-look-count``: the two decisions of the first look (OMN-28620).

One JSON request on standard input, one JSON result on standard output. Nothing is read, run or
stored here: ``node_rsd_handover_check_effect.runtime_rsd_first_look`` does that and asks these.
"""

from __future__ import annotations

import sys

from omnimarket.models.model_rsd_first_look import (
    ModelFirstLookJudgement,
    ModelFirstLookRecords,
)
from omnimarket.nodes.node_rsd_early_check_compute.handlers.handler_rsd_first_look import (
    HandlerRsdFirstLook,
    count_catches,
)


def run(operation: str, text: str, handler: HandlerRsdFirstLook) -> int:
    if operation == "first-look":
        result = handler.handle(
            ModelFirstLookJudgement.model_validate_json(text)
        ).model_dump_json()
    else:
        result = count_catches(
            ModelFirstLookRecords.model_validate_json(text).records
        ).model_dump_json()
    sys.stdout.write(result + "\n")
    return 0
