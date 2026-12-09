# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""u after a removal puts the setup back exactly (OMN-26620 AC27).

The stores are the real ones in a temporary folder and every removal is the real
``onex models`` command; only the pinned test delegation is stubbed.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from click.testing import CliRunner
from pydantic import SecretStr

from omnimarket.handlers import model_removal_undo
from omnimarket.handlers.delegation_first_choice import first_choice_path
from omnimarket.inference.local_byok_credential_adapter import (
    LocalByokCredentialStore,
    local_model_tests_path,
    resolve_local_byok_credential_models,
)
from omnimarket.models.model_endpoint_models import ModelEndpointModelsResult
from omnimarket.nodes.node_model_setup_effect.cli_connections import (
    remove_connection_command,
)
from omnimarket.nodes.node_model_setup_effect.connection_storage import (
    read_named_connections,
)
from omnimarket.nodes.node_model_setup_effect.handlers.handler_endpoint_connections import (
    HandlerEndpointConnections,
)
from omnimarket.nodes.node_model_setup_effect.models.model_endpoint_connection import (
    ModelEndpointConnectionRequest,
)
from tests.unit.cli.test_model_setup_local_url_omn21162 import server
from tests.unit.cli.test_models_add_saves_nothing_omn26620 import (
    _KEY_A,
    _KEY_B,
    _add_local,
    _models,
    _stored_key,
    pinned,
    state,
)

pytestmark = pytest.mark.unit

_CONNECTIONS = (
    "omnimarket.nodes.node_model_setup_effect.handlers.handler_endpoint_connections"
)

__all__ = ["pinned", "server", "state"]

_KEY = "sk-or-v1-" + "a" * 48
_CONNECTION_KEY = "connection-secret-value"


def _everything() -> dict[str, Any]:
    """All a removal can change, as the user and delegation read it."""
    files = (
        _models("list", "--json").output,
        _models("connections", "--json").output,
    )
    overlay = local_model_tests_path().parent / "bifrost_overrides.yaml"
    store = LocalByokCredentialStore()
    connections = read_named_connections()
    return {
        "listed": files,
        "key": _stored_key(),
        "models": resolve_local_byok_credential_models("openrouter"),
        "connections": connections,
        "connection_keys": [
            asyncio.run(store.get_secret(str(c["secret_ref"])))
            for c in connections
            if c["secret_ref"]
        ],
        "files": [
            path.read_text() if path.is_file() else None
            for path in (overlay, local_model_tests_path(), first_choice_path())
        ],
    }


def _set_up(server: str, monkeypatch: pytest.MonkeyPatch) -> None:
    added = _models("add", "openrouter", "--model", _KEY_A, "--model", _KEY_B, key=_KEY)
    assert added.exit_code == 0, added.output
    local = _add_local(server, "stub-coder-local", "local-stub-b")
    assert local.exit_code == 0, local.output
    first = _models("first", "openrouter", _KEY_B)
    assert first.exit_code == 0, first.output
    # The connection handler keeps its own name for the store's path.
    db_path = local_model_tests_path().with_name("delegation.sqlite")
    monkeypatch.setattr(f"{_CONNECTIONS}.default_evidence_db_path", lambda: db_path)
    monkeypatch.setattr(
        f"{_CONNECTIONS}.HandlerEndpointModels.handle",
        lambda _self, request: ModelEndpointModelsResult(
            url=request.url,
            status="ready",
            models=("model-one", "model-two"),
        ),
    )
    connected = HandlerEndpointConnections().handle(
        ModelEndpointConnectionRequest(
            operation="connect",
            connection_id="workbench",
            url="http://192.0.2.10:8000/v1",
            models=("model-one", "model-two"),
            key=SecretStr(_CONNECTION_KEY),
        )
    )
    # Its pinned test needs a live server; the connection is saved either way.
    assert read_named_connections(), connected.message


def _remove(command: tuple[str, ...]) -> Any:
    if command[0] == "remove-connection":
        return CliRunner().invoke(remove_connection_command, list(command[1:]))
    return _models(*command)


_REMOVALS: dict[str, tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = {
    # name: (command, hosted providers it reads, connections it reads)
    "one_hosted_model": (
        ("remove", "openrouter", "--model", _KEY_B),
        ("openrouter",),
        (),
    ),
    "a_hosted_provider": (
        ("remove", "openrouter", "--allow-last"),
        ("openrouter",),
        (),
    ),
    "one_local_model": (("remove", "local", "--model", "local-stub-b"), (), ()),
    "every_local_model": (("remove", "local"), (), ()),
    "a_connection": (
        ("remove-connection", "workbench", "--yes", "--json"),
        (),
        ("workbench",),
    ),
    "one_connection_model": (
        ("remove-connection", "workbench", "--model", "model-two", "--yes", "--json"),
        (),
        ("workbench",),
    ),
}


@pytest.mark.parametrize("removal", list(_REMOVALS))
def test_undo_restores_exact_state(
    removal: str, server: str, state: Any, pinned: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_up(server, monkeypatch)
    command, providers, connections = _REMOVALS[removal]
    before = _everything()

    snapshot = model_removal_undo.take(providers, connections)
    removed = _remove(command)
    assert removed.exit_code == 0, removed.output
    model_removal_undo.seal(snapshot)
    assert _everything() != before, "the removal changed nothing"

    assert model_removal_undo.put_back(snapshot)

    assert _everything() == before


def test_undo_does_not_overwrite_a_later_change(
    server: str, state: Any, pinned: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_up(server, monkeypatch)
    snapshot = model_removal_undo.take(("openrouter",), ())
    assert _models("remove", "openrouter", "--model", _KEY_B).exit_code == 0
    model_removal_undo.seal(snapshot)
    # Another session changes the setup before u is pressed.
    assert _models("remove", "local", "--model", "local-stub-b").exit_code == 0
    after = _everything()

    assert not model_removal_undo.put_back(snapshot)

    assert _everything() == after


def test_a_snapshot_never_shows_a_key(
    server: str, state: Any, pinned: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_up(server, monkeypatch)
    snapshot = model_removal_undo.take(("openrouter",), ("workbench",))

    shown = f"{snapshot!r} {snapshot.before!r}"

    assert _KEY not in shown
    assert _CONNECTION_KEY not in shown
