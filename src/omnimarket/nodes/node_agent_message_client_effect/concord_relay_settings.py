# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Concord relay's settings (OMN-17427): the contract's ``concord_relay`` block, then the file ``--settings`` names."""

from __future__ import annotations

from importlib import resources
from pathlib import Path

import yaml
from pydantic import ValidationError

from omnimarket.nodes.node_agent_message_client_effect.handlers.handler_concord_relay import (
    ConcordRelayRefusalError,
)
from omnimarket.nodes.node_agent_message_client_effect.models.model_concord_relay import (
    ModelConcordRelayConfig,
)

_BLOCK = "concord_relay"


def _mapping(text: str, source: str) -> dict[str, object]:
    try:
        document = yaml.safe_load(text)
    except yaml.YAMLError:
        raise ConcordRelayRefusalError(f"{source} is not YAML") from None
    if not isinstance(document, dict):
        raise ConcordRelayRefusalError(f"{source} is not a mapping")
    return document


def load_concord_relay_config(overlay: Path | None) -> ModelConcordRelayConfig:
    """The declared values with the overlay's keys laid over them; an unknown key or a bad value is refused."""
    contract = _mapping(
        resources.files("omnimarket.nodes.node_agent_message_client_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8"),
        "contract.yaml",
    )
    declared = contract.get(_BLOCK)
    if not isinstance(declared, dict):
        raise ConcordRelayRefusalError(f"contract.yaml declares no {_BLOCK} block")
    merged: dict[str, object] = dict(declared)
    if overlay is not None:
        try:
            text = overlay.read_text(encoding="utf-8")
        except OSError as exc:
            raise ConcordRelayRefusalError(
                f"cannot read the settings file {overlay}: {exc.strerror}"
            ) from None
        merged.update(_mapping(text, str(overlay)))
    try:
        return ModelConcordRelayConfig.model_validate(merged)
    except ValidationError as exc:
        fields = sorted(
            {
                ".".join(str(part) for part in err["loc"])
                for err in exc.errors(include_input=False, include_context=False)
            }
        )
        raise ConcordRelayRefusalError(
            f"invalid relay settings: {', '.join(fields)}"
        ) from None
