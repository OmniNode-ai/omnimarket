# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Claude API only when no local model server has a free place (OMN-27099)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from omnibase_core.container import ModelONEXContainer
from omnibase_core.enums.enum_delegation_traffic_class import (
    EnumDelegationTrafficClass,
)
from omnibase_core.models.delegation.wire import (
    ModelDelegationRequest,
    ModelRoutingIntent,
)
from omnibase_core.runtime.runtime_local import RuntimeLocal, load_workflow_contract
from omnibase_infra.runtime.auto_wiring.discovery import (
    discover_contracts_from_paths,
)
from omnibase_infra.runtime.auto_wiring.handler_wiring import PayloadTypeMatcher

from omnimarket.models.delegation.model_claude_backend_first_request import (
    ModelClaudeBackendFirstRequest,
)
from omnimarket.models.delegation.model_endpoint_load import ModelEndpointLoad
from omnimarket.models.delegation.model_endpoint_load_snapshot import (
    ModelEndpointLoadSnapshot,
)
from omnimarket.models.overlay_documents.model_claude_api_credits_overlay import (
    ModelClaudeApiCreditsOverlay,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers import (
    handler_claude_backend_first as claude_first_module,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_claude_backend_first import (
    HandlerClaudeBackendFirst,
    claude_backend_first,
    no_local_place_free,
)
from omnimarket.projection.tenant_isolation import HOUSE_TENANT_UUID
from tests.unit.delegation.test_claude_api_bus_route_omn27099 import (
    BACKEND,
    CREDITS,
    OVERLAY,
)

pytestmark = pytest.mark.unit

WHEN_FULL_CLASS = "documentation"


def _load(
    backend_ref: str = "local-a",
    *,
    waiting: int | None = 0,
    running: int | None = 0,
    house_places: int | None = None,
) -> ModelEndpointLoad:
    return ModelEndpointLoad(
        backend_ref=backend_ref,
        waiting=waiting,
        running=running,
        house_places=house_places,
    )


def _snapshot(*loads: ModelEndpointLoad) -> ModelEndpointLoadSnapshot:
    return ModelEndpointLoadSnapshot(
        as_of=datetime(2026, 1, 1, tzinfo=UTC), loads=tuple(loads)
    )


def _when_full_credits() -> ModelClaudeApiCreditsOverlay:
    return CREDITS.model_copy(
        update={"routes_when_local_full": {WHEN_FULL_CLASS: BACKEND}}
    )


def _dispatch(task_type: str, **over: Any) -> dict[str, Any]:
    return {
        "prompt": "Review this invented change.",
        "task_type": task_type,
        "wait": True,
        "tenant_id": str(HOUSE_TENANT_UUID),
        **over,
    }


@pytest.mark.parametrize(
    ("snapshot", "expected"),
    [
        (None, False),
        (_snapshot(), False),
        (_snapshot(_load(waiting=None, running=None)), False),
        (_snapshot(_load(waiting=0, running=2, house_places=2)), True),
        (_snapshot(_load(waiting=0, running=1, house_places=2)), False),
        (_snapshot(_load(waiting=1, running=1, house_places=2)), True),
        (_snapshot(_load(waiting=0, running=0, house_places=None)), False),
        (_snapshot(_load(waiting=0, running=None, house_places=None)), False),
        (_snapshot(_load(waiting=None, running=None, house_places=None)), False),
        (_snapshot(_load(waiting=0, running=1, house_places=None)), False),
        (_snapshot(_load(waiting=0, running=4, house_places=None)), False),
        (_snapshot(_load(waiting=1, running=4, house_places=None)), True),
        (_snapshot(_load(waiting=1, running=0, house_places=None)), True),
        (
            _snapshot(
                _load("local-a", waiting=0, running=2, house_places=2),
                _load("local-b", waiting=0, running=1, house_places=2),
            ),
            False,
        ),
        (
            _snapshot(
                _load("local-a", waiting=0, running=2, house_places=2),
                _load("local-b", waiting=None, running=None),
            ),
            True,
        ),
        (
            _snapshot(
                _load("local-a", waiting=0, running=2, house_places=2),
                _load("local-b", waiting=0, running=1, house_places=None),
            ),
            False,
        ),
        (
            _snapshot(
                _load("local-a", waiting=0, running=2, house_places=2),
                _load("local-b", waiting=1, running=1, house_places=None),
            ),
            True,
        ),
    ],
)
def test_claude_only_when_local_full_no_local_place_free_table(
    snapshot: ModelEndpointLoadSnapshot | None, expected: bool
) -> None:
    assert no_local_place_free(snapshot) is expected


def test_claude_only_when_local_full_full_servers_give_the_backend() -> None:
    full = _snapshot(_load(waiting=0, running=2, house_places=2))
    assert (
        claude_backend_first(
            _dispatch(WHEN_FULL_CLASS),
            OVERLAY,
            _when_full_credits,
            load=lambda: full,
        )
        == BACKEND
    )


def test_claude_only_when_local_full_one_free_server_gives_none() -> None:
    free = _snapshot(_load(waiting=0, running=1, house_places=2))
    assert (
        claude_backend_first(
            _dispatch(WHEN_FULL_CLASS),
            OVERLAY,
            _when_full_credits,
            load=lambda: free,
        )
        is None
    )


def test_claude_only_when_local_full_routes_class_never_reads_load() -> None:
    def forbidden() -> ModelEndpointLoadSnapshot | None:
        raise AssertionError("load must not be read for a routes class")

    assert (
        claude_backend_first(
            _dispatch("code_review"), OVERLAY, lambda: CREDITS, load=forbidden
        )
        == BACKEND
    )


def test_claude_only_when_local_full_synthetic_request_gives_none() -> None:
    full = _snapshot(_load(waiting=0, running=2, house_places=2))
    synthetic = SimpleNamespace(traffic_class=EnumDelegationTrafficClass.SYNTHETIC)
    assert (
        claude_backend_first(
            _dispatch(WHEN_FULL_CLASS, provenance=synthetic),
            OVERLAY,
            _when_full_credits,
            load=lambda: full,
        )
        is None
    )


def test_claude_only_when_local_full_raising_load_reader_gives_none() -> None:
    def broken() -> ModelEndpointLoadSnapshot | None:
        raise RuntimeError("snapshot unavailable")

    assert (
        claude_backend_first(
            _dispatch(WHEN_FULL_CLASS), OVERLAY, _when_full_credits, load=broken
        )
        is None
    )


def test_claude_only_when_local_full_routes_beat_the_new_field_without_reading_load() -> (
    None
):
    def forbidden() -> ModelEndpointLoadSnapshot | None:
        raise AssertionError("routes must be read before routes_when_local_full")

    both = CREDITS.model_copy(
        update={
            "routes": {WHEN_FULL_CLASS: BACKEND},
            "routes_when_local_full": {WHEN_FULL_CLASS: BACKEND},
        }
    )
    assert (
        claude_backend_first(
            _dispatch(WHEN_FULL_CLASS), OVERLAY, lambda: both, load=forbidden
        )
        == BACKEND
    )


def test_claude_only_when_local_full_only_the_new_field_needs_never_send_words() -> (
    None
):
    with pytest.raises(ValueError, match="routes need never_send"):
        ModelClaudeApiCreditsOverlay.model_validate(
            {"routes_when_local_full": {WHEN_FULL_CLASS: BACKEND}}
        )


# --- the routing entry itself: the entry, never a top-level handler block ---

CONTRACT_PATH = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_delegation_routing_reducer"
    / "contract.yaml"
)


def test_routing_entry_direct_call_resolves_as_at_the_merge_base(
    tmp_path: Path,
) -> None:
    """A direct call of the node resolves no handler, exactly as on dev.

    The contract declares no terminal_event, no handler_routing.default_handler
    and (after this change) no top-level handler block, so RuntimeLocal's own
    resolver answers none and the run fails closed instead of running a class
    the bus never dispatches.
    """
    runtime = RuntimeLocal(CONTRACT_PATH, state_root=tmp_path)
    runtime._contract = load_workflow_contract(CONTRACT_PATH)
    assert runtime._resolve_handler_spec() is None


def test_routing_entry_wiring_offers_a_routing_intent_to_no_handler_but_routing_intent() -> (
    None
):
    """The runtime's own wiring type-scopes each entry by its event_model."""
    manifest = discover_contracts_from_paths([CONTRACT_PATH])
    assert len(manifest.contracts) == 1
    entries = manifest.contracts[0].handler_routing.handlers
    by_operation = {entry.operation: entry for entry in entries}
    assert set(by_operation) == {"delegation_routing", "claude_backend_first"}
    matchers = {
        operation: PayloadTypeMatcher(entry.event_model)
        for operation, entry in by_operation.items()
    }
    intent = ModelRoutingIntent(
        payload=ModelDelegationRequest(
            prompt="Review this change.",
            task_type="documentation",
            correlation_id=str(uuid4()),
            emitted_at=datetime.now(UTC),
        )
    )
    record = ModelClaudeBackendFirstRequest(dispatch=_dispatch(WHEN_FULL_CLASS))
    assert matchers["delegation_routing"](intent) is True
    assert matchers["claude_backend_first"](intent) is False
    assert matchers["claude_backend_first"](record) is True
    assert matchers["delegation_routing"](record) is False


def test_routing_entry_handler_answers_the_same_as_claude_backend_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    full = _snapshot(_load(waiting=0, running=2, house_places=2))
    free = _snapshot(_load(waiting=0, running=1, house_places=2))
    monkeypatch.setattr(
        claude_first_module, "load_delegation_routing_overlay", lambda: OVERLAY
    )
    monkeypatch.setattr(
        claude_first_module, "load_claude_api_credits", _when_full_credits
    )
    monkeypatch.setattr(claude_first_module, "read_spread_load_snapshot", lambda: full)
    handler = HandlerClaudeBackendFirst(
        container=cast("ModelONEXContainer", SimpleNamespace())
    )
    goes = ModelClaudeBackendFirstRequest(dispatch=_dispatch(WHEN_FULL_CLASS))
    assert handler.handle(goes) == claude_backend_first(
        _dispatch(WHEN_FULL_CLASS), OVERLAY, _when_full_credits, load=lambda: full
    )
    assert handler.handle(goes) == BACKEND
    monkeypatch.setattr(claude_first_module, "read_spread_load_snapshot", lambda: free)
    stays = ModelClaudeBackendFirstRequest(dispatch=_dispatch(WHEN_FULL_CLASS))
    assert handler.handle(stays) == claude_backend_first(
        _dispatch(WHEN_FULL_CLASS), OVERLAY, _when_full_credits, load=lambda: free
    )
    assert handler.handle(stays) is None
