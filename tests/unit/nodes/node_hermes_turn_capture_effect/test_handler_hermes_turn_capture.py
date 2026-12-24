# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Turn capture over a recorded Hermes store fixture (OMN-28251)."""

import sqlite3
from pathlib import Path

import pytest

from omnimarket.nodes.node_hermes_turn_capture_effect.handlers.adapter_io import (
    FileCursorStore,
    SqliteHermesStore,
)
from omnimarket.nodes.node_hermes_turn_capture_effect.handlers.handler_hermes_turn_capture import (
    HandlerHermesTurnCapture,
)
from omnimarket.nodes.node_hermes_turn_capture_effect.models.model_hermes_turn_capture import (
    ModelHermesTurnCaptureCommand,
)
from omnimarket.nodes.node_hermes_turn_capture_effect.models.model_hermes_turn_captured import (
    ModelHermesTurnCaptured,
)
from omnimarket.nodes.node_hermes_turn_capture_effect.runtime_hermes_turn_capture import (
    main,
    publish_topic,
)

pytestmark = pytest.mark.unit


class RecordingPublisher:
    def __init__(self, fail_after: int | None = None) -> None:
        self.sent: list[tuple[str, str, ModelHermesTurnCaptured]] = []
        self._fail_after = fail_after

    def publish(self, topic: str, key: str, event: ModelHermesTurnCaptured) -> None:
        if self._fail_after is not None and len(self.sent) >= self._fail_after:
            raise ConnectionError("broker down")
        self.sent.append((topic, key, event))


@pytest.fixture
def store_path(tmp_path: Path) -> Path:
    path = tmp_path / "state.db"
    script = Path(__file__).parent / "fixtures" / "hermes_store.sql"
    with sqlite3.connect(path) as db:
        db.executescript(script.read_text(encoding="utf-8"))
    return path


def _add(path: Path, session: str, role: str, content: str) -> None:
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO messages (session_id, role, content, timestamp) "
            "VALUES (?, ?, ?, 2000.0)",
            (session, role, content),
        )


def _capture(
    store: Path, publisher: RecordingPublisher, *, dry_run: bool = False
) -> int:
    handler = HandlerHermesTurnCapture(
        store=SqliteHermesStore(busy_timeout_seconds=1.0),
        cursors=FileCursorStore(),
        publisher=publisher,
        topic=publish_topic(),
    )
    command = ModelHermesTurnCaptureCommand(
        store_path=str(store),
        state_path=str(store.parent / "cursor.json"),
        host="agent-host",
        dry_run=dry_run,
    )
    return handler.handle(command).events_published


def test_publishes_prompt_reply_tool_calls_and_model(store_path: Path) -> None:
    publisher = RecordingPublisher()

    assert _capture(store_path, publisher) == 1

    topic, key, event = publisher.sent[0]
    assert topic == publish_topic()
    assert key == "s-one"
    assert event.prompt == "list the files"
    assert event.reply == "one file: a.txt"
    assert event.model == "example-model-a"
    (call,) = event.tool_calls
    assert (call.name, call.arguments, call.result) == (
        "terminal",
        '{"command":"ls"}',
        "a.txt",
    )


def test_a_restart_publishes_nothing_twice(store_path: Path) -> None:
    first = RecordingPublisher()
    _capture(store_path, first)
    second = RecordingPublisher()

    assert _capture(store_path, second) == 0
    assert second.sent == []


def test_a_turn_finished_later_is_published_once(store_path: Path) -> None:
    _capture(store_path, RecordingPublisher())
    _add(store_path, "s-two", "assistant", "done thinking")
    publisher = RecordingPublisher()

    assert _capture(store_path, publisher) == 1
    assert publisher.sent[0][2].prompt == "still thinking"
    assert publisher.sent[0][2].model == "example-model-b"
    assert _capture(store_path, RecordingPublisher()) == 0


def test_a_later_turn_of_a_captured_session(store_path: Path) -> None:
    _capture(store_path, RecordingPublisher())
    _add(store_path, "s-one", "user", "thanks")
    _add(store_path, "s-one", "assistant", "welcome")
    publisher = RecordingPublisher()

    assert _capture(store_path, publisher) == 1
    assert publisher.sent[0][2].prompt == "thanks"
    assert publisher.sent[0][2].tool_calls == ()


def test_an_unanswered_turn_is_published_when_the_next_prompt_arrives(
    store_path: Path,
) -> None:
    _capture(store_path, RecordingPublisher())
    _add(store_path, "s-two", "user", "never mind")
    publisher = RecordingPublisher()

    assert _capture(store_path, publisher) == 1
    assert publisher.sent[0][2].prompt == "still thinking"
    assert publisher.sent[0][2].reply == ""


def test_a_failed_publish_keeps_only_acknowledged_positions(store_path: Path) -> None:
    _add(store_path, "s-one", "user", "second")
    _add(store_path, "s-one", "assistant", "second reply")
    with pytest.raises(ConnectionError):
        _capture(store_path, RecordingPublisher(fail_after=1))
    retry = RecordingPublisher()

    assert _capture(store_path, retry) == 1
    assert retry.sent[0][2].prompt == "second"


def test_dry_run_publishes_and_records_nothing(store_path: Path) -> None:
    publisher = RecordingPublisher()

    assert _capture(store_path, publisher, dry_run=True) == 0
    assert publisher.sent == []
    assert not (store_path.parent / "cursor.json").exists()


def test_event_id_is_stable_across_readers(store_path: Path, tmp_path: Path) -> None:
    first = RecordingPublisher()
    _capture(store_path, first)
    (tmp_path / "cursor.json").unlink()
    second = RecordingPublisher()
    _capture(store_path, second)

    assert first.sent[0][2].event_id == second.sent[0][2].event_id


def test_a_missing_store_is_refused_and_not_created(tmp_path: Path) -> None:
    missing = tmp_path / "state.db"

    with pytest.raises(sqlite3.OperationalError):
        _capture(missing, RecordingPublisher())
    assert not missing.exists()


def test_the_command_refuses_to_run_without_a_declared_bus_lane(
    store_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = [
        "--store-path",
        str(store_path),
        "--state-path",
        str(store_path.parent / "cursor.json"),
        "--dry-run",
    ]

    with pytest.raises(SystemExit) as refused:
        main(argv)

    assert refused.value.code == 2
    assert "--bus-lane" in capsys.readouterr().err


def test_the_result_names_the_turns_found_and_the_sessions_still_open(
    store_path: Path,
) -> None:
    publisher = RecordingPublisher()
    handler = HandlerHermesTurnCapture(
        store=SqliteHermesStore(busy_timeout_seconds=1.0),
        cursors=FileCursorStore(),
        publisher=publisher,
        topic=publish_topic(),
    )

    result = handler.handle(
        ModelHermesTurnCaptureCommand(
            store_path=str(store_path),
            state_path=str(store_path.parent / "cursor.json"),
            host="agent-host",
        )
    )

    assert publisher.sent[0][0] == "onex.evt.omnimarket.hermes-turn-captured.v1"
    assert result.event_ids == (publisher.sent[0][2].event_id,)
    assert result.open_sessions == 1
