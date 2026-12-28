# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""queue-plan reads its limits from the lane's settings store when the process declares none (OMN-28340)."""

from __future__ import annotations

import argparse
from typing import Any

import pytest

from omnimarket.handlers.overlay_store import declared_source
from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayNotFoundError
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_lane_queue_limits import (
    ModelLaneQueueLimits,
)

pytestmark = pytest.mark.unit

RECORD = "lane_queue_limits"


class _Store:
    def __init__(self, document: dict[str, object] | None) -> None:
        self.document = document

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        assert overlay_id == RECORD
        return None if self.document is None else {"document": self.document}


@pytest.fixture
def _queue_limits() -> None:
    """Replaces the directory's stand-in limits: these tests run the real read."""


@pytest.fixture
def _customer_path_store_from_test_roots() -> None:
    """Replaces the suite's stand-in store: a process that declares no store here has none."""


@pytest.fixture
def operating_limits_store() -> None:
    """Replaces the suite's stand-in limits store: ``read_limits`` resolves its own."""


@pytest.fixture(autouse=True)
def _no_declared_store(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "ONEX_SETTINGS_STORE_KIND",
        "ONEX_SKILL_OVERLAY_ROOTS",
        "ONEX_WORKSPACE_CONFIG_ROOT",
    ):
        monkeypatch.delenv(name, raising=False)


def _lane_store(monkeypatch: pytest.MonkeyPatch, store: Any) -> None:
    lane = None if store is None else declared_source.LaneStore(store, "test")
    monkeypatch.setattr(
        declared_source, "resolve_lane_overlay_store", lambda *_, **__: lane
    )


def _queue_plan(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> tuple[int, str, list[int]]:
    """Run queue-plan up to its first read after the limits; give the exit, stderr and the limits it bound."""
    bound: list[int] = []

    def stop(*_: Any, **__: Any) -> None:
        raise fill.LaneQueueError("stopped after the limits")

    real = fill.with_store_limits

    def keep(*args: Any) -> dict[str, Any]:
        config = real(*args)
        bound.append(config["bounds"]["max_parallel"])
        return config

    monkeypatch.setattr(fill, "with_store_limits", keep)
    monkeypatch.setattr(fill, "placement_settings", lambda _queue: None)
    monkeypatch.setattr(fill, "pass_umbrella_tickets", stop)
    code = fill.run_verb(
        argparse.Namespace(verb="queue-plan", registry_root=str(tmp_path)),
        store=InMemoryFloorStateStore(),
        environ={fill.ENV_STEP_KEY: "run-1/plan"},
    )
    return code, capsys.readouterr().err, bound


def test_queue_plan_reads_the_lane_store_when_none_is_declared(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _lane_store(monkeypatch, _Store({"max_parallel": 3}))
    code, err, bound = _queue_plan(monkeypatch, tmp_path, capsys)
    assert bound == [3], err
    assert code == fill.EXIT_LINE_REFUSED
    assert "stopped after the limits" in err


def test_queue_plan_with_no_store_named_says_so(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _lane_store(monkeypatch, None)
    code, err, bound = _queue_plan(monkeypatch, tmp_path, capsys)
    assert bound == []
    assert code == fill.EXIT_INPUT_UNAVAILABLE
    assert "no settings store is declared" in err
    assert "holds no record" not in err


@pytest.mark.parametrize(
    "document", [None, {}, {"max_parallel": 0}], ids=["absent", "empty", "invalid"]
)
def test_queue_plan_gives_no_default_for_an_unread_limit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    capsys: pytest.CaptureFixture[str],
    document: dict[str, object] | None,
) -> None:
    _lane_store(monkeypatch, _Store(document))
    code, err, bound = _queue_plan(monkeypatch, tmp_path, capsys)
    assert bound == []
    assert code == fill.EXIT_INPUT_UNAVAILABLE
    assert f"record={RECORD}" in err
    assert "max_parallel" in err


def test_customer_path_read_with_no_store_named_says_so() -> None:
    with pytest.raises(NodeOverlayNotFoundError) as raised:
        load_store_setting(RECORD, ModelLaneQueueLimits, {})
    assert "no settings store is named" in str(raised.value)
    assert "holds no record" not in str(raised.value)


def test_customer_path_read_of_a_store_without_the_record_says_that() -> None:
    empty: Any = _Store(None)
    with pytest.raises(NodeOverlayNotFoundError) as raised:
        load_store_setting(RECORD, ModelLaneQueueLimits, {}, store=empty)
    assert "the settings store holds no record of it" in str(raised.value)
