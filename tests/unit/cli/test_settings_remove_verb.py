# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex settings remove``: delete one declared setting's stored value, with the set's audit row and revision check.

The command runs end to end: the click command, the setter node's argument parsing and handler, the projection and the
in-memory store, joined by the loopback broker the setter's own tests use. Only the bus opening is replaced.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
from collections.abc import Mapping
from datetime import timedelta
from typing import Any

import pytest
from click.testing import CliRunner, Result

from omnimarket.handlers.overlay_store.store_postgres import PostgresOverlayStore
from omnimarket.handlers.settings import settings_cli
from omnimarket.handlers.settings.settings_cli import settings_group
from omnimarket.models.overlay_store import (
    ModelOverlayStoreRecord,
    ModelOverlayStoreWrite,
    document_digest,
)
from omnimarket.nodes.node_overlay_setting_set_effect import (
    runtime_overlay_setting_set as runtime,
)
from tests.unit.nodes.node_projection_overlay_store.support import (
    AUDIT_TOPIC,
    NOW,
    Loopback,
)

pytestmark = pytest.mark.unit

OVERLAY_ID = "runtime_contract_hotload"
KEY = "lanes.lane-a.lazy_start"
PATH = "lanes/lane-a/lazy_start"
ACTOR = "remove-test"
REPOSITORY_VALUE: dict[str, Any] = {
    "ingress_contract": "node_old_ingress",
    "budget_seconds": 60.0,
    "max_retries": 1,
    "boot_contracts": ["node_a"],
}
OPERATOR_VALUE: dict[str, Any] = {**REPOSITORY_VALUE, "max_retries": 3}


def _document(lazy_start: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "lanes": {
            "lane-a": {
                "enabled": True,
                "mode": "full_load",
                "allowed_environments": ["dev"],
                "lazy_start": dict(lazy_start),
            }
        },
    }


def _load(
    overlay_id: str, document: dict[str, Any], *, minutes_ago: float
) -> dict[str, Any]:
    return ModelOverlayStoreRecord(
        overlay_id=overlay_id,
        digest=document_digest(document),
        document=document,
        source_ref=f"{overlay_id}@abc123",
        loaded_by="loader",
        loaded_at=NOW - timedelta(minutes=minutes_ago),
    ).model_dump(mode="json", exclude={"operator_paths", "revision"})


@pytest.fixture
def loop(monkeypatch: pytest.MonkeyPatch) -> Loopback:
    """A store holding the repository's document, with an operator value set at ``KEY``."""
    broker = Loopback()
    # The loopback's handler counts its write ids from zero; the command opens a new one per run, as uuid4 does.
    ids = itertools.count()

    async def run(request: Any, *_: Any) -> Any:
        handler = broker.handler(write_ids=[f"run-{next(ids)}"])
        return await handler.handle(request)

    monkeypatch.setattr(runtime, "_run", run)
    monkeypatch.setattr(runtime, "load_structured_overlay", lambda *_a, **_k: None)
    document = _document(REPOSITORY_VALUE)
    asyncio.run(broker.deliver(_load(OVERLAY_ID, document, minutes_ago=20)))
    done = _invoke("set", OVERLAY_ID, KEY, _json(OPERATOR_VALUE), "--actor", ACTOR)
    assert done.exit_code == 0, done.output
    return broker


def _json(value: Any) -> str:
    return json.dumps(value)


def _invoke(*args: str) -> Result:
    return CliRunner().invoke(settings_group, list(args))


def _record(broker: Loopback, overlay_id: str = OVERLAY_ID) -> Mapping[str, Any]:
    record = asyncio.run(broker.store.read_current(overlay_id))
    assert record is not None
    return record


def _lane(broker: Loopback) -> Mapping[str, Any]:
    lane: Mapping[str, Any] = _record(broker)["document"]["lanes"]["lane-a"]
    return lane


def test_remove_deletes_the_stored_value_with_an_audit_row(loop: Loopback) -> None:
    before = _record(loop)
    assert before["operator_paths"] == [PATH]

    done = _invoke("remove", OVERLAY_ID, KEY, "--actor", ACTOR)

    assert done.exit_code == 0, done.output
    after = _record(loop)
    assert "lazy_start" not in _lane(loop)
    assert after["revision"] == before["revision"] + 1
    assert list(after.get("operator_paths") or []) == []
    audit = loop.on(AUDIT_TOPIC)[-1]
    assert audit["removed"] is True
    assert audit["actor"] == ACTOR
    assert audit["setting_path"] == PATH
    assert audit["previous_present"] is True
    assert audit["previous_value"] == OPERATOR_VALUE
    assert audit["new_value"] is None
    provenance = asyncio.run(loop.store.read_provenance(OVERLAY_ID))
    assert provenance[PATH].source.value == "removed"
    assert provenance[PATH].revision == after["revision"]


def test_a_set_still_writes_the_audit_row_it_wrote_before(loop: Loopback) -> None:
    audit = loop.on(AUDIT_TOPIC)[-1]
    assert "removed" not in audit
    assert "removed_paths" not in loop.delivered[-1]


def test_the_next_load_fills_a_removed_setting_from_the_repository(
    loop: Loopback,
) -> None:
    newer = _load(OVERLAY_ID, _document(REPOSITORY_VALUE), minutes_ago=-1)
    asyncio.run(loop.deliver(newer))
    assert _lane(loop)["lazy_start"] == OPERATOR_VALUE  # the control: a set value stays

    assert _invoke("remove", OVERLAY_ID, KEY, "--actor", ACTOR).exit_code == 0
    asyncio.run(
        loop.deliver(_load(OVERLAY_ID, _document(REPOSITORY_VALUE), minutes_ago=-2))
    )

    assert _lane(loop)["lazy_start"] == REPOSITORY_VALUE


def test_remove_refuses_a_stale_revision_and_writes_nothing(loop: Loopback) -> None:
    held = _record(loop)
    audits = len(loop.on(AUDIT_TOPIC))
    stale = str(held["revision"] - 1)

    refused = _invoke(
        "remove", OVERLAY_ID, KEY, "--actor", ACTOR, "--expect-revision", stale
    )

    assert refused.exit_code != 0
    assert _record(loop) == held
    assert len(loop.on(AUDIT_TOPIC)) == audits
    current = str(held["revision"])
    done = _invoke(
        "remove", OVERLAY_ID, KEY, "--actor", ACTOR, "--expect-revision", current
    )
    assert done.exit_code == 0, done.output


def test_remove_refuses_a_setting_that_is_not_declared(
    loop: Loopback, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        settings_cli, "_set_main", lambda _argv: pytest.fail("the setter was called")
    )
    held = _record(loop)

    refused = _invoke("remove", OVERLAY_ID, "lanes.lane-a.mode", "--actor", ACTOR)

    assert refused.exit_code != 0
    assert "lanes.lane-a.mode" in refused.output
    assert _record(loop) == held


def test_remove_refuses_a_declared_setting_with_no_stored_value(
    loop: Loopback,
) -> None:
    held = _record(loop)
    published = len(loop.delivered)

    refused = _invoke("remove", OVERLAY_ID, "lanes.lane-z.lazy_start", "--actor", ACTOR)

    assert "The setting was not changed" in refused.output
    assert _record(loop) == held
    assert len(loop.delivered) == published


def test_remove_refuses_when_the_overlay_model_needs_the_setting(
    loop: Loopback,
) -> None:
    overlay = "delegation_check_responders"
    document = {"schema_version": 1, "responders": ["a"]}
    asyncio.run(loop.deliver(_load(overlay, document, minutes_ago=20)))
    held = _record(loop, overlay)
    published = len(loop.delivered)

    refused = _invoke("remove", overlay, "responders", "--actor", ACTOR)

    assert "The setting was not changed" in refused.output
    assert _record(loop, overlay) == held
    assert len(loop.delivered) == published


class _Connection:
    """Answers the reads of one set and keeps the statements the Postgres store runs."""

    def __init__(self, held: Mapping[str, Any]) -> None:
        self.held = held
        self.executed: list[tuple[str, tuple[Any, ...]]] = []

    async def fetchval(self, query: str, *_: Any) -> Any:
        return 4 if "overlay_store_revision" in query else None

    async def fetchrow(self, *_: Any) -> Any:
        return self.held

    async def execute(self, query: str, *args: Any) -> None:
        self.executed.append((query, args))

    @contextlib.asynccontextmanager
    async def transaction(self) -> Any:
        yield

    @contextlib.asynccontextmanager
    async def acquire(self) -> Any:
        yield self


def test_the_postgres_store_drops_the_removed_path_and_deletes_no_row(
    loop: Loopback,
) -> None:
    assert _invoke("remove", OVERLAY_ID, KEY, "--actor", ACTOR).exit_code == 0
    write = ModelOverlayStoreWrite.model_validate(loop.delivered[-1])
    other = "lanes/lane-b/lazy_start"
    connection = _Connection(
        {"digest": "d", "document": "{}", "operator_paths": _json([PATH, other])}
    )

    asyncio.run(
        PostgresOverlayStore(connection).apply_write(
            write.model_copy(update={"based_on_revision": 4})
        )
    )

    upsert = next(
        args
        for query, args in connection.executed
        if "INSERT INTO omninode_internal.overlay_store\n" in query
    )
    assert upsert[-1] == _json([other])
    provenance = [
        args
        for query, args in connection.executed
        if "overlay_store_provenance" in query
    ]
    assert [(args[1], args[2]) for args in provenance] == [(PATH, "removed")]
    assert not any("DELETE" in query for query, _ in connection.executed)
