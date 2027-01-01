# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Records, handler and protocol are those of code_interface.yaml; a closing sets closed_at."""

from __future__ import annotations

from importlib import import_module
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.nodes.node_ci_overflow_reducer.support import (
    NOON,
    N,
    R,
    ask,
    asked,
    day,
    decided,
    record,
    report_read,
    runs_seen,
    seen,
    start_answered,
    state,
)

pytestmark = pytest.mark.unit

PROTOCOL = (
    "omnimarket.nodes.node_ci_overflow_reducer.protocols.protocol_ci_overflow_reducer"
)
NEW_WITH_DEFAULT = {
    "ModelOverflowHost": {"measured_at"},
    "ModelOverflowLoad": {"terms", "judged_at", "measured"},
    "ModelOverflowDecision": {
        "terms",
        "day_cost_micro_usd",
        "day_cost_limit_micro_usd",
        "cost_allows_runs",
    },
    "ModelOverflowOffer": {"cost_places_left"},
}


def _declared() -> list[dict[str, Any]]:
    path = Path(__file__).parent / "code_interface.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))["names"]


def test_overflow_state_rules_interface_record_fields() -> None:
    checked = 0
    for item in _declared():
        name, signature = item["name"], item["signature"]
        if not name.startswith("Model") or name == "ModelOverflowEvent":
            continue
        fields = {part.split(":")[0].strip() for part in signature.split(";")}
        model = getattr(R, name)
        assert set(model.model_fields) == fields, name
        optional = {
            key for key, field in model.model_fields.items() if not field.is_required()
        }
        assert optional == NEW_WITH_DEFAULT.get(name, set()), name
        assert model.model_config.get("frozen") is True, name
        assert model.model_config.get("extra") == "forbid", name
        checked += 1
    assert checked == 23


def test_overflow_state_rules_interface_enum_members() -> None:
    checked = 0
    for item in _declared():
        name, signature = item["name"], item["signature"]
        if not name.startswith("Enum"):
            continue
        members = [m.strip() for m in signature.split(":", 1)[1].split(",")]
        enum = getattr(R, name)
        assert [(m.name, m.value) for m in enum] == [(m, m.lower()) for m in members], (
            name
        )
        checked += 1
    assert checked == 3


def test_overflow_state_rules_interface_handler_and_protocol() -> None:
    try:
        protocol = import_module(PROTOCOL).ProtocolCiOverflowReducer
    except ModuleNotFoundError as error:
        pytest.fail(f"node_ci_overflow_reducer is missing: {error}")
    handler = N.HandlerCiOverflowReducer()
    assert isinstance(handler, protocol)
    question = ask()
    before = state(record("asked", question), today=day(runs=3))
    request = R.ModelOverflowReduceRequest(state=before, event=decided(question))
    assert handler.handle(request) == N.reduce(before, request.event)
    assert handler.handle(request).state.today.runs == 4


def test_overflow_state_rules_closed_at_of_a_refused_start() -> None:
    question = ask()
    result = N.fold_start(
        record("reserved", question), start_answered(question, "refused")
    )
    assert result.closed_at == NOON


def test_overflow_state_rules_closed_at_of_no_result() -> None:
    question = ask()
    result = N.reduce(
        state(record("started", question)), runs_seen(seen(question, "no_result"))
    )
    assert result.state.records[0].closed_at == NOON


@pytest.mark.parametrize("names", [(), None], ids=["no_report", "accepted"])
def test_overflow_state_rules_closed_at_of_a_report(names: Any) -> None:
    item = record("ended")
    if names is None:
        names = (N.report_name(item, 1),)
    result = N.fold_report(item, report_read(item.ask, names))
    assert result.closed_at == NOON


def test_overflow_state_rules_closed_at_of_a_superseded_new_question() -> None:
    old, new = ask(run=100), ask("q2", run=101)
    result = N.reduce(state(record("asked", new)), asked(old))
    closed = [r for r in result.state.records if r.ask.ask_id == old.ask_id]
    assert closed[0].closed_at == NOON
