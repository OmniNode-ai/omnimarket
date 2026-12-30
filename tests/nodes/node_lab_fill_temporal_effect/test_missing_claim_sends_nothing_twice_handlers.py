# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The sent-line handlers the node's contract names: a missing claim is never a failed start (OMN-28592)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_record_reading import (
    HandlerRecordReading,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_sent_lines import (
    HandlerSentLines,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_send_reading import (
    ModelSentRows,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_sent_line import (
    EnumSentLineVerdict,
    ModelSentLine,
    ModelSentLineRequest,
    ModelStartEvidence,
)

_SENT = datetime(2027, 1, 5, 12, 0, tzinfo=UTC)
_NODE = Path(__file__).parents[3] / (
    "src/omnimarket/nodes/node_lab_fill_temporal_effect"
)


@pytest.mark.parametrize(
    ("clock_passed", "failed_after_s", "expected"),
    [
        (False, None, EnumSentLineVerdict.WAIT),
        (True, None, EnumSentLineVerdict.HOLD),
        (True, -1, EnumSentLineVerdict.HOLD),
        (True, 1, EnumSentLineVerdict.FAILED),
    ],
)
def test_missing_claim_sends_nothing_twice_by_the_named_handler(
    clock_passed: bool,
    failed_after_s: int | None,
    expected: EnumSentLineVerdict,
) -> None:
    failed_at = (
        None if failed_after_s is None else _SENT + timedelta(seconds=failed_after_s)
    )
    answer = HandlerSentLines().handle(
        ModelSentLineRequest(
            send=ModelSentLine(started_at=_SENT, clock_passed=clock_passed),
            evidence=ModelStartEvidence(
                claim_at=None, end_at=None, failed_at=failed_at
            ),
        )
    )
    assert answer.verdict is expected


def test_missing_claim_sends_nothing_twice_no_rows_prove_nothing() -> None:
    reading = HandlerRecordReading().handle(ModelSentRows(sent_at=_SENT)).reading
    assert reading is not None
    assert reading.evidence == ModelStartEvidence(
        claim_at=None, end_at=None, failed_at=None
    )
    assert reading.proofs == ()


def test_missing_claim_sends_nothing_twice_the_contract_names_the_handlers() -> None:
    contract = yaml.safe_load((_NODE / "contract.yaml").read_text(encoding="utf-8"))
    named = {
        entry["handler"]["name"] for entry in contract["handler_routing"]["handlers"]
    }
    assert {"HandlerSentLines", "HandlerRecordReading"} <= named
