"""A closer that declares no settings store reads the running-image record from the settings topic (OMN-28663).

The closer is built by ``live_sources_from_env``; the store is named by the real resolvers and read through the real
snapshot reader, with only the bus underneath it controlled. Every name is invented.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.handlers.overlay_store import declared_source
from tests.nodes.node_sprint_closer_effect.test_running_image_settings_from_store import (
    LABELS,
    RECORD,
    _Reader,
    _record,
    _Store,
)
from tests.nodes.node_sprint_closer_effect.test_sprint_closer_fresh_limits_omn28660 import (
    Bus,
    bus,
)

pytestmark = pytest.mark.unit

__all__ = ["bus"]

# Taken at import, before any fixture replaces it.
REAL_RESOLVE = declared_source.resolve_declared_overlay_store


@pytest.fixture
def closer(tmp_path: Path, bus: Bus, monkeypatch: pytest.MonkeyPatch) -> _Reader:
    """The running-build reader of a process that declares no store; the settings topic is ``bus``."""
    reader = _Reader(tmp_path, monkeypatch)
    monkeypatch.setattr(declared_source, "resolve_declared_overlay_store", REAL_RESOLVE)
    monkeypatch.delenv("ONEX_WORKSPACE_CONFIG_ROOT", raising=False)
    return reader


def _namespaces(closer: _Reader) -> list[str]:
    return [command[4] for command in closer.commands]


def _assert_unread(closer: _Reader, *named: str) -> None:
    commands = len(closer.commands)
    reading = closer.running.read()
    assert reading.receipts == ()
    assert len(closer.commands) == commands
    for reason in (
        reading.reasons["omnimarket"],
        reading.unread_settings["omnimarket"],
    ):
        for word in ("not read", RECORD, *named):
            assert word in reason, reason


def test_running_image_without_declared_store_is_read_from_the_settings_topic(
    closer: _Reader, bus: Bus
) -> None:
    bus.store({})
    bus.records[RECORD] = _record()
    assert closer.running.image_labels() == LABELS
    assert _namespaces(closer) == ["invented-space"]
    assert bus.listens == 1


def test_running_image_without_declared_store_is_read_fresh_each_time(
    closer: _Reader, bus: Bus
) -> None:
    bus.records[RECORD] = _record()
    assert closer.running.image_labels() == LABELS
    bus.records[RECORD] = _record(namespace="invented-next")
    assert closer.running.image_labels() == LABELS
    assert _namespaces(closer) == ["invented-space", "invented-next"]
    del bus.records[RECORD]
    _assert_unread(closer, "holds no record")


@pytest.mark.parametrize(
    ("broken", "named"),
    [
        ("missing", ("holds no record", "namespace")),
        ("malformed", ("cluster_command",)),
        ("unanswered", ("did not answer",)),
    ],
)
def test_running_image_without_declared_store_unread_record_names_itself(
    closer: _Reader, bus: Bus, broken: str, named: tuple[str, ...]
) -> None:
    if broken == "malformed":
        bus.records[RECORD] = _record(cluster_command="read --all")
    elif broken == "unanswered":
        bus.records[RECORD] = _record()
        bus.fail = True
    _assert_unread(closer, *named)


@pytest.mark.parametrize("failure", ["silent", "unbuildable"])
def test_running_image_without_declared_store_never_replaces_a_declared_one(
    closer: _Reader,
    bus: Bus,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    bus.records[RECORD] = _record()
    declared = _Store()
    declared.broken = True

    def resolve(*_args: object, **_named: object) -> _Store:
        if failure == "unbuildable":
            raise ConnectionError("no store")
        return declared

    monkeypatch.setattr(declared_source, "resolve_declared_overlay_store", resolve)
    _assert_unread(closer)
    assert bus.listens == 0


def test_running_image_without_declared_store_and_no_topic_says_none_is_declared(
    closer: _Reader, bus: Bus, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bus.records[RECORD] = _record()
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path / "empty"))
    _assert_unread(closer, "no settings store is declared")
    assert bus.listens == 0
