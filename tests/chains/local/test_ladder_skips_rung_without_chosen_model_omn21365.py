# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ladder never sends a request to a rung that has no chosen model (OMN-21365).

A customer key with no model the customer chose (none stored, or one the
catalogue picked) cannot answer: the effect refuses it with
``BYOK_MODEL_NOT_CHOSEN``. The ladder used to send it anyway, so a run ended
``provider_model_not_found`` on the marker ``byok-model-unresolved``, and a run
whose earlier rung had failed reported the missing model instead of that failure.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.handlers.routing.delegation_backend_resolution import (
    resolve_delegation_backend,
)
from omnimarket.handlers.routing.local_byok_route import substitute_local_byok_route
from omnimarket.inference.local_byok_credential_adapter import (
    register_local_byok_credential,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    LocalDelegationDispatchPort,
)
from tests.chains.local.harness import (
    HOUSE_BACKEND_ID,
    PROVIDER_SLUG,
    TASK_TYPE,
    LocalProviderStub,
    house_openrouter_rung,
    install_rungs,
    local_byok_catalogue,
    no_ambient_provider_credentials,
    run_local_delegation,
    shipped_byok_model_name,
    store_model_credential,
    use_local_store,
)

pytestmark = pytest.mark.unit

_KEY = "omn21365-synthetic-value"
_LOCAL_BACKEND_ID = "local-coder"
_PROMPT = "write a function that parses a semver string"


def _register_without_chosen_model(db_path: Path, stored: str) -> None:
    ref = register_local_byok_credential(PROVIDER_SLUG, _KEY, db_path=db_path)
    if stored == "catalogue_pick":
        store_model_credential(
            db_path,
            ref,
            model=shipped_byok_model_name(),
            model_chosen_by="catalogue",
        )


@pytest.mark.parametrize("stored", ["no_model", "catalogue_pick"])
async def test_ladder_skips_rung_without_chosen_model(
    stored: str,
    provider_stub: LocalProviderStub,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """With only such a rung, no request is made and the refusal says what to do."""
    with no_ambient_provider_credentials(monkeypatch):
        db_path = use_local_store(monkeypatch, tmp_path)
        local_byok_catalogue(monkeypatch, tmp_path, provider_stub.completions_url)
        house_openrouter_rung(monkeypatch)
        _register_without_chosen_model(db_path, stored)

        response = await run_local_delegation(
            prompt=_PROMPT, db_path=db_path, correlation_id=uuid4(), backend_id=None
        )

    assert response.status == "failed"
    assert list(response.attempts) == [], response.attempts
    assert provider_stub.payloads == []
    assert "BYOK_MODEL_NOT_CHOSEN" in response.error_message
    assert "--model" in response.error_message
    assert response.terminal_failure_reason == "no_rung_reachable"


async def test_ladder_skips_rung_without_chosen_model_and_keeps_lab_timeout(
    provider_stub: LocalProviderStub,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A lab rung that times out stays the run's named failure."""
    lab = LocalProviderStub(model_id="lab-model", completion_delay_seconds=30.0)
    lab.start()
    try:
        with no_ambient_provider_credentials(monkeypatch):
            db_path = use_local_store(monkeypatch, tmp_path)
            local_byok_catalogue(monkeypatch, tmp_path, provider_stub.completions_url)
            house = house_openrouter_rung(monkeypatch)
            lab_rung: dict[str, Any] = {
                "backend_id": _LOCAL_BACKEND_ID,
                "provider": "local",
                "endpoint_url": lab.completions_url,
                "model_name": "lab-model",
                "tier": "local",
                "timeout_ms": 1000,
                "max_tokens": 4096,
                "capabilities": [TASK_TYPE],
            }
            install_rungs(monkeypatch, [lab_rung, house])
            _register_without_chosen_model(db_path, "no_model")

            def next_rung(_self: LocalDelegationDispatchPort, **kwargs: Any) -> object:
                route = substitute_local_byok_route(
                    resolve_delegation_backend(TASK_TYPE, backend_id=HOUSE_BACKEND_ID)
                )
                if route.backend_id in kwargs.get("excluded_backend_refs", ()):
                    return None
                return route

            monkeypatch.setattr(
                LocalDelegationDispatchPort, "_resolve_next_backend", next_rung
            )
            response = await run_local_delegation(
                prompt=_PROMPT,
                db_path=db_path,
                correlation_id=uuid4(),
                backend_id=None,
            )
    finally:
        lab.stop()

    assert response.status == "failed"
    assert provider_stub.payloads == []
    assert response.attempts, response.error_message
    assert {a.backend_id for a in response.attempts} == {_LOCAL_BACKEND_ID}
    assert "BYOK_MODEL_NOT_CHOSEN" not in response.error_message
    assert "timed out" in response.error_message, response.error_message
    assert response.attempts[-1].failure_class == "timeout"
