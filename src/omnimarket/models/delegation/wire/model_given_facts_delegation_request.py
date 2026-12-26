# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A delegation request that names the facts given beside its task (OMN-21367)."""

from __future__ import annotations

from omnibase_core.models.delegation.wire import ModelDelegationRequest
from pydantic import Field


class ModelGivenFactsDelegationRequest(ModelDelegationRequest):
    """The delegation request, with the facts named apart from the prompt.

    ``context_pack`` does not carry them: it is assembled context that a run is
    measured with and without, and some senders put run settings in it.
    """

    given_facts: str | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description=(
            "Text given beside the task, as files or piped text. When set, only "
            "it can support a state claim; the prompt still holds it, so the "
            "model is given it too. None: the whole prompt is the source."
        ),
    )


__all__: list[str] = ["ModelGivenFactsDelegationRequest"]
