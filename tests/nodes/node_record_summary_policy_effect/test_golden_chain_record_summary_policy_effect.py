# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain for node_record_summary_policy_effect (OMN-27664).

absent -> operator write r1 (shadow) -> read -> resolve dispatches one call
       -> safety principal lowers the stage to off (r2, same behavior hash)
       -> resolve answers stage_off with no further call.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_record_summary_policy_effect.models.model_record_summary_policy_io import (
    EnumPolicyOutcome,
    ModelRecordSummaryPolicyRequest,
)

from .support import SAFETY, FakeClient, bind_client, document, handler, write

pytestmark = pytest.mark.unit


def _resolve(h, client):  # type: ignore[no-untyped-def]
    bind_client(h, client)
    return h.handle(
        ModelRecordSummaryPolicyRequest.model_validate(
            {
                "operation": "resolve",
                "kind": "zz-kind-structured",
                "consumer": "zz-consumer",
                "record_text": "x" * 1000,
            }
        )
    )


def test_golden_chain_absent_write_read_resolve_lower_stage() -> None:
    h, _ = handler()
    client = FakeClient()
    assert _resolve(h, client).outcome is EnumPolicyOutcome.POLICY_ABSENT
    first = write(h, document(stage="shadow"))
    assert first.revision == 1
    read = h.handle(
        ModelRecordSummaryPolicyRequest.model_validate({"operation": "read"})
    )
    assert read.behavior_hash == first.behavior_hash
    assert _resolve(h, client).outcome is EnumPolicyOutcome.DISPATCHED
    lowered = write(h, document(stage="off"), principal=SAFETY, expected_revision=1)
    assert lowered.revision == 2
    assert lowered.behavior_hash == first.behavior_hash
    assert _resolve(h, client).outcome is EnumPolicyOutcome.STAGE_OFF
    assert len(client.calls) == 1
