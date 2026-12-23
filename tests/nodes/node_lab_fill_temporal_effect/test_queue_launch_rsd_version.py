# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane queue's launch text names each job's RSD version (OMN-28202 AC2)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest

from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue

pytestmark = pytest.mark.unit


@pytest.fixture(name="store", autouse=True)
def _store_fixture(monkeypatch: pytest.MonkeyPatch) -> InMemoryOverlayStore:
    """The store the process declares, in memory: it holds no record until a test writes one."""
    store = InMemoryOverlayStore()
    monkeypatch.setattr(
        customer_path_settings, "declared_store_from_inputs", lambda *_: store
    )
    return store


def _switch_on(store: InMemoryOverlayStore, **extra: str) -> None:
    asyncio.run(
        store.write_version(
            {
                "overlay_id": "rsd_version",
                "document": {"split_enabled": True, **extra},
                "loaded_at": "2026-12-23T00:00:00+00:00",
            }
        )
    )


def _text(ticket: str, brief: str = "## Task\nfix a", **kwargs: object) -> str:
    line = lane_queue.ModelLaneQueueLine(
        lane="q-a",
        ticket=ticket,
        repo="omnimarket",
        host="lab",
        pr="-",
        brief=brief,
    )
    return lane_queue.task_text(line, **kwargs)  # type: ignore[arg-type]


def _version_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("rsd-version:")]


@pytest.mark.parametrize(
    ("ticket", "version"),
    [("OMN-10", "control"), ("OMN-11", "1.1"), ("OMN-13", "1.1")],
)
def test_the_split_off_writes_one_version_line_and_no_steps(
    ticket: str, version: str
) -> None:
    text = _text(ticket)
    assert _version_lines(text) == [f"rsd-version: {version}"]
    assert "node_rsd_" not in text


@pytest.mark.parametrize(
    ("ticket", "version"),
    [("OMN-15", "control"), ("OMN-13", "1.1"), ("OMN-16", "2")],
)
def test_the_split_on_writes_the_digit_s_version(
    store: InMemoryOverlayStore, ticket: str, version: str
) -> None:
    _switch_on(store)
    text = _text(ticket)
    assert _version_lines(text) == [f"rsd-version: {version}"]
    assert ("node_rsd_read_first_effect" in text) is (version == "2")
    assert ("node_rsd_handover_check_effect" in text) is (version == "2")


def test_the_version_two_steps_are_the_settings_text(
    store: InMemoryOverlayStore,
) -> None:
    _switch_on(store, v2_steps="STEP for <ticket> at <base>")
    assert "STEP for OMN-12 at <base>" in _text("OMN-12").splitlines()


def test_a_read_only_job_has_the_line_and_no_steps(
    store: InMemoryOverlayStore,
) -> None:
    _switch_on(store)
    text = _text("OMN-12", "## Task\nread a\nkind: analysis")
    assert _version_lines(text) == ["rsd-version: 2"]
    assert "node_rsd_" not in text


def test_a_brief_that_already_carries_a_version_line_ends_with_one() -> None:
    text = _text("OMN-11", "rsd-version: 2\n## Task\nfix a")
    assert _version_lines(text) == ["rsd-version: 1.1"]


def test_a_job_with_no_omn_ticket_has_no_version_line() -> None:
    assert _version_lines(_text("ABC-12")) == []


def test_the_queue_age_stays_the_last_line() -> None:
    text = _text(
        "OMN-11",
        "Read at: 2026-12-23T00:00:00Z\n## Task\nfix a",
        placed=datetime(2026, 12, 23, 0, 5, tzinfo=UTC),
    )
    assert text.splitlines()[-1].startswith("queue-age:")
