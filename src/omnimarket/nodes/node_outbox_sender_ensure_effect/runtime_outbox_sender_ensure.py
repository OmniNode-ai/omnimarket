# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Entry point of node_outbox_sender_ensure_effect: read the contract's settings, run one ensure pass."""

from __future__ import annotations

import sys

from omnimarket.handlers.delegation_scenario_settings import (
    SecretStoreSettingsReader,
)
from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.handlers.process_environment import process_environment
from omnimarket.nodes.node_outbox_sender_ensure_effect.handlers.handler_outbox_sender_ensure import (
    HandlerOutboxSenderEnsure,
)
from omnimarket.nodes.node_outbox_sender_ensure_effect.models.model_outbox_sender_ensure import (
    ModelOutboxSenderEnsureCommand,
    ModelOutboxSenderEnsureConfig,
)

NODE_NAME = "node_outbox_sender_ensure_effect"


def load_config() -> ModelOutboxSenderEnsureConfig:
    """The ``outbox_sender_ensure`` section of the packaged contract."""
    return ModelOutboxSenderEnsureConfig.model_validate(
        load_packaged_contract_section(NODE_NAME, "outbox_sender_ensure")
    )


def main() -> int:
    handler = HandlerOutboxSenderEnsure(
        config=load_config(),
        settings=SecretStoreSettingsReader(),
        environ=process_environment(),
    )
    result = handler.handle(ModelOutboxSenderEnsureCommand())
    sys.stdout.write(result.model_dump_json() + "\n")
    return 0 if result.ok else 1
