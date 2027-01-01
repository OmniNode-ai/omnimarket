# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A required-name rollup and the refusal to build one."""

from omnimarket.models.model_github_gateway_io import ModelCiChecksResult


class RequiredListUnreadError(ValueError):
    """A required list or one of its sources cannot support a verdict."""


class ModelRequiredRollup(ModelCiChecksResult):
    required_names: tuple[str, ...]
    pending_names: tuple[str, ...]
