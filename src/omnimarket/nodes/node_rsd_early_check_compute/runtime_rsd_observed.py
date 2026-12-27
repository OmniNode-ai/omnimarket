# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``local``, ``answers`` and ``score``: one JSON request on standard input, one JSON result on standard output.

A row set that does not match its manifest ends the run with the row's name and exit code 2.
Findings never set the exit code.
"""

from __future__ import annotations

import sys

from pydantic import ValidationError

from omnimarket.models.model_rsd_recorded_contract import ModelRsdRecordedContract
from omnimarket.nodes.node_rsd_early_check_compute.handlers.handler_rsd_local_check import (
    HandlerRsdLocalCheck,
)
from omnimarket.nodes.node_rsd_early_check_compute.handlers.handler_rsd_observe_rows import (
    HandlerRsdObserveRows,
)
from omnimarket.nodes.node_rsd_early_check_compute.handlers.handler_rsd_score_answers import (
    HandlerRsdScoreAnswers,
)
from omnimarket.nodes.node_rsd_early_check_compute.models.model_rsd_observed import (
    ModelObserveRequest,
    ModelScoreRequest,
)
from omnimarket.nodes.node_rsd_early_check_compute.services.observation import (
    RowSetError,
)


def run(
    operation: str,
    text: str,
    local: HandlerRsdLocalCheck,
    observe: HandlerRsdObserveRows,
    scorer: HandlerRsdScoreAnswers,
) -> int:
    try:
        if operation == "local":
            result = local.handle(
                ModelRsdRecordedContract.model_validate_json(text)
            ).model_dump_json()
        elif operation == "answers":
            result = observe.handle(
                ModelObserveRequest.model_validate_json(text)
            ).model_dump_json()
        else:
            result = scorer.handle(
                ModelScoreRequest.model_validate_json(text)
            ).model_dump_json()
    except (RowSetError, ValidationError) as exc:
        sys.stderr.write(f"{exc}\n")
        return 2
    sys.stdout.write(result + "\n")
    return 0
