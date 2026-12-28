# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The worker release node replays the recorded landing controller rows (OMN-27682).

Each recorded row (release released, discard_result discarded) goes through the node against an
in-memory store and must come back with the same kind and outcome the controller logged.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
import yaml

from omnimarket.nodes.node_pr_landing_worker_release_effect.handlers.handler_pr_landing_worker_release import (
    HandlerPrLandingWorkerRelease,
    InMemoryWorkerReleaseStore,
)
from omnimarket.nodes.node_pr_landing_worker_release_effect.models.model_worker_release import (
    EnumWorkerReleaseOperation,
    ModelWorkerLeaseFact,
    ModelWorkerReleaseRequest,
)

pytestmark = pytest.mark.unit

FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "landing_worker_release"
    / "recorded_rows.json"
)
ROWS = json.loads(FIXTURE.read_text(encoding="utf-8"))["rows"]
NOW = "2026-12-14T05:46:06Z"


def _handler(store: InMemoryWorkerReleaseStore) -> HandlerPrLandingWorkerRelease:
    container = MagicMock()
    container.get_service.return_value = store
    return HandlerPrLandingWorkerRelease(container)


def _release(row: dict[str, object]) -> ModelWorkerReleaseRequest:
    return ModelWorkerReleaseRequest(
        correlation_id=uuid4(),
        operation=EnumWorkerReleaseOperation.RELEASE,
        lease_id=int(str(row["lease_id"])),
        now=NOW,
        lease=ModelWorkerLeaseFact(
            lease_id=int(str(row["lease_id"])),
            pr=str(row["pr"]),
            engine=str(row["engine"]),
            dispatched_at="2026-12-14T05:30:00Z",
        ),
    )


def _discard(row: dict[str, object]) -> ModelWorkerReleaseRequest:
    return ModelWorkerReleaseRequest(
        correlation_id=uuid4(),
        operation=EnumWorkerReleaseOperation.DISCARD_RESULT,
        lease_id=int(str(row["lease_id"])),
        now=NOW,
        subject=str(row["subject"]),
        head_sha=str(row["head_sha"]),
    )


@pytest.mark.parametrize("row", ROWS, ids=[f"{r['kind']}-{r['tick']}" for r in ROWS])
def test_release_replays_each_recorded_row_to_the_same_kind_and_outcome(
    row: dict[str, object],
) -> None:
    store = InMemoryWorkerReleaseStore()
    handler = _handler(store)
    request = _release(row) if row["kind"] == "release" else _discard(row)
    result = handler.handle(request)
    assert (result.kind, result.outcome) == (row["kind"], row["outcome"])
    assert result.lease_id == row["lease_id"]


def test_release_performs_the_five_writes_for_a_cause_lease_in_controller_order() -> (
    None
):
    store = InMemoryWorkerReleaseStore()
    result = _handler(store).handle(_release(ROWS[1]))
    assert result.writes == (
        "note_engine_limit",
        "mark_released",
        "remove_worktree",
        "append_cost_row",
        "relay_cause_terminal",
    )
    assert store.calls == list(result.writes)


def test_release_of_a_pr_lease_skips_the_cause_terminal_relay() -> None:
    store = InMemoryWorkerReleaseStore()
    result = _handler(store).handle(_release(ROWS[0]))
    assert "relay_cause_terminal" not in result.writes
    assert len(result.writes) == 4


def test_release_is_idempotent_under_one_lease_key() -> None:
    store = InMemoryWorkerReleaseStore()
    handler = _handler(store)
    first = handler.handle(_release(ROWS[1]))
    second = handler.handle(_release(ROWS[1]))
    assert first.idempotency_key == second.idempotency_key == "release:9467"
    assert second.outcome == "released"
    assert second.replayed is True
    assert second.writes == ()
    assert len(store.calls) == 5


def test_release_reports_error_and_retries_after_a_failed_write() -> None:
    store = InMemoryWorkerReleaseStore(fail_on="append_cost_row")
    handler = _handler(store)
    failed = handler.handle(_release(ROWS[0]))
    assert failed.outcome == "error"
    store.fail_on = ""
    retried = handler.handle(_release(ROWS[0]))
    assert retried.outcome == "released"
    assert retried.replayed is False


def test_discard_result_moves_an_existing_result_aside_and_reports_discarded_without_one() -> (
    None
):
    store = InMemoryWorkerReleaseStore(results={9464: {"kind": "pushed"}})
    handler = _handler(store)
    first = handler.handle(_discard(ROWS[2]))
    assert first.outcome == "discarded"
    assert store.results == {}
    assert store.discarded == {9464: {"kind": "pushed"}}
    again = handler.handle(_discard(ROWS[2]))
    assert again.outcome == "discarded"
    assert again.detail == ""


def test_recorded_counts_of_the_covered_inventory_rows_are_the_controllers() -> None:
    ticks = json.loads(
        (
            FIXTURE.parents[1] / "landing_act_inventory" / "recorded_ticks.json"
        ).read_text(encoding="utf-8")
    )["performed"]
    assert ticks["release:released"] == 1025
    assert ticks["discard_result:discarded"] == 192


def test_release_without_a_registered_store_fails_and_reports_nothing_released() -> (
    None
):
    container = MagicMock()
    container.get_service.side_effect = LookupError("no store registered")
    with pytest.raises(LookupError):
        HandlerPrLandingWorkerRelease(container).handle(_release(ROWS[0]))


def test_release_contract_declares_the_command_and_completed_topics() -> None:
    contract = yaml.safe_load(
        (
            Path(__file__).resolve().parents[3]
            / "src/omnimarket/nodes/node_pr_landing_worker_release_effect/contract.yaml"
        ).read_text(encoding="utf-8")
    )
    assert contract["event_bus"]["subscribe_topics"] == [
        "onex.cmd.omnimarket.pr-landing-worker-release-requested.v1"
    ]
    assert contract["terminal_event"] == (
        "onex.evt.omnimarket.pr-landing-worker-release-completed.v1"
    )
    assert contract["event_bus"]["publish_topics"] == [contract["terminal_event"]]
