# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One quality rule's verdict as the gateway renders it, a client read model (OMN-18295).

Split out of ``omnimarket.cloud.model_cloud_delegation``, which re-exports it. Like the
receipt it is a response model: ``extra="ignore"`` so a field the gateway adds never
breaks an installed client.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelCloudQualityRuleEvaluation(BaseModel):
    """One quality rule's verdict, as the gateway renders it (OMN-18295).

    Each declared check's own result, the threshold it applied, and whether it
    was entitled to veto. Carried for PASSING rules too: a record that exists
    only on failure cannot tell a rule that passed from one that never ran.

    ``enforcement`` is a plain ``str`` rather than an enum for the same reason
    ``credential_source`` is on the receipt below -- this is a client read
    model on a customer laptop upgraded on the customer schedule, and a closed
    enum would turn the next value the server learns to emit into a parse
    failure on every installed copy at once. Callers compare against
    ``"blocking"`` and ``"scored"`` and treat anything else as unrecognised.
    """

    model_config = ConfigDict(frozen=True, extra="ignore", from_attributes=True)

    rule: str
    enforcement: str
    passed: bool
    threshold: int | None = None
    threshold_unit: str | None = None
    detail: str | None = None
