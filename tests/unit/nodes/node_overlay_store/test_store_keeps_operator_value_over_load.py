# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The store wins over the overlay loader: an operator-set value survives every load (OMN-27019).

Measured on dev 2026-12-07: a set put placeholder-chat-model-b on the local rungs of ``delegation_routing`` (revision 3,
operator path ``local_endpoints``). The loader's hourly assertion at 02:52:44Z (revision 4) read no live record,
because no loader overlay sets ``live_read_window_s``, and published the overlay home's document. The store kept
``local_endpoints`` marked operator-set but took the home's document whole, so the routing went back to
Inkling-2-Mini and the 25% Qwen3.8-27B spread while the record still claimed an operator value.

The store is the one place every load passes, so it keeps the value: at each path the held record marks
operator-set, the held value goes into the stored document, every other setting takes the load's value, and one
WARNING line names each path where the load disagreed.
"""

from __future__ import annotations

import copy
import json
import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import JsonValue

from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.handlers.overlay_store.store_postgres import PostgresOverlayStore
from omnimarket.models.overlay_store import (
    ModelOverlaySettingAudit,
    ModelOverlayStoreWrite,
    document_digest,
)

pytestmark = pytest.mark.unit

OVERLAY = "delegation_routing"
PATH = "local_endpoints"
T0 = datetime(2026, 12, 7, 1, 52, 44, tzinfo=UTC)
ENDPOINT = "http://192.0.2.201:8112/v1/chat/completions"


def _row(backend_id: str, model: str, **extra: JsonValue) -> dict[str, JsonValue]:
    return {
        "backend_id": backend_id,
        "provider": "local",
        "tier": "local",
        "endpoint_url": ENDPOINT,
        "model_name": model,
        **extra,
    }


def home_document(harness_model: str = "gpt-6-luna") -> dict[str, JsonValue]:
    """What the overlay home holds: the old local models and a 25% spread peer."""
    return {
        "schema_version": "delegation_routing_overlay.v1",
        "harness_backends": [
            {"backend_id": "harness-codex", "model_name": harness_model}
        ],
        PATH: {
            "backends": [
                _row("local-coder", "Inkling-2-Mini"),
                _row("local-heavy-reasoning", "Inkling-2-Mini"),
                _row(
                    "local-omnipc2-chat",
                    "placeholder-chat-model-a",
                    placement={"mode": "spread", "weight": 0.25},
                ),
            ]
        },
    }


OPERATOR_VALUE: JsonValue = {
    "backends": [
        _row("local-coder", "placeholder-chat-model-b", max_tokens=16384),
        _row("local-heavy-reasoning", "placeholder-chat-model-b", max_tokens=16384),
        _row("local-omnipc2-chat", "placeholder-chat-model-b", max_tokens=16384),
    ]
}


def _load(document: dict[str, JsonValue], at: datetime) -> ModelOverlayStoreWrite:
    return ModelOverlayStoreWrite(
        overlay_id=OVERLAY,
        digest=document_digest(document),
        document=document,
        source_ref=f"{OVERLAY}@7f066f45",
        loaded_by="overlay-store-load",
        loaded_at=at,
    )


def _set(based_on: int, at: datetime) -> ModelOverlayStoreWrite:
    document = home_document()
    document[PATH] = copy.deepcopy(OPERATOR_VALUE)
    return ModelOverlayStoreWrite(
        overlay_id=OVERLAY,
        digest=document_digest(document),
        document=document,
        source_ref=f"{OVERLAY}@7f066f45",
        loaded_by="store-wins-0340",
        loaded_at=at,
        operator_paths=(PATH,),
        write_id="11d69e5dfca7411fb299abcc15c9f05b",
        based_on_revision=based_on,
        audit=ModelOverlaySettingAudit(
            overlay_id=OVERLAY,
            key=PATH,
            setting_path=PATH,
            actor="store-wins-0340",
            previous_present=True,
            previous_value=home_document()[PATH],
            new_value=OPERATOR_VALUE,
            document_digest=document_digest(document),
            set_at=at,
        ),
    )


async def _recorded_revision_three(store: InMemoryOverlayStore) -> None:
    """Two loads and the operator's set: revision 3 holds the operator value."""
    await store.apply_write(_load(home_document("gpt-6"), T0))
    await store.apply_write(_load(home_document(), T0 + timedelta(minutes=1)))
    reply = await store.apply_write(_set(2, T0 + timedelta(minutes=33)))
    assert reply.revision == 3


@pytest.mark.asyncio
async def test_a_loader_pass_after_revision_three_keeps_the_operator_value(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = InMemoryOverlayStore()
    await _recorded_revision_three(store)

    # The loader's hourly assertion: the overlay home's document, no operator paths, and a harness change of main.
    with caplog.at_level(logging.WARNING):
        reply = await store.apply_write(
            _load(home_document("gpt-6-luna-2"), T0 + timedelta(hours=1))
        )

    current = await store.read_current(OVERLAY)
    assert current is not None
    document = current["document"]
    assert isinstance(document, dict)
    assert document[PATH] == OPERATOR_VALUE
    operator_paths = current["operator_paths"]
    assert isinstance(operator_paths, (list, tuple, set, frozenset))
    assert list(operator_paths) == [PATH]
    # Every setting no operator set takes the load's value.
    assert document["harness_backends"] == [
        {"backend_id": "harness-codex", "model_name": "gpt-6-luna-2"}
    ]
    assert current["digest"] == document_digest(document)
    assert reply.revision == 4
    loud = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(loud) == 1
    assert PATH in loud[0].getMessage()
    assert OVERLAY in loud[0].getMessage()
    # A value is never printed: the line carries digests.
    assert "Inkling" not in loud[0].getMessage()
    assert "placeholder-chat-model-b" not in loud[0].getMessage()


@pytest.mark.asyncio
async def test_a_load_that_agrees_with_the_operator_value_is_quiet(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = InMemoryOverlayStore()
    await _recorded_revision_three(store)
    agreeing = home_document()
    agreeing[PATH] = copy.deepcopy(OPERATOR_VALUE)
    with caplog.at_level(logging.WARNING):
        reply = await store.apply_write(_load(agreeing, T0 + timedelta(hours=1)))
    assert reply.revision == 3  # nothing changed, so no new revision
    assert not [r for r in caplog.records if r.levelno == logging.WARNING]


@pytest.mark.asyncio
async def test_every_later_loader_pass_keeps_it() -> None:
    store = InMemoryOverlayStore()
    await _recorded_revision_three(store)
    for hour in range(1, 4):
        await store.apply_write(_load(home_document(), T0 + timedelta(hours=hour)))
    current = await store.read_current(OVERLAY)
    assert current is not None
    document = current["document"]
    assert isinstance(document, dict)
    assert document[PATH] == OPERATOR_VALUE
    # Each pass merges to the document revision 3 holds, so no pass numbers a new revision.
    assert current["revision"] == 3


class _Connection:
    """One overlay's held row (revision 3, the operator value) and every statement the store runs."""

    def __init__(self, held: dict[str, Any]) -> None:
        self.held = held
        self.executed: list[tuple[str, tuple[Any, ...]]] = []

    async def execute(self, sql: str, *args: Any) -> None:
        self.executed.append((sql, args))

    async def fetchval(self, sql: str, *args: Any) -> Any:
        if "max(last_loaded_at)" in sql:
            return T0 + timedelta(minutes=33)
        if "revision FROM" in sql:
            return 3
        return None

    async def fetchrow(self, sql: str, *args: Any) -> dict[str, Any] | None:
        return self.held

    @asynccontextmanager
    async def transaction(self) -> Any:
        yield


class _Pool:
    def __init__(self, connection: _Connection) -> None:
        self._connection = connection

    @asynccontextmanager
    async def acquire(self) -> Any:
        yield self._connection


@pytest.mark.asyncio
async def test_the_postgres_store_keeps_the_operator_value_over_a_load(
    caplog: pytest.LogCaptureFixture,
) -> None:
    held_document = home_document()
    held_document[PATH] = copy.deepcopy(OPERATOR_VALUE)
    connection = _Connection(
        {
            "digest": document_digest(held_document),
            "document": json.dumps(held_document),
            "operator_paths": json.dumps([PATH]),
        }
    )
    store = PostgresOverlayStore(_Pool(connection))
    with caplog.at_level(logging.WARNING):
        reply = await store.apply_write(
            _load(home_document("gpt-6-luna-2"), T0 + timedelta(hours=1))
        )

    upsert = next(
        args
        for sql, args in connection.executed
        if "INSERT INTO" in sql and "document" in sql
    )
    stored = json.loads(upsert[2])
    assert stored[PATH] == OPERATOR_VALUE
    assert stored["harness_backends"][0]["model_name"] == "gpt-6-luna-2"
    assert upsert[1] == document_digest(stored)
    assert json.loads(upsert[-1]) == [PATH]
    assert reply.revision == 4
    assert [r for r in caplog.records if r.levelno == logging.WARNING]
