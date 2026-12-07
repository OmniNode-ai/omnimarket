"""A node refusal keeps the node-error prefix its readers match, and its reason (OMN-18645)."""

from __future__ import annotations

from omnimarket.nodes.node_work_ledger_reader_effect.adapters.point_read_adapters import (
    answer_from_json,
)
from omnimarket.nodes.node_work_ledger_reader_effect.handlers.handler_work_ledger_reader import (
    failure_reason,
)


def test_refusal_answer_keeps_node_error_prefix_and_reason() -> None:
    answer = answer_from_json(
        {
            "correlation_id": "c1",
            "status": "refused",
            "refusal": {"suggestion": "set limit=2"},
        },
        "c1",
    )
    assert answer.error is not None
    assert answer.error.startswith("node-error:")
    assert failure_reason(answer.error) == "node-read-failed-refused-set-limit-2"


def test_positive_control_plain_error_is_not_read_as_a_refusal() -> None:
    answer = answer_from_json({"correlation_id": "c1", "error": "boom"}, "c1")
    assert answer.error == "node-error:boom"
    assert failure_reason(answer.error).startswith("node-read-failed-node-error")
