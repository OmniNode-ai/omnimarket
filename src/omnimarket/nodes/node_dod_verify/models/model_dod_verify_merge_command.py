# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Internal dispatch from the merge subscriber only, never a public start payload."""

from omnimarket.events.github import ModelPrMergedEvent
from omnimarket.models.model_dod_verify_start_command import ModelDodVerifyStartCommand


class ModelDodVerifyMergeCommand(ModelDodVerifyStartCommand):
    """The correlation is derived from a merge, isolated from ordinary ticket coverage."""

    merged: ModelPrMergedEvent
