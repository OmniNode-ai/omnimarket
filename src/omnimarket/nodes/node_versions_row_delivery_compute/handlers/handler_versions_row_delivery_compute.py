# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_versions_row_delivery_compute."""

from __future__ import annotations

import uuid

from omnimarket.enums.enum_versions_row_delivery import DeliveryState
from omnimarket.models.model_versions_row_delivery import (
    Delivery,
    DeliveryFacts,
    ModelVersionsRowDeliveryComputeRequest,
    ModelVersionsRowDeliveryComputeResult,
)


class HandlerVersionsRowDeliveryCompute:
    """Handler of the node."""

    def handle(
        self,
        request: ModelVersionsRowDeliveryComputeRequest,
    ) -> ModelVersionsRowDeliveryComputeResult:
        delivery_of_value = delivery_of(
            facts=request.facts,
        )
        return ModelVersionsRowDeliveryComputeResult(
            delivery_of=delivery_of_value,
        )


def delivery_of(
    facts: DeliveryFacts,
) -> Delivery:
    """Say whether one row reached the work record, from the facts of one scheduled run.

    The fields of facts:
    report_code: the exit code of the report program; 0 means the report was made.
    row_present: the report had version lines, so there was a row to send.
    command_present: a command that sends a row is set on the host.
    host_present: the name of the host is set.
    receipt_status: the status word of the answer to the send, exactly as the answer spells it,
    or None when no answer with a status was read.
    append_message: the text that came back from the send, or the text of the error that stopped it,
    or None when there is none.
    asked_id: the request id the run sent, or None when nothing was sent.
    receipt_id: the request id the answer carries, exactly as the answer spells it, or None.
    ended: how the send command ended: exit (by itself, with any exit code), time_limit (stopped at
    the time limit), not_started (it could not be started), or None when nothing was sent.
    ended never changes the state: an answer counts the same however the command ended.

    Take the first rule that fits, in this order.
    1. report_code is not 0: state not_attempted. The reason holds the report_code.
    2. row_present is False: state no_version_lines.
    3. command_present is False: state no_command.
    4. host_present is False: state no_host_name.
    5. receipt_status is None: state unknown_outcome. The reason holds ended (the word none where it
       is None) and holds append_message.
    6. receipt_id is None, or receipt_id cannot be read as a UUID by uuid.UUID, or receipt_id is not
       equal to asked_id as text: state unknown_outcome. The reason holds asked_id, holds receipt_id
       (the word none where it is None), and holds append_message.
    7. receipt_status is the text accepted: state accepted.
    8. receipt_status is the text duplicate: state duplicate.
    9. receipt_status is the text refused: state refused. The reason holds append_message.
    10. any other receipt_status: state unknown_outcome. The reason holds the receipt_status word and
        holds append_message.

    Status words are compared exactly: another letter case or an added space is another word.
    delivered is True for the states accepted and duplicate and False for every other state.
    The reason is never empty. Where a rule says the reason holds append_message, it holds the whole
    text, however long, unchanged and not shortened; when append_message is None there is nothing to hold.
    """
    if facts.report_code != 0:
        return Delivery(
            state=DeliveryState.NOT_ATTEMPTED,
            reason=f"report_code={facts.report_code}",
            delivered=False,
        )
    if not facts.row_present:
        return Delivery(
            state=DeliveryState.NO_VERSION_LINES,
            reason="no version lines",
            delivered=False,
        )
    if not facts.command_present:
        return Delivery(
            state=DeliveryState.NO_COMMAND,
            reason="no command",
            delivered=False,
        )
    if not facts.host_present:
        return Delivery(
            state=DeliveryState.NO_HOSTNAME,
            reason="no host name",
            delivered=False,
        )
    if facts.receipt_status is None:
        reason = f"ended={facts.ended if facts.ended is not None else 'none'}"
        if facts.append_message is not None:
            reason = f"{reason} append_message={facts.append_message}"
        return Delivery(
            state=DeliveryState.UNKNOWN_OUTCOME,
            reason=reason,
            delivered=False,
        )
    receipt_id_valid = False
    if facts.receipt_id is not None:
        try:
            uuid.UUID(facts.receipt_id)
            receipt_id_valid = True
        except ValueError:
            receipt_id_valid = False
    if (
        facts.receipt_id is None
        or not receipt_id_valid
        or facts.receipt_id != facts.asked_id
    ):
        reason = (
            f"asked_id={facts.asked_id if facts.asked_id is not None else 'none'} "
            f"receipt_id={facts.receipt_id if facts.receipt_id is not None else 'none'}"
        )
        if facts.append_message is not None:
            reason = f"{reason} append_message={facts.append_message}"
        return Delivery(
            state=DeliveryState.UNKNOWN_OUTCOME,
            reason=reason,
            delivered=False,
        )
    if facts.receipt_status == "accepted":
        return Delivery(
            state=DeliveryState.ACCEPTED,
            reason="accepted",
            delivered=True,
        )
    if facts.receipt_status == "duplicate":
        return Delivery(
            state=DeliveryState.DUPLICATE,
            reason="duplicate",
            delivered=True,
        )
    if facts.receipt_status == "refused":
        reason = "refused"
        if facts.append_message is not None:
            reason = f"{reason} append_message={facts.append_message}"
        return Delivery(
            state=DeliveryState.REFUSED,
            reason=reason,
            delivered=False,
        )
    reason = f"receipt_status={facts.receipt_status}"
    if facts.append_message is not None:
        reason = f"{reason} append_message={facts.append_message}"
    return Delivery(
        state=DeliveryState.UNKNOWN_OUTCOME,
        reason=reason,
        delivered=False,
    )
