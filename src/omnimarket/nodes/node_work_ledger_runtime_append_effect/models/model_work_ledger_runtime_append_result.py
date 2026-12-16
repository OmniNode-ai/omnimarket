# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The two answers the runtime-hosted append node publishes (OMN-19609).

The runtime publishes the model a handler returns on the topic ``published_events`` names for its class. The node
therefore owns its answer classes under the names the contract declares: the receipt of an append, and the failure of
a command whose handler crashed.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.work_ledger_append import (
    ModelWorkLedgerAppendReceipt as ModelSharedAppendReceipt,
)


class ModelWorkLedgerAppendReceipt(ModelSharedAppendReceipt):
    """The receipt of an accepted, duplicate, refused or errored append, published on the completed topic."""


class ModelWorkLedgerAppendCommandFailure(BaseModel):
    """A handler crash, published on the failed topic."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: str = "error"
    request_id: str = ""
    ledger_host: str
    error_message: str = Field(max_length=2000)


__all__: list[str] = [
    "ModelWorkLedgerAppendCommandFailure",
    "ModelWorkLedgerAppendReceipt",
]
