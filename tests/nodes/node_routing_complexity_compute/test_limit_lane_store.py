# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A run that declares no settings store reads the code answer limit from the lane's store (OMN-28244 AC8).

No test here opens a bus: the lane store is an in-memory one handed back by the resolver.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

import pytest

from omnimarket.handlers.code_answer_limits import (
    CODE_ANSWER_LIMITS_OVERLAY_ID,
    read_code_answer_limit,
)
from omnimarket.handlers.overlay_store import customer_path_settings, declared_source
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.models.model_code_job import (
    EnumCodeFit,
    EnumCodeLimitState,
    ModelCodeInterface,
    ModelCodeName,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.handlers.code_job import (
    plan_code_job,
)
from tests.nodes.node_delegated_code_edit_orchestrator.test_handler_delegated_code_edit_orchestrator import (
    _request,
)

pytestmark = pytest.mark.unit


class _LaneStore(InMemoryOverlayStore):
    """Holds one limit for ``served-model``, or no record when ``limit`` is None."""

    def __init__(self, limit: int | None, *, silent: bool = False) -> None:
        super().__init__()
        self._limit = limit
        self._silent = silent

    async def read_current(self, overlay_id: str) -> Mapping[str, object] | None:
        if self._silent:
            raise ConnectionError("no answer")
        if overlay_id != CODE_ANSWER_LIMITS_OVERLAY_ID or self._limit is None:
            return None
        entry = {"model": "served-model", "expected_answer_tokens": self._limit}
        return {"document": {"limits": [entry]}}


def _no_declared_store(patch: pytest.MonkeyPatch) -> None:
    patch.setattr(customer_path_settings, "declared_store_from_inputs", lambda *_: None)


def _lane_store(
    patch: pytest.MonkeyPatch, store: InMemoryOverlayStore
) -> list[Mapping[str, str]]:
    """Make the resolver hand back ``store``; returns the environments it was asked with."""
    asked: list[Mapping[str, str]] = []

    def resolve(environ: Mapping[str, str]) -> declared_source.LaneStore:
        asked.append(environ)
        return declared_source.LaneStore(
            store=cast("declared_source.BusSnapshotOverlayStore", store), name="lane"
        )

    patch.setattr(declared_source, "resolve_lane_overlay_store", resolve)
    return asked


def test_limit_lane_store_gives_the_stored_number(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _no_declared_store(monkeypatch)
    asked = _lane_store(monkeypatch, _LaneStore(7))
    environ = {"SOME_INPUT": "1"}
    reading = read_code_answer_limit("served-model", environ)
    assert reading.state is EnumCodeLimitState.STORED
    assert reading.expected_answer_tokens == 7
    assert asked == [environ]


def test_limit_lane_store_absent_reads_store_not_declared(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real resolver: an environment with no overlay root names no lane store."""
    _no_declared_store(monkeypatch)
    reading = read_code_answer_limit("served-model", {})
    assert reading.state is EnumCodeLimitState.UNKNOWN
    assert reading.expected_answer_tokens is None
    assert reading.reason == "store_not_declared"


@pytest.mark.parametrize(
    ("store", "reason"),
    [
        (_LaneStore(None), "no_record"),
        (_LaneStore(7, silent=True), "store_unanswered"),
    ],
)
def test_limit_lane_store_without_a_number_names_why(
    monkeypatch: pytest.MonkeyPatch, store: InMemoryOverlayStore, reason: str
) -> None:
    _no_declared_store(monkeypatch)
    _lane_store(monkeypatch, store)
    reading = read_code_answer_limit("served-model", {})
    assert reading.state is EnumCodeLimitState.UNKNOWN
    assert reading.reason == reason


def test_limit_lane_store_that_cannot_be_built_reads_store_unanswered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def resolve(environ: Mapping[str, str]) -> None:
        raise NodeOverlayError("the loader overlay is invalid")

    _no_declared_store(monkeypatch)
    monkeypatch.setattr(declared_source, "resolve_lane_overlay_store", resolve)
    reading = read_code_answer_limit("served-model", {})
    assert reading.reason == "store_unanswered"


def test_limit_lane_store_is_not_opened_when_a_store_is_declared(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    declared = _LaneStore(3)
    monkeypatch.setattr(
        customer_path_settings, "declared_store_from_inputs", lambda *_: declared
    )
    asked = _lane_store(monkeypatch, _LaneStore(7))
    reading = read_code_answer_limit("served-model", {})
    assert reading.expected_answer_tokens == 3
    assert asked == []


def test_limit_lane_store_splits_a_job_over_the_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _no_declared_store(monkeypatch)
    _lane_store(monkeypatch, _LaneStore(1))
    interface = ModelCodeInterface(
        model="served-model",
        summary="add helpers",
        names=tuple(
            ModelCodeName(
                name=name,
                signature=f"def {name}() -> int:",
                requirement=f"Return the number of {name}.",
                node_kind="compute",
                path="src/m.py",
            )
            for name in ("first", "second")
        ),
    )
    request = _request(code_interface=interface)
    record, units = plan_code_job(request, at_ms=0)
    assert record.fit is EnumCodeFit.OVER
    assert record.split.status == "split"
    assert [unit.owned_names for unit in units] == [("first",), ("second",)]
