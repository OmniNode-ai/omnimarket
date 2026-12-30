# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The closer's limits are the store's ``sprint_closer_limits`` record, and nothing else (OMN-28340)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from omnimarket.handlers.operating_limits import LimitsUnreadError
from omnimarket.nodes.node_sprint_closer_effect import runtime_sprint_closer
from omnimarket.nodes.node_sprint_closer_effect.handlers import sprint_closer_sources
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    DodVerifyCall,
    LiveSprintCloserSources,
    live_sources_from_env,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.temporal_sprint_closer import (
    SprintCloserActivities,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    ModelSprintCloserPlan,
    ModelSprintCloserTicketList,
)
from tests.helpers.operating_limits import CLOSER_LIMITS, LimitsStore
from tests.nodes.node_sprint_closer_effect.closer_seam import stored_limits
from tests.nodes.node_sprint_closer_effect.listed_seam import listed

pytestmark = pytest.mark.unit

RECORD = "sprint_closer_limits"
PLAN = ModelSprintCloserPlan(
    owner_assignees=("Owner",), actor="test (none)", dry_run=False
)
CHANGED: dict[str, object] = {
    "check_timeout_s": 11,
    "verify_timeout_s": 12,
    "ticket_call_timeout_s": 13,
    "projection_read_timeout_s": 14,
    "batch_width": 2,
    "run_budget_s": 15,
    "unrun_retry_wait_s": 16,
    "unrun_max_tries": 5,
    "unrun_write_reserve_s": 17,
}
ENVIRONMENT = (
    "DOD_VERIFY_CHECK_TIMEOUT_S",
    "ONEX_SPRINT_CLOSER_INTEGRATION_ROWS_WINDOW_S",
    "ONEX_SPRINT_CLOSER_BATCH_WIDTH",
    "ONEX_SPRINT_CLOSER_RUN_BUDGET_S",
    "ONEX_SPRINT_CLOSER_UNRUN_RETRY_WAIT_S",
    "ONEX_SPRINT_CLOSER_UNRUN_MAX_TRIES",
    "ONEX_SPRINT_CLOSER_UNRUN_WRITE_RESERVE_S",
)


class Touched:
    """A tracker that records every call made of it."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __getattr__(self, name: str) -> Any:
        self.calls.append(name)
        raise AssertionError(f"the closer called {name}")


def test_closer_limits_from_store_are_read_at_each_run_and_no_other_value_counts(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    operating_limits_store: LimitsStore,
) -> None:
    for name in ENVIRONMENT:
        monkeypatch.setenv(name, "999")
    given: list[tuple[object, ...]] = []

    def ticket_call(*, bus_lane: str, timeout_s: float) -> Any:
        def call(request: Any) -> Any:
            given.append(("ticket_call", timeout_s))
            result = {"ticket_id": request.ticket_id, "ticket_status": "In Review"}
            return SimpleNamespace(
                failed=False, payload={"outcome": "completed", "result": result}
            )

        return call

    def verify(dod: DodVerifyCall, ticket_id: str, cwd: Path) -> tuple[int, None, str]:
        check = (dod.child_env or {}).get("DOD_VERIFY_CHECK_TIMEOUT_S")
        given.append(("verify", dod.timeout_seconds, check))
        return 1, None, "no result"

    monkeypatch.setattr(sprint_closer_sources, "bus_ticket_call", ticket_call)
    monkeypatch.setattr(DodVerifyCall, "_run", verify)
    monkeypatch.setenv("ONEX_SPRINT_CLOSER_BUS_LANE", "dev")
    sources = live_sources_from_env(tmp_path)

    def enforced() -> tuple[dict[str, object], list[tuple[object, ...]]]:
        stored = sources.start_run(own_reader=True)
        given.clear()
        plan = PLAN.model_copy(update={"dry_run": True, "limits": stored})
        sources.run_ticket(plan, "OMN-1")
        return stored.model_dump(), list(given)

    assert enforced() == (
        CLOSER_LIMITS,
        [("ticket_call", 90), ("verify", 900, "240")],
    )

    operating_limits_store.records[RECORD] = dict(CHANGED)
    assert enforced() == (CHANGED, [("ticket_call", 13), ("verify", 12, "11")])


def _without(key: str) -> dict[str, object]:
    return {k: v for k, v in CLOSER_LIMITS.items() if k != key}


@pytest.mark.parametrize(
    ("record", "named"),
    [
        (None, tuple(CLOSER_LIMITS)),
        (ConnectionError("down"), tuple(CLOSER_LIMITS)),
        (_without("batch_width"), ("batch_width",)),
        ({**CLOSER_LIMITS, "run_budget_s": 0}, ("run_budget_s",)),
        ({**CLOSER_LIMITS, "verify_timeout_s": "soon"}, ("verify_timeout_s",)),
    ],
    ids=["absent", "unanswered", "lacks-a-value", "zero", "not-a-number"],
)
def test_closer_limits_unread_ends_the_run_before_any_ticket(
    record: object,
    named: tuple[str, ...],
    operating_limits_store: LimitsStore,
) -> None:
    operating_limits_store.records[RECORD] = record
    tracker = Touched()
    sources = LiveSprintCloserSources(linear=cast(Any, tracker), dod=cast(Any, tracker))
    activities = SprintCloserActivities(sources, cast(Any, None))

    for run in (
        lambda: list(sources.list_tickets(PLAN).ticket_ids),
        lambda: sources.run_ticket(PLAN, "OMN-1"),
    ):
        with pytest.raises(LimitsUnreadError) as refused:
            run()
        assert set(refused.value.keys) == set(named)
    with pytest.raises(Exception, match="LIMITS_UNREAD") as ended:
        activities.list_tickets(PLAN.model_dump_json())
    assert all(key in str(ended.value) for key in named)
    assert tracker.calls == []


def test_closer_limits_unread_ends_run_once_naming_the_keys(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    operating_limits_store: LimitsStore,
) -> None:
    operating_limits_store.records[RECORD] = None
    tracker = Touched()
    monkeypatch.setattr(
        runtime_sprint_closer,
        "live_sources",
        lambda _home: LiveSprintCloserSources(
            linear=cast(Any, tracker), dod=cast(Any, tracker)
        ),
    )

    monkeypatch.setenv("ONEX_SPRINT_OWNER_ASSIGNEES", "Owner")
    code = runtime_sprint_closer.main(
        ["run-once", "--live", "--omni-home", str(tmp_path), "--ticket", "OMN-1"]
    )

    assert code == 1
    assert "unrun_max_tries" in capsys.readouterr().err
    assert tracker.calls == []


def test_closer_limits_from_store_travel_with_the_run(
    operating_limits_store: LimitsStore,
) -> None:
    operating_limits_store.records[RECORD] = dict(CHANGED)

    sources = LiveSprintCloserSources(
        linear=cast(Any, object()),
        dod=cast(Any, object()),
        **listed(["OMN-1"]),
        ticket_read_limits=stored_limits(),
    )
    raw = SprintCloserActivities(sources, cast(Any, None)).list_tickets(
        PLAN.model_dump_json()
    )
    answered = ModelSprintCloserTicketList.model_validate_json(raw)

    assert (answered.batch_width, answered.run_budget_seconds) == (2, 15)
    assert answered.limits is not None
    assert answered.limits.model_dump() == CHANGED
