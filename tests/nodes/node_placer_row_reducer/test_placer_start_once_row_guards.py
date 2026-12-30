# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Guards of the row that no other test held: each case turns red when its guard is removed."""

from __future__ import annotations

import typing
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import yaml
from omnibase_infra.protocols import ProtocolEventBusLike
from omnibase_infra.runtime.auto_wiring.discovery import discover_contracts_from_paths
from omnibase_infra.runtime.auto_wiring.handler_wiring import (
    _node_kind_from_node_type,
    _normalize_handler_result,
    _select_dispatch_result_output_topic,
)
from omnibase_infra.runtime.event_bus_subcontract_wiring import (
    load_published_events_map,
)
from omnibase_infra.runtime.service_dispatch_result_applier import (
    build_contract_result_applier,
)

from omnimarket.nodes.node_placer_row_reducer.handlers.handler_placer_row_reducer import (
    HandlerPlacerRowReducer,
)
from omnimarket.nodes.node_placer_row_reducer.models.model_placer_row import (
    ModelPlacerRowRequest,
)
from tests.nodes.node_placer_row_reducer.placer_row_builders import (
    FACTS,
    assignment,
    decide,
    event,
    granted,
    marked,
    row,
    run,
)

_CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_placer_row_reducer/contract.yaml"
)


def _receipt(line_run: dict[str, Any]) -> dict[str, Any]:
    return event(
        "receipt_read",
        provenance="target_receipt",
        holder="placer-one",
        lease_number=3,
        lease="live",
        run=line_run,
        outcome="ok",
        slot="taken",
    )


def _report(kind: str, line_run: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """One event of each kind that reports a run, and the phase of the line it fits."""
    if kind == "receipt_read":
        return _receipt(line_run), "leased"
    if kind == "review_lease_asked":
        return (
            event(
                kind,
                provenance="target_receipt",
                holder="placer-two",
                lease="ended",
                run=line_run,
                outcome="ok",
                slot="taken",
            ),
            "in_review",
        )
    if kind == "audited_exit":
        return (
            event(
                kind,
                provenance="target_reading",
                run=line_run,
                slot="taken",
                no_process=True,
            ),
            "leased",
        )
    return event(kind, provenance="target_reading", run=line_run), "leased"


_KINDS = [
    "receipt_read",
    "review_lease_asked",
    "audited_exit",
    "seen_running",
    "slot_revoked",
]
_CHANGES = {
    "grant_id": ("grant-6", "wrong_identity"),
    "assignment_digest": ("digest-6", "wrong_identity"),
    "line_key": ("line-8", "wrong_identity"),
    "text_digest": ("text-9", "wrong_identity"),
    "revision": (2, "stale"),
    "lease_number": (2, "stale"),
}


@pytest.mark.parametrize("kind", _KINDS)
@pytest.mark.parametrize("name", list(_CHANGES))
def test_placer_start_once_a_report_of_another_run_is_refused(
    kind: str, name: str
) -> None:
    value, reason = _CHANGES[name]
    change, phase = _report(kind, run(**{name: value}))
    line = granted(phase=phase)
    got = decide(line, change)
    assert got["reason"] == reason
    assert got["row"] == line
    assert got["intents"] == []


@pytest.mark.parametrize("kind", _KINDS)
def test_placer_start_once_a_report_before_the_consume_is_refused(kind: str) -> None:
    change, phase = _report(kind, run())
    line = marked(phase=phase)
    got = decide(line, change)
    assert got["reason"] == "no_grant"
    assert got["row"] == line


def test_placer_start_once_a_consume_without_a_lease_answer_is_refused() -> None:
    line = marked()
    got = decide(line, event("consume_asked", holder="placer-one", run=run()))
    assert (got["reason"], got["row"]) == ("invalid_event", line)


@pytest.mark.parametrize("kind", ["release_asked", "reset_asked"])
def test_placer_start_once_a_successor_keeps_a_consumed_mark_while_the_slot_is_taken(
    kind: str,
) -> None:
    line = granted(
        lease_number=4, phase="in_review" if kind == "reset_asked" else "leased"
    )
    fields: dict[str, Any] = {"slot": "taken"}
    if kind == "release_asked":
        fields |= {"holder": "placer-one", "lease_number": 4}
    got = decide(line, event(kind, **fields))
    assert (got["reason"], got["row"]) == ("undecided", line)


def test_placer_start_once_the_write_intent_names_the_send_number_of_the_row() -> None:
    line = granted(send_number=7, assignment=assignment(send_number=7))
    got = decide(line, event("lease_lapsed", holder="placer-one", lease_number=3))
    write = next(i for i in got["intents"] if i["kind"] == "write_row")
    assert write["send_number"] == 7


@pytest.mark.parametrize("send_number", [0, 1, 2])
def test_placer_start_once_an_attempt_passes_the_allowed_number_only_per_send(
    send_number: int,
) -> None:
    line = granted(
        attempt=2 + send_number,
        send_number=send_number,
        assignment=assignment(attempt=2 + send_number, send_number=send_number),
    )
    over = line | {
        "attempt": 3 + send_number,
        "assignment": line["assignment"] | {"attempt": 3 + send_number},
    }
    assert decide(line, event("target_unreadable"))["reason"] == "no_change"
    assert decide(over, event("target_unreadable"))["reason"] == "invalid_row"


def test_placer_start_once_the_contract_names_the_operation_and_the_command_topic() -> (
    None
):
    contract = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    routed = contract["handler_routing"]["handlers"]
    assert [entry["operation"] for entry in routed] == ["decide_placer_row"]
    topic = "onex.cmd.omnimarket.placer-row-decision-requested.v1"
    assert contract["event_bus"]["subscribe_topics"] == [topic]
    assert contract["runtime_dispatch"]["command_topic"] == topic


def test_placer_start_once_a_consume_without_a_holder_is_an_invalid_event() -> None:
    line = marked()
    got = decide(line, event("consume_asked", lease="live", run=run()))
    assert (got["reason"], got["row"]) == ("invalid_event", line)


def _mark_event(**change: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "holder": "placer-one",
        "lease_number": 3,
        "grant_id": "grant-5",
        "assignment_digest": "digest-5",
        "facts": FACTS,
    }
    return event("marked", **(fields | change))


def test_placer_start_once_a_mark_without_an_assignment_digest_is_answered() -> None:
    change = _mark_event()
    del change["assignment_digest"]
    got = decide(row(), change)
    assert (got["reason"], got["row"], got["intents"]) == ("invalid_event", row(), [])


def test_placer_start_once_the_write_intent_of_a_mark_names_the_send_number_before_it() -> (
    None
):
    got = decide(row(send_number=4), _mark_event())
    assert got["row"]["send_number"] == 5
    write = next(i for i in got["intents"] if i["kind"] == "write_row")
    assert write["send_number"] == 4


async def test_placer_start_once_the_runtime_publishes_every_answer_of_the_node() -> (
    None
):
    """The contract through the runtime's own publish decision and topic lookup, with every class ``handle`` returns."""
    decided = "onex.evt.omnimarket.placer-row-decided.v1"
    manifest = discover_contracts_from_paths([_CONTRACT])
    assert not manifest.errors, manifest.errors
    contract = manifest.contracts[0]
    kind = _node_kind_from_node_type(contract.node_type)
    names = frozenset(load_published_events_map(contract.contract_path))
    applied, refused = (
        HandlerPlacerRowReducer().handle(
            ModelPlacerRowRequest.model_validate(
                {"row": row(), "row_version": "version-a", "event": change}
            )
        )
        for change in (_mark_event(), _mark_event(facts=None))
    )
    assert (applied.reason, refused.reason) == ("applied", "invalid_event")
    returned = typing.get_type_hints(HandlerPlacerRowReducer.handle)["return"]
    assert {type(applied), type(refused)} == set(
        typing.get_args(returned) or (returned,)
    )
    for answer in (applied, refused):
        result = _normalize_handler_result(answer, {}, None, kind, names)
        assert result is not None
        assert result.output_events == [answer], "the answer is not published"
        assert not result.projection_intents, "the answer is taken as a projection"
        bus = AsyncMock(spec=ProtocolEventBusLike)
        applier = build_contract_result_applier(
            event_bus=bus,
            contract_path=contract.contract_path,
            publish_topics=contract.event_bus.publish_topics,
            output_topic=_select_dispatch_result_output_topic(contract),
            output_topic_map=load_published_events_map(contract.contract_path),
            allowed_output_topics=contract.event_bus.publish_topics,
        )
        await applier.apply(result, correlation_id=uuid4())
        bus.publish_envelope.assert_awaited_once()
        assert bus.publish_envelope.await_args.kwargs["topic"] == decided
