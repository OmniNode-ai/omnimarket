# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A host that declares no store of its own still finds the code job events record (OMN-28875)."""

from collections.abc import Mapping

import pytest

from omnimarket.handlers.code_job_event_publisher import (
    SETTING_ID,
    code_job_event_publisher_from_environment,
)
from omnimarket.handlers.overlay_store import declared_source
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayStoreUnansweredError,
)

pytestmark = pytest.mark.unit

RECORD = {"kafka_bootstrap": "broker.invalid:1", "publish_timeout_s": 2.0}


class _Store:
    def __init__(self, document: dict[str, object] | None) -> None:
        self.document = document
        self.read: list[str] = []

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        self.read.append(overlay_id)
        return None if self.document is None else {"document": self.document}


def _found(
    monkeypatch: pytest.MonkeyPatch, store: _Store | None
) -> list[tuple[str, Mapping[str, str] | None]]:
    asked: list[tuple[str, Mapping[str, str] | None]] = []

    def resolve(
        overlay_id: str, environ: Mapping[str, str] | None = None
    ) -> tuple[_Store | None, bool]:
        asked.append((overlay_id, environ))
        return store, store is not None

    monkeypatch.setattr(declared_source, "resolve_declared_or_lane_store", resolve)
    return asked


def test_the_record_of_the_lane_store_names_the_publisher(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _Store(RECORD)
    asked = _found(monkeypatch, store)
    environ = {"OMNI_HOME": "/registry"}
    assert code_job_event_publisher_from_environment(environ) is not None
    assert asked == [(SETTING_ID, environ)]
    assert store.read == [SETTING_ID]


def test_no_store_and_no_record_are_both_no_publisher(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for store in (None, _Store(None)):
        _found(monkeypatch, store)
        assert code_job_event_publisher_from_environment({}) is None


def test_a_store_the_caller_gives_is_the_only_one_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lane = _Store(RECORD)
    asked = _found(monkeypatch, lane)
    given = _Store(None)
    assert code_job_event_publisher_from_environment({}, store=given) is None
    assert given.read == [SETTING_ID]
    assert asked == []
    assert lane.read == []


def test_a_store_that_does_not_answer_is_never_read_as_no_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def silent(overlay_id: str, environ: Mapping[str, str] | None = None) -> None:
        raise NodeOverlayStoreUnansweredError("silent", overlay_id=overlay_id)

    monkeypatch.setattr(declared_source, "resolve_declared_or_lane_store", silent)
    with pytest.raises(NodeOverlayStoreUnansweredError):
        code_job_event_publisher_from_environment({})
