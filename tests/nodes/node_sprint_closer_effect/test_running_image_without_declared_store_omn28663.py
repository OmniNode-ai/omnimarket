"""A closer that declares no settings store reads the running-image record from the settings topic (OMN-28663).

The closer is built by ``live_sources_from_env``; the store is named by the real resolvers and read through the real
snapshot reader, with only the bus underneath it controlled. Every name is invented.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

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

LABEL_RECORD = "node_image_labels_read_effect"
# Taken at import, before any fixture replaces it.
REAL_RESOLVE = declared_source.resolve_declared_overlay_store


@pytest.fixture
def closer(tmp_path: Path, bus: Bus, monkeypatch: pytest.MonkeyPatch) -> _Reader:
    """The running-build reader of a process that declares no store; the settings topic is ``bus``."""
    reader = _Reader(tmp_path, monkeypatch)
    bus.records[LABEL_RECORD] = {"registry_call_timeout_seconds": 1}
    monkeypatch.setattr(declared_source, "resolve_declared_overlay_store", REAL_RESOLVE)
    monkeypatch.delenv("ONEX_WORKSPACE_CONFIG_ROOT", raising=False)
    return reader


def _namespaces(commands: list[list[str]]) -> set[str]:
    """The namespaces the cluster commands went to."""
    return {command[4] for command in commands}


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
    assert closer.running.image_labels().labels == LABELS
    assert _namespaces(closer.commands) == {"invented-space"}
    # One reading of the running record, one of the label node's record for the one image.
    assert bus.listens == 2


def test_running_image_without_declared_store_is_read_fresh_each_time(
    closer: _Reader, bus: Bus
) -> None:
    bus.records[RECORD] = _record()
    assert closer.running.image_labels().labels == LABELS
    assert _namespaces(closer.commands) == {"invented-space"}
    earlier = len(closer.commands)
    bus.records[RECORD] = _record(namespace="invented-next")
    assert closer.running.image_labels().labels == LABELS
    assert _namespaces(closer.commands[earlier:]) == {"invented-next"}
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


def _assert_image_unread(closer: _Reader, *named: str) -> None:
    registry_calls = len(closer.registries)
    observation = closer.running.image_labels()
    assert observation.labels is None
    assert len(closer.registries) == registry_calls
    assert observation.images
    for image in observation.images:
        for word in ("registry_call_timeout_seconds not read", *named):
            assert word in image.reason, image.reason


@pytest.mark.parametrize(
    ("broken", "named"),
    [
        ("missing", "holds no record"),
        ("malformed", "fields ['registry_call_timeout_seconds']"),
        ("unanswered", "did not answer"),
    ],
)
def test_running_image_without_declared_store_unread_timeout_reads_no_image(
    closer: _Reader, bus: Bus, broken: str, named: str
) -> None:
    bus.records[RECORD] = _record()
    if broken == "missing":
        del bus.records[LABEL_RECORD]
    elif broken == "malformed":
        bus.records[LABEL_RECORD] = {"registry_call_timeout_seconds": 0}
    else:  # the topic answers the running record and then stops answering
        bus.after_replay.append(lambda: setattr(bus, "fail", True))
    _assert_image_unread(closer, named)
    assert closer.registries == []


def test_running_image_without_declared_store_reads_the_timeout_fresh(
    closer: _Reader, bus: Bus
) -> None:
    bus.records[RECORD] = _record()
    assert closer.running.image_labels().labels == LABELS
    del bus.records[LABEL_RECORD]
    _assert_image_unread(closer, "holds no record")


@pytest.mark.parametrize(
    ("failure", "named"),
    [("silent", "did not answer"), ("missing", "holds no record")],
)
def test_running_image_declared_store_timeout_is_never_taken_from_the_topic(
    closer: _Reader,
    bus: Bus,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
    named: str,
) -> None:
    class _Declared(_Store):
        async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
            if overlay_id == LABEL_RECORD and failure == "silent":
                raise ConnectionError("no answer")
            return await super().read_current(overlay_id)

    declared = _Declared()
    if failure == "missing":
        del declared.documents[LABEL_RECORD]
    monkeypatch.setattr(
        declared_source, "resolve_declared_overlay_store", lambda *_a, **_k: declared
    )
    _assert_image_unread(closer, named)
    assert bus.listens == 0
