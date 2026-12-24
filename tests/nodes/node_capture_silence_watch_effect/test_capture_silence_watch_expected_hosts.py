# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28247: the expected hosts come from a setting and are never forgotten.

The setting is read from the settings store the process declares; the tests stand a fake store behind that
declaration, at the one function production resolves it with.
"""

from __future__ import annotations

import importlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from pydantic import SecretStr

from omnimarket.handlers.overlay_store import declared_source
from omnimarket.nodes.node_capture_silence_watch_effect import __main__ as cli
from omnimarket.nodes.node_capture_silence_watch_effect.handlers.capture_watch_reader import (
    PostgresCaptureWatchReader,
)
from omnimarket.nodes.node_capture_silence_watch_effect.handlers.handler_capture_silence_watch import (
    HandlerCaptureSilenceWatch,
)
from omnimarket.nodes.node_capture_silence_watch_effect.handlers.load_capture_watch_config import (
    load_capture_watch_config,
)
from omnimarket.nodes.node_capture_silence_watch_effect.models import (
    EnumCaptureWatchState,
    ModelActorNewest,
    ModelCaptureObservation,
    ModelCaptureSource,
    ModelCaptureWatchEvaluation,
    ModelCaptureWatchSlackCommand,
    ModelCaptureWatchTrigger,
)

pytestmark = pytest.mark.unit
NOW = datetime(2026, 12, 24, 4, tzinfo=UTC)
CONTRACT_PATH = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_capture_silence_watch_effect/contract.yaml"
)
HANDLER_MODULE = importlib.import_module(HandlerCaptureSilenceWatch.__module__)
SETTING = "capture_silence_expected_hosts"


class _Reader:
    """A reader that, like the database, drops actors older than the window."""

    def __init__(self, hours_ago: dict[str, int]) -> None:
        self.hours_ago = hours_ago

    def read(
        self,
        source: ModelCaptureSource,
        *,
        active_since: datetime,
        expected_actors: tuple[str, ...] = (),
    ) -> ModelCaptureObservation:
        rows = {
            actor: NOW - timedelta(hours=hours)
            for actor, hours in self.hours_ago.items()
        }
        return ModelCaptureObservation(
            source_newest_at=NOW,
            actors=tuple(
                ModelActorNewest(actor=actor, newest_at=newest)
                for actor, newest in rows.items()
                if newest > active_since or actor in expected_actors
            ),
        )


class _Store:
    """The settings store's one read; ``document`` is the live record, ``None`` when unset."""

    def __init__(self) -> None:
        self.document: object | None = None
        self.down = False

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        if self.down:
            raise ConnectionError("store dark")
        if overlay_id != SETTING or self.document is None:
            return None
        return {"document": self.document}


@pytest.fixture(autouse=True)
def store(monkeypatch: pytest.MonkeyPatch) -> _Store:
    fake = _Store()
    monkeypatch.setattr(
        declared_source, "resolve_declared_overlay_store", lambda *_a, **_kw: fake
    )
    monkeypatch.setattr(
        HANDLER_MODULE,
        "resolve_api_key_loop_safe",
        lambda _ref, **_kw: SecretStr("C0TESTCHANNEL"),
    )
    return fake


def _declare(store: _Store, *hosts: str) -> None:
    store.document = {"schema_version": 1, "expected_hosts": list(hosts)}


async def _tick(
    hours_ago: dict[str, int],
) -> tuple[ModelCaptureWatchEvaluation, list[ModelCaptureWatchSlackCommand]]:
    published: list[tuple[str, bytes]] = []
    result = await HandlerCaptureSilenceWatch(
        reader=_Reader(hours_ago),
        event_publisher=lambda topic, payload: published.append((topic, payload)),
        clock=NOW.timestamp,
        host="test-host",
    ).handle(ModelCaptureWatchTrigger())
    return result, [
        ModelCaptureWatchSlackCommand.model_validate_json(payload)
        for topic, payload in published
        if "slack-publish" in topic
    ]


@pytest.mark.asyncio
async def test_listed_host_silent_72_hours_is_alarmed(store: _Store) -> None:
    _declare(store, "host-quiet", "host-busy")
    result, commands = await _tick({"host-quiet": 72, "host-busy": 0})
    states = {v.actor: v.state for v in result.verdicts if v.source_id == "hook_events"}
    assert states["host-quiet"] is EnumCaptureWatchState.SILENT
    assert states["host-busy"] is EnumCaptureWatchState.FRESH
    assert len(commands) == 1
    assert "`host-quiet`" in commands[0].text
    assert (NOW - timedelta(hours=72)).isoformat() in commands[0].text
    assert "in the last" not in commands[0].text


@pytest.mark.asyncio
async def test_listed_host_that_never_sent_is_alarmed_by_name(
    store: _Store,
) -> None:
    _declare(store, "host-never")
    result, commands = await _tick({})
    verdict = next(v for v in result.verdicts if v.actor == "host-never")
    assert verdict.state is EnumCaptureWatchState.SILENT
    assert verdict.newest_at is None
    assert len(commands) == 1
    assert "`host-never`" in commands[0].text
    assert "newest row never" in commands[0].text


@pytest.mark.asyncio
async def test_expected_hosts_do_not_apply_to_principal_sources(
    store: _Store,
) -> None:
    _declare(store, "host-never")
    result, _ = await _tick({})
    assert [v.source_id for v in result.verdicts if v.actor == "host-never"] == [
        "hook_events"
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("document", "down"),
    [
        (None, False),
        ({"expected_hosts": []}, False),
        ({"expected_hosts": ["  "]}, False),
        ({"hosts": ["a"]}, False),
        (None, True),
    ],
    ids=["unset", "empty", "blank-name", "wrong-field", "unreadable"],
)
async def test_missing_or_broken_setting_ends_unknown_and_keeps_alarms(
    store: _Store, document: object | None, down: bool
) -> None:
    store.document, store.down = document, down
    result, commands = await _tick({"host-seen": 5})
    unknown = [v for v in result.verdicts if v.state is EnumCaptureWatchState.UNKNOWN]
    assert [v.source_id for v in unknown] == ["hook_events"]
    assert SETTING in (unknown[0].error or "")
    assert any("`host-seen`" in command.text for command in commands)


@pytest.mark.parametrize(("hosts", "code"), [((), 3), (("host-never", "host-busy"), 2)])
def test_cli_exit_code_and_host_lines(
    store: _Store,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    hosts: tuple[str, ...],
    code: int,
) -> None:
    if hosts:
        _declare(store, *hosts)
    monkeypatch.setattr(
        cli,
        "build_handler",
        lambda *, event_publisher, host: HandlerCaptureSilenceWatch(
            reader=_Reader({"host-busy": 0}),
            event_publisher=event_publisher,
            clock=NOW.timestamp,
            host=host,
        ),
    )
    assert cli.main(["tick", "--dry-run"]) == code
    err = capsys.readouterr().err
    if not hosts:
        assert '"expected_host":' not in err
    else:
        assert '"expected_host": "host-never", "newest": "never"' in err
        assert f'"expected_host": "host-busy", "newest": "{NOW.isoformat()}"' in err


def test_reader_reads_expected_actors_outside_the_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    boundary = importlib.import_module("omnimarket.projection.postgres_read_database")
    connect = MagicMock()
    connect.return_value.closed = 0
    cursor = connect.return_value.cursor.return_value.__enter__.return_value
    cursor.fetchone.return_value = (NOW,)
    old = NOW - timedelta(hours=72)
    cursor.fetchall.side_effect = [[("host-busy", NOW)], [("host-quiet", old)]]
    monkeypatch.setattr(boundary, "connect_read_only", connect)
    source = load_capture_watch_config(CONTRACT_PATH)[2][1]
    observation = PostgresCaptureWatchReader(dsn="test-dsn").read(
        source,
        active_since=NOW - timedelta(days=1),
        expected_actors=("host-quiet", "host-busy"),
    )
    assert observation.actors == (
        ModelActorNewest(actor="host-busy", newest_at=NOW),
        ModelActorNewest(actor="host-quiet", newest_at=old),
    )
    sql, params = cursor.execute.call_args_list[2].args
    assert sql == (
        "SELECT host, max(emitted_at) FROM omninode_internal.claude_hook_events "
        "WHERE host = ANY(%s) GROUP BY 1"
    )
    assert params == (["host-quiet", "host-busy"],)
