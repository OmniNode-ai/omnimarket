# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Each work and message row of a recorded Concord store is published once, whole, and the position survives a restart."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from importlib import resources
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_concord_row_publish_effect.adapters.adapter_concord_store import (
    ConcordStoreError,
    ConcordStoreReader,
)
from omnimarket.nodes.node_concord_row_publish_effect.adapters.adapter_read_position import (
    ReadPositionStore,
)
from omnimarket.nodes.node_concord_row_publish_effect.handlers.handler_concord_row_publish import (
    HandlerConcordRowPublish,
    InMemoryRowPublisher,
)
from omnimarket.nodes.node_concord_row_publish_effect.models.model_concord_row_publish import (
    ModelConcordRowEvent,
    ModelConcordRowPublishRequest,
    ModelConcordRowPublishResult,
)
from omnimarket.nodes.node_concord_row_publish_effect.runtime_concord_row_publish import (
    BusRowPublisher,
    main,
    topic_from_contract,
)

NODE = "node_concord_row_publish_effect"
FIXTURE = Path(__file__).parent / "fixtures" / "recorded_store.sql"
# 2 tasks, 2 task updates, 1 handoff, 1 message.
RECORDED_ROWS = 6


@pytest.fixture
def store(tmp_path: Path) -> Path:
    path = tmp_path / "concord.db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript(FIXTURE.read_text(encoding="utf-8"))
        db.commit()
    return path


async def _pass(
    store: Path,
    position: Path,
    publisher: InMemoryRowPublisher,
    store_id: str = "recorded",
) -> ModelConcordRowPublishResult:
    """One pass of a new handler, as after a restart: nothing is carried over but the position file."""
    handler = HandlerConcordRowPublish(
        reader=ConcordStoreReader(store),
        position=ReadPositionStore(position),
        publisher=publisher,
    )
    return await handler.handle(ModelConcordRowPublishRequest(store_id=store_id))


def _execute(store: Path, sql: str) -> None:
    with closing(sqlite3.connect(store)) as db:
        db.execute(sql)
        db.commit()


def _add_message(store: Path, message_id: str, content: str) -> None:
    with closing(sqlite3.connect(store)) as db:
        db.execute(
            "INSERT INTO agent_messages (message_id, sender_agent_id, recipient_agent_id, content,"
            " idempotency_key, created_at) VALUES (?, 'agent-b', 'agent-a', ?, ?, '2026-12-24T06:00:00.000Z')",
            (message_id, content, message_id),
        )
        db.commit()


def _by_table(
    events: list[ModelConcordRowEvent],
) -> dict[str, list[ModelConcordRowEvent]]:
    tables: dict[str, list[ModelConcordRowEvent]] = {}
    for event in events:
        tables.setdefault(event.table, []).append(event)
    return tables


async def test_each_work_and_message_row_is_published_with_its_full_text(
    store: Path, tmp_path: Path
) -> None:
    publisher = InMemoryRowPublisher()
    result = await _pass(store, tmp_path / "position.db", publisher)

    assert result.published == RECORDED_ROWS
    assert result.refused == 0
    tables = _by_table(publisher.published)
    assert {t: len(e) for t, e in tables.items()} == {
        "tasks": 2,
        "task_updates": 2,
        "handoffs": 1,
        "agent_messages": 1,
    }
    assert {e.row_kind for e in tables["agent_messages"]} == {"message"}
    assert {e.row_kind for e in tables["tasks"]} == {"work"}
    assert tables["agent_messages"][0].row["content"] == (
        "Please review the publisher.\nSecond line: the whole message text must reach the bus."
    )
    assert tables["task_updates"][0].row["content"] == (
        "Publish each row once, keyed by table and row id. Keep the whole text, including line two:\n"
        'second line of the decision, with a quote " and a unicode mark é.'
    )
    assert tables["handoffs"][0].row["what_changed"] == (
        "Row publisher drafted; the read position survives a restart."
    )
    assert [e.row["title"] for e in tables["tasks"]] == [
        "Add the row publisher",
        "Review the row publisher",
    ]
    assert len({e.event_id for e in publisher.published}) == RECORDED_ROWS


async def test_a_long_message_is_published_uncut(store: Path, tmp_path: Path) -> None:
    content = "x" * 200_000
    _add_message(store, "long", content)
    publisher = InMemoryRowPublisher()
    await _pass(store, tmp_path / "position.db", publisher)
    assert [
        e.row["content"] for e in publisher.published if e.row_key == '["long"]'
    ] == [content]


async def test_a_restart_publishes_only_the_new_row(
    store: Path, tmp_path: Path
) -> None:
    position = tmp_path / "position.db"
    await _pass(store, position, InMemoryRowPublisher())

    again = InMemoryRowPublisher()
    assert (await _pass(store, position, again)).published == 0
    assert again.published == []

    _add_message(store, "later", "a later message")
    later = InMemoryRowPublisher()
    assert (await _pass(store, position, later)).published == 1
    assert [e.row["content"] for e in later.published] == ["a later message"]


async def test_a_row_that_changes_is_not_published_again(
    store: Path, tmp_path: Path
) -> None:
    position = tmp_path / "position.db"
    await _pass(store, position, InMemoryRowPublisher())
    _execute(store, "UPDATE agent_messages SET status = 'read'")
    _execute(store, "UPDATE tasks SET status = 'complete'")
    again = InMemoryRowPublisher()
    assert (await _pass(store, position, again)).published == 0


async def test_a_publication_that_fails_is_retried_on_the_next_pass(
    store: Path, tmp_path: Path
) -> None:
    class _BrokerDown(InMemoryRowPublisher):
        async def publish(self, event: ModelConcordRowEvent) -> None:
            if len(self.published) == 2:
                raise ConnectionError("broker down")
            await super().publish(event)

    position = tmp_path / "position.db"
    first = _BrokerDown()
    with pytest.raises(ConnectionError):
        await _pass(store, position, first)

    second = InMemoryRowPublisher()
    assert (await _pass(store, position, second)).published == RECORDED_ROWS - 2
    ids = [e.event_id for e in [*first.published, *second.published]]
    assert len(ids) == len(set(ids)) == RECORDED_ROWS


async def test_a_row_too_large_for_the_bus_does_not_hold_the_others_back(
    store: Path, tmp_path: Path
) -> None:
    from omnibase_infra.errors import EventPayloadTooLargeError

    class _SmallBus(InMemoryRowPublisher):
        async def publish(self, event: ModelConcordRowEvent) -> None:
            if event.table == "agent_messages":
                raise EventPayloadTooLargeError("too large")
            await super().publish(event)

    position = tmp_path / "position.db"
    result = await _pass(store, position, _SmallBus())
    assert (result.published, result.refused) == (RECORDED_ROWS - 1, 1)

    # The refused row was not marked: a bus that takes it publishes it.
    later = InMemoryRowPublisher()
    assert (await _pass(store, position, later)).published == 1
    assert [e.table for e in later.published] == ["agent_messages"]


async def test_the_store_is_read_only_and_never_created(
    store: Path, tmp_path: Path
) -> None:
    before = store.read_bytes()
    await _pass(store, tmp_path / "position.db", InMemoryRowPublisher())
    assert store.read_bytes() == before

    missing = tmp_path / "absent" / "concord.db"
    with pytest.raises(ConcordStoreError):
        await _pass(missing, tmp_path / "other.db", InMemoryRowPublisher())
    assert not missing.exists()


async def test_a_record_cut_short_in_the_position_file_is_published_again(
    store: Path, tmp_path: Path
) -> None:
    position = tmp_path / "position.db"
    await _pass(store, position, InMemoryRowPublisher())
    # A crash part way through the last record.
    position.write_bytes(position.read_bytes()[:-5])

    again = InMemoryRowPublisher()
    assert (await _pass(store, position, again)).published == 1
    assert (await _pass(store, position, InMemoryRowPublisher())).published == 0


class _SettingsStore:
    """The settings store as the runtime reads it: the current record of one overlay id."""

    def __init__(self, document: dict[str, str] | None) -> None:
        self._document = document

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        assert overlay_id == NODE
        return None if self._document is None else {"document": self._document}


def _settings(store: Path, position: Path) -> dict[str, str]:
    return {
        "store_id": "recorded",
        "store_path": str(store),
        "position_path": str(position),
        "bus": "inmemory",
    }


def test_the_setting_in_the_settings_store_names_the_store(
    store: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    held = _SettingsStore(_settings(store, tmp_path / "position.db"))

    assert main([], settings_store=held) == 0
    first = ModelConcordRowPublishResult.model_validate_json(capsys.readouterr().out)
    assert first.published == RECORDED_ROWS
    assert main([], settings_store=held) == 0
    second = ModelConcordRowPublishResult.model_validate_json(capsys.readouterr().out)
    assert second.published == 0


def test_a_settings_file_overrides_the_store(
    store: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    named = tmp_path / "settings.yaml"
    named.write_text(
        yaml.safe_dump(_settings(store, tmp_path / "position.db")), encoding="utf-8"
    )
    held = _SettingsStore(_settings(tmp_path / "other.db", tmp_path / "position.db"))

    assert main(["--settings", str(named)], settings_store=held) == 0
    result = ModelConcordRowPublishResult.model_validate_json(capsys.readouterr().out)
    assert result.published == RECORDED_ROWS


def test_a_run_with_no_store_location_is_refused(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main([], settings_store=_SettingsStore(None)) == 65
    assert "store_path" in capsys.readouterr().err


def test_the_topic_is_the_one_the_contract_declares() -> None:
    contract = yaml.safe_load(
        resources.files(f"omnimarket.nodes.{NODE}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    assert [topic_from_contract()] == contract["event_bus"]["publish_topics"]


async def test_each_row_is_sent_on_the_row_observed_topic(
    store: Path, tmp_path: Path
) -> None:
    class _Bus:
        def __init__(self) -> None:
            self.sent: list[tuple[str, bytes]] = []

        async def publish(self, topic: str, key: bytes, value: bytes) -> None:
            self.sent.append((topic, key))

    bus = _Bus()
    handler = HandlerConcordRowPublish(
        reader=ConcordStoreReader(store),
        position=ReadPositionStore(tmp_path / "position.db"),
        publisher=BusRowPublisher(bus, topic_from_contract()),
    )
    await handler.handle(ModelConcordRowPublishRequest(store_id="recorded"))

    assert len(bus.sent) == RECORDED_ROWS
    assert {topic for topic, _ in bus.sent} == {
        "onex.evt.omnimarket.concord-row-observed.v1"
    }
    assert len({key for _, key in bus.sent}) == RECORDED_ROWS
