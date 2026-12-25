# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The node contract's ``deferred`` section, read for the composing caller (OMN-27485)."""

from importlib.resources import files

import yaml

from omnimarket.nodes.node_session_recovery_orchestrator.models.model_session_recovery_deferred import (
    ModelDeferredConfig,
)


def load_deferred_config() -> ModelDeferredConfig:
    """The caller registers this in the container beside the two deferred ports."""
    document = yaml.safe_load(
        files(__package__).joinpath("contract.yaml").read_text(encoding="utf-8")
    )
    return ModelDeferredConfig.model_validate(document["deferred"])


__all__ = ["load_deferred_config"]
