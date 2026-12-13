"""The terminal overlay names its database address with a field that is not secret-shaped (OMN-26958).

The infra secret scan refuses an overlay file carrying a ``dsn_secret`` key, so the document
reads ``dsn_logical_name`` (the logical name the secret resolver maps, never a value). The
retired ``dsn_secret`` key still parses so an overlay written before the rename keeps loading.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_gateway_workflow_terminal_effect.models.model_gateway_terminal_overlay import (
    ModelGatewayTerminalDatabase,
)

_BASE = {"secret_resolver_config_path": "/app/data/delegation/secret_resolver.yaml"}


def test_new_field_name_is_read() -> None:
    db = ModelGatewayTerminalDatabase.model_validate(
        {**_BASE, "dsn_logical_name": "gateway.database.dsn"}
    )
    assert db.dsn_logical_name == "gateway.database.dsn"


def test_retired_field_name_still_loads() -> None:
    db = ModelGatewayTerminalDatabase.model_validate(
        {**_BASE, "dsn_secret": "gateway.database.dsn"}
    )
    assert db.dsn_logical_name == "gateway.database.dsn"


def test_missing_name_is_refused() -> None:
    with pytest.raises(ValidationError):
        ModelGatewayTerminalDatabase.model_validate(_BASE)


def test_unknown_key_is_still_refused() -> None:
    with pytest.raises(ValidationError):
        ModelGatewayTerminalDatabase.model_validate(
            {**_BASE, "dsn_logical_name": "x", "surprise": 1}
        )
