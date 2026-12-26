# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A bound of the batch ingest door is set through the store's writer process, on a settings store the table never saw.

The settings store starts as the cloud one stands: the door's record at revision 2, written before any writer ran beside
it, and an empty table. The set command, the writer process and the Valkey store are the real ones; the broker is the
loopback, the table is the in-memory store and the Valkey client is a dictionary.
"""

from __future__ import annotations

import copy
import json
import logging
import types
from pathlib import Path
from typing import Any, Literal

import pytest
import yaml
from pydantic import JsonValue

from omnimarket.handlers.overlay_store.store_backend_registry import (
    StoreWiringRefusedError,
)
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.handlers.overlay_store.store_valkey import ValkeyOverlayStore
from omnimarket.models.overlay_store import document_digest
from omnimarket.nodes.node_gateway_batch_ingest_effect.asgi import mount_ceiling
from omnimarket.nodes.node_gateway_batch_ingest_effect.overlay import (
    ModelBatchIngestOverlay,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingBaseDigestMismatchError,
    SettingBaseRevisionStaleError,
    SettingNotDeclaredError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_result import (
    ModelOverlaySettingSetResult,
)
from omnimarket.nodes.node_projection_overlay_store.runtime_overlay_store_writer import (
    OverlayStoreWriterProcess,
    declared_overlay_ids,
)
from tests.unit.nodes.node_projection_overlay_store.support import (
    AUDIT_TOPIC,
    SNAPSHOT_TOPIC,
    Loopback,
)

pytestmark = pytest.mark.unit

DOOR = "node_gateway_batch_ingest_effect"
KEY = "limits.max_body_bytes"
OLD, NEW = 262144, 1048576
ACTOR = "settings-lane"
DOCUMENT: dict[str, Any] = yaml.safe_load(
    (
        Path(__file__).resolve().parents[4]
        / "src/omnimarket/nodes/node_gateway_batch_ingest_effect/overlay.example.yaml"
    ).read_text(encoding="utf-8")
)
DIGEST = document_digest(DOCUMENT)


class Client:
    """The two calls the Valkey store makes, over a dictionary."""

    def __init__(self) -> None:
        self.held: dict[str, str] = {}

    async def get(self, name: str, /) -> str | None:
        return self.held.get(name)

    async def set(self, name: str, value: str, /) -> object:
        self.held[name] = value
        return True


class Writer(OverlayStoreWriterProcess):
    def db_for(
        self, table: str, *, operation: Literal["read", "write"] = "write"
    ) -> Any:
        return types.SimpleNamespace(pool=None)


class Cloud:
    """The settings store as it stands, the writer beside it and the set command's bus."""

    def __init__(self, record: dict[str, Any] | None = None) -> None:
        self.client = Client()
        self.store = ValkeyOverlayStore(self.client, key_prefix="env:settings")
        self.client.held[f"env:settings:{DOOR}"] = json.dumps(
            door_record() if record is None else record
        )
        self.table = InMemoryOverlayStore()
        self.loop: Any = Loopback(self.table)
        self.writer = Writer(
            overlay_ids=(DOOR, "node_concord_bridge_effect"),
            publish_keyed_fn=self.loop._publish_keyed,
            store_factory=lambda _pool: self.table,
            mirror_store_factory=lambda: self.store,
        )
        self.loop.runner = self.writer
        self.sets = 0

    async def set(
        self, value: JsonValue, *, key: str = KEY, **guard: Any
    ) -> ModelOverlaySettingSetResult:
        self.sets += 1
        # Each set has its own write id, as each command has: a repeated id is answered as a redelivery and applies nothing.
        result: ModelOverlaySettingSetResult = await self.loop.handler(
            write_ids=[f"set-{self.sets}"]
        ).handle(
            ModelOverlaySettingSetRequest(
                overlay_id=DOOR, key=key, value=value, actor=ACTOR, **guard
            )
        )
        return result

    async def served(self) -> dict[str, Any]:
        """The record the door reads when it starts."""
        held = await self.store.read_current(DOOR)
        assert held is not None
        return dict(held)


def door_record(**changes: Any) -> dict[str, Any]:
    return {
        "overlay_id": DOOR,
        "revision": 2,
        "document": copy.deepcopy(DOCUMENT),
        "digest": DIGEST,
        "source_ref": "mounted-overlay",
        "loaded_by": "before-the-writer",
        "loaded_at": "2026-11-23T21:20:00+00:00",
        **changes,
    }


def limits(record: dict[str, Any]) -> dict[str, Any]:
    found: dict[str, Any] = record["document"]["limits"]
    return found


async def test_the_limit_is_raised_on_the_record_the_door_reads() -> None:
    cloud = Cloud()
    assert await cloud.writer.assert_held() == 1
    result = await cloud.set(NEW, expected_revision=2, expected_digest=DIGEST[:8])

    assert (result.revision, result.previous_value, result.new_value) == (3, OLD, NEW)
    served = await cloud.served()
    assert (served["revision"], served["digest"]) == (3, result.digest)
    expected = copy.deepcopy(DOCUMENT)
    expected["limits"]["max_body_bytes"] = NEW
    assert served["document"] == expected
    # The door honours it: its own model accepts the record, and the value is within the mount's ceiling.
    door = ModelBatchIngestOverlay.model_validate(served["document"])
    assert door.limits.max_body_bytes <= mount_ceiling()[1]


async def test_the_audit_row_names_who_changed_what_and_the_old_value() -> None:
    cloud = Cloud()
    await cloud.writer.assert_held()
    result = await cloud.set(NEW, expected_revision=2)
    assert cloud.table.audit_write_ids == (result.write_id,)
    (row,) = cloud.loop.on(AUDIT_TOPIC)
    assert (row["actor"], row["overlay_id"], row["setting_path"]) == (
        ACTOR,
        DOOR,
        "limits/max_body_bytes",
    )
    assert (row["previous_value"], row["new_value"]) == (OLD, NEW)


async def test_the_old_value_set_back_restores_the_document() -> None:
    cloud = Cloud()
    await cloud.writer.assert_held()
    raised = await cloud.set(NEW, expected_revision=2)
    undone = await cloud.set(
        raised.previous_value,
        expected_revision=raised.revision,
        expected_digest=raised.digest,
    )
    served = await cloud.served()
    assert (served["revision"], undone.digest) == (4, DIGEST)
    assert served["document"] == DOCUMENT


@pytest.mark.parametrize(
    ("guard", "refusal"),
    [
        ({"expected_revision": 1}, SettingBaseRevisionStaleError),
        ({"expected_revision": 3}, SettingBaseRevisionStaleError),
        ({"expected_digest": "0" * 8}, SettingBaseDigestMismatchError),
        (
            {"expected_revision": 2, "expected_digest": "f" * 64},
            SettingBaseDigestMismatchError,
        ),
    ],
)
async def test_a_wrong_revision_or_digest_writes_nothing(
    guard: dict[str, Any], refusal: type[Exception]
) -> None:
    cloud = Cloud()
    await cloud.writer.assert_held()
    before = dict(cloud.client.held)
    with pytest.raises(refusal):
        await cloud.set(NEW, **guard)
    assert (cloud.client.held, cloud.loop.delivered) == (before, [])


@pytest.mark.parametrize(
    ("key", "value", "refusal"),
    [
        ("kafka.lane", "other", SettingNotDeclaredError),
        ("limits.no_such_limit", 1, SettingValueInvalidError),
        # Above what the in-flight bound can hold.
        ("limits.max_body_bytes", 16777216, SettingValueInvalidError),
    ],
)
async def test_an_undeclared_key_or_a_bound_the_door_cannot_honour_writes_nothing(
    key: str, value: JsonValue, refusal: type[Exception]
) -> None:
    cloud = Cloud()
    await cloud.writer.assert_held()
    before = dict(cloud.client.held)
    with pytest.raises(refusal):
        await cloud.set(value, key=key)
    assert (cloud.client.held, cloud.loop.delivered) == (before, [])


async def test_a_record_written_past_the_table_is_never_answered_as_committed_over() -> (
    None
):
    """The settings store moved on after the writer started: the set is judged against it, not against the table."""
    cloud = Cloud()
    await cloud.writer.assert_held()
    cloud.client.held[f"env:settings:{DOOR}"] = json.dumps(door_record(revision=5))
    with pytest.raises(SettingBaseRevisionStaleError, match="revision 5"):
        await cloud.set(NEW, expected_revision=2)
    assert limits(await cloud.served())["max_body_bytes"] == OLD


async def test_every_start_and_renewal_publishes_the_record_a_set_builds_on() -> None:
    cloud = Cloud()
    await cloud.writer.assert_held()
    await cloud.set(NEW, expected_revision=2)
    assert await cloud.writer.assert_held() == 1
    revisions = [r["revision"] for r in cloud.loop.on(SNAPSHOT_TOPIC)]
    assert revisions == [2, 3, 3]


async def test_a_record_that_does_not_hold_together_is_reported_without_its_values(
    caplog: pytest.LogCaptureFixture,
) -> None:
    document = {**DOCUMENT, "claims": {"note": "value-not-for-a-log"}}
    cloud = Cloud(door_record(document=document))
    with caplog.at_level(logging.ERROR):
        assert await cloud.writer.assert_held() == 0
    assert f"{DOOR} not adopted" in caplog.text
    assert "value-not-for-a-log" not in caplog.text


async def test_a_writer_with_no_settings_store_named_does_not_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ONEX_SETTINGS_STORE_KIND", raising=False)
    writer = Writer(overlay_ids=(DOOR,))
    with pytest.raises(StoreWiringRefusedError, match="ONEX_SETTINGS_STORE_KIND"):
        await writer._connect_standalone_databases()


def test_the_writer_renews_the_overlays_the_setter_declares_each_once() -> None:
    ids = declared_overlay_ids()
    assert DOOR in ids
    assert len(ids) == len(set(ids))
