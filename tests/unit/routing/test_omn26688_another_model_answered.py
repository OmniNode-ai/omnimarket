# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A run that another model answered has an unknown cost, everywhere on this computer
(OMN-26688 AC3).

The cost of a call is worked out at the price of the model that was asked. When the provider
answers with another model and states no charge, that is the price of the wrong model. Metering
and the two views are held by test_omn26688_recorded_price.py (P19 to P24); here are the usage
table, the table of single calls, the receipt and the runs on the dashboard.

Failure modes, listed before the tests. "New" fails on the code before the change:
  U1 new: the usage table counts the asked model's price as measured cost of the other model
  U2 new: in a run with two calls the good one is lost, or the wrong one counts
  U3 new: the table of single calls holds that price as the cost of the other model
  U4 new: the receipt says that the cost is measured, or states a saving
  U5 new: one good call is enough for the receipt of a run with a wrong one
  U6 new: the result line of the TUI shows the amount or a saving (test_result_line_omn26620_a30)
  U7 new: the dashboard shows the stored cost or a saving, in the list or on the run's page
  U8 new: a run that failed after a paid call answered by another model still shows its cost
  U9 new: a run that its time budget cuts off after such a call says that its cost is measured
  U10 new: the dashboard's summary adds up a saving that was worked out from that price
  U11 new: the same run, written once more by a writer that knows no source, gets it back
  U12 new: the asked model is free, and its zero counts as the measured cost of another
  U13 new: the same on a key that runs in a tier that is free for the house
  G1 new: a route that could not be classified leaves the cost measured
  G2 new: an error while the source is worked out leaves the cost measured
  G3 new: an error while the receipt is marked loses the answer, which is paid by then
  V1 the record that goes to the platform changes, or a shared store gets another value
  V2 metering loses the tokens of the run
  V3 a dated name, a vendor in front or a stated charge becomes unknown
  V4 a run on a house route becomes unknown
  V5 the amount is lost, so the cost can no longer be looked up
  V6 the run's cost is no longer the sum of its calls
  V7 a store without the source's column can no longer be read by the dashboard
  V8 a run recorded before the change is shown in another way
  V9 a free model that answers, or a name that ends in ":free", becomes unknown

The runs are real local dispatches; only the provider's answer is made here.
"""

from __future__ import annotations

import asyncio
import json
from decimal import Decimal
from pathlib import Path
from typing import Any, NamedTuple
from uuid import UUID, uuid4

import pytest

from omnimarket.handlers.routing.byok_provider_backends import (
    load_byok_plan_catalog,
)
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers import (
    handler_delegate_skill,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
    port_local_delegation_dispatch as dispatch,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_run_price_source import (
    HandlerRunPriceSource,
)
from omnimarket.nodes.node_projection_read_effect.handlers.handler_projection_read import (
    HandlerProjectionRead,
)
from omnimarket.nodes.node_projection_read_effect.models import (
    ModelProjectionReadRequest,
)
from omnimarket.nodes.node_projection_read_effect.ports.sqlite_row_source import (
    SqliteTableRowSource,
)
from omnimarket.pricing import DEFAULT_BASELINE_MODEL
from omnimarket.projection.discovery import build_projection_topic_map
from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter
from omnimarket.projection.sqlite_metering_reader import read_metering_records
from tests.unit.routing.test_omn26688_recorded_price import (
    _MODEL,
    _NO_ANSWER,
    _OTHER,
    _UNKNOWN,
    _add,
    _answers_as,
    _as_before,
    _ask,
    _first_refused,
    _good,
    _models_dev,
    _own_identity,
    _port,
    _records,
    _Run,
    _shown,
    _source,
    _write_again,
    lists,
    local_server,
    state,
)
from tests.unit.routing.test_omn26688_ten_providers import _ANSWER, _Lists, _route

__all__ = ["_own_identity", "lists", "local_server", "state"]  # fixtures

pytestmark = [pytest.mark.unit, pytest.mark.timeout(180)]

_ELSEWHERE = "other-vendor/fallback-model"
#: Another model than the one asked: one that no price list of onex names, and one that the
#: built-in list prices.
_ANOTHER = pytest.mark.parametrize("answered", [_ELSEWHERE, DEFAULT_BASELINE_MODEL])
_COST = 1.32e-05  # 33 tokens at the asked model's price


class _Usage(NamedTuple):
    """One model's day in the usage table."""

    measured: float | None
    unmeasured_calls: int
    amount: float
    tokens: int


def _usage(state: Path) -> dict[str, _Usage]:
    with _records(state) as conn:
        rows = conn.execute("SELECT * FROM usage_by_model_day").fetchall()
    return {
        r["model_id"]: _Usage(
            None if r["measured_cost_usd"] is None else float(r["measured_cost_usd"]),
            r["unmeasured_call_count"],
            float(r["cost_usd"]),
            r["input_tokens"] + r["output_tokens"],
        )
        for r in rows
    }


def _single_call(state: Path) -> tuple[Any, str]:
    """The run's cost in the table of single calls, and what is said about its tokens."""
    with _records(state) as conn:
        ((cost, source),) = conn.execute(
            "SELECT estimated_cost_usd, usage_source FROM llm_call_metrics"
        ).fetchall()
    return cost, source


def _request(run_id: str | None = None) -> ModelDelegateSkillRequest:
    return ModelDelegateSkillRequest(
        prompt="Explain the tradeoff and cite the evidence.",
        task_type="research",
        source="external-client",
        correlation_id=UUID(run_id) if run_id else uuid4(),
    )


def _receipt(run: _Run) -> Any:
    """The receipt that ``onex delegate --json`` prints, from the dispatch's own result."""

    class _Done:
        async def dispatch(self, **_: Any) -> dict[str, object]:
            return dict(json.loads(json.dumps(run.receipt, default=str)))

    done: Any = _Done()
    return asyncio.run(
        HandlerDelegateSkill(dispatch_port=done).handle(_request(run.id))
    )


def _dashboard(state: Path, run: _Run) -> list[dict[str, Any]]:
    """The run as the dashboard's list of runs and its page of one run get it."""
    topics = {
        topic: exposure
        for topic, exposure in build_projection_topic_map().items()
        if topic.endswith((".decisions.v1", ".correlation-trace.v1"))
        and exposure.table == "delegation_events"
    }
    assert len(topics) == 2
    reader = HandlerProjectionRead(
        topic_map=topics,
        row_source=SqliteTableRowSource(state / "records.sqlite"),
    )
    served = []
    for topic in topics:
        result = asyncio.run(
            reader.handle(
                ModelProjectionReadRequest(
                    topic=topic, tenant_id=str(run.row["tenant_id"])
                )
            )
        )
        assert result.ok, result.response
        served += [dict(r) for r in result.rows if r["correlation_id"] == run.id]
    assert len(served) == 2
    return served


def _summary_saving(state: Path, run: _Run) -> float:
    """The total saving on the dashboard's summary."""
    topic = "onex.snapshot.projection.delegation.summary.v1"
    reader = HandlerProjectionRead(
        topic_map={topic: build_projection_topic_map()[topic]},
        row_source=SqliteTableRowSource(state / "records.sqlite"),
    )
    asked = ModelProjectionReadRequest(topic=topic, tenant_id=str(run.row["tenant_id"]))
    result = asyncio.run(reader.handle(asked))
    assert result.ok, result.response
    (row,) = result.rows
    return float(row["totalSavingsUsd"])


def _money(row: dict[str, Any]) -> dict[str, Any]:
    names = ("cost_usd", "cost_savings_usd", "modelled_savings_usd")
    return {name: row[name] for name in names if name in row}


def _one(
    state: Path, monkeypatch: pytest.MonkeyPatch, answered: str, **more: Any
) -> _Run:
    """One run on the saved OpenRouter key, answered under this name."""
    _models_dev(monkeypatch, {("openrouter", _MODEL): 0.4})
    _add("openrouter", _MODEL)
    port = _port(state, monkeypatch, more.pop("answer", _good), **more)
    _answers_as(monkeypatch, answered)
    return _ask(port, backend_id=_route("openrouter").backend_id)


def _two(state: Path, monkeypatch: pytest.MonkeyPatch, *answered: str) -> _Run:
    """Two paid calls on two saved keys: the first answer is refused, the second taken."""
    _models_dev(monkeypatch, {(p, _MODEL): 0.4 for p in ("openrouter", "gemini")})
    _add("openrouter", _MODEL)
    _add("gemini", _MODEL)
    port = _port(state, monkeypatch, _first_refused)
    _answers_as(monkeypatch, *answered)
    run = _ask(port)
    assert [a["backend_id"] for a in run.receipt["attempts"]] == [
        "byok-openrouter",
        "byok-gemini",
    ]
    return run


# ------------------------------------------------------------------ the four places, one call


@_ANOTHER
def test_ac3_the_two_tables_do_not_count_the_price_of_another_model(
    answered: str, lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """U1, U3, V2, V5."""
    run = _one(state, monkeypatch, answered)
    assert _usage(state) == {answered: _Usage(None, 1, _COST, 33)}
    assert _single_call(state) == (None, "measured")
    assert run.row["cost_usd"] == _COST
    (record,) = read_metering_records(db_path=state / "records.sqlite")
    assert (record.tokens_in, record.tokens_out) == (11, 22)


@_ANOTHER
def test_ac3_the_receipt_says_that_the_cost_is_not_measured(
    answered: str, lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """U4, V5."""
    receipt = _receipt(_one(state, monkeypatch, answered))
    assert receipt.status == "completed"
    assert receipt.metrics.cost_measured is False
    assert receipt.metrics.cost_savings_usd is None
    assert receipt.metrics.cost_usd == _COST
    assert [a.usage_source.value for a in receipt.attempts] == ["unknown"]


@_ANOTHER
def test_ac3_the_dashboard_shows_no_cost_for_the_run(
    answered: str, lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """U7."""
    run = _one(state, monkeypatch, answered)
    for row in _dashboard(state, run):
        assert set(_money(row).values()) == {None}, row


@_ANOTHER
def test_ac3_a_failed_run_that_another_model_answered_shows_no_cost(
    answered: str, lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """U8: the call is paid, the answer is refused, and nothing else can be asked."""
    run = _one(state, monkeypatch, answered, answer=lambda *_: (_NO_ANSWER, {}))
    assert run.receipt["status"] == "failed"
    assert _source(run) == _OTHER
    (day,) = _usage(state).values()
    assert (day.measured, day.unmeasured_calls) == (None, 1)
    assert _single_call(state)[0] is None
    assert _receipt(run).metrics.cost_measured is False
    for row in _dashboard(state, run):
        assert row["cost_usd"] is None, row


@pytest.mark.parametrize(
    ("price", "answered", "measured"),
    [
        (0.4, _MODEL, True),
        (0.4, _ELSEWHERE, False),
        (0.4, DEFAULT_BASELINE_MODEL, False),
        (0.0, _MODEL, True),
        (0.0, _ELSEWHERE, False),
    ],
)
def test_ac3_a_run_that_is_cut_off_does_not_call_that_cost_measured(
    price: float,
    answered: str,
    measured: bool,
    lists: _Lists,
    state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """U9, U12: the first call is paid and its answer refused; the budget ends in the second."""
    _models_dev(monkeypatch, {("openrouter", _MODEL): price})
    _add("openrouter", _MODEL)
    port = _port(state, monkeypatch, _first_refused, effect_process_boundary=True)
    _answers_as(monkeypatch, answered)
    hangs = asyncio.Event()
    started: list[object] = []

    async def effect_child(handler: Any, call: Any, **_: Any) -> Any:
        started.append(call)
        if len(started) == 1:
            return handler(call)
        hangs.set()
        return await asyncio.Event().wait()

    bounded = handler_delegate_skill._await_dispatch

    async def budget_ends_then(call: Any, **more: Any) -> Any:
        run = asyncio.ensure_future(call)
        await asyncio.wait(
            {run, asyncio.ensure_future(hangs.wait())},
            return_when=asyncio.FIRST_COMPLETED,
        )
        return await bounded(run, **{**more, "timeout": 0.01})

    monkeypatch.setattr(
        dispatch, "_run_effect_handler_with_killable_timeout", effect_child
    )
    monkeypatch.setattr(handler_delegate_skill, "_await_dispatch", budget_ends_then)
    receipt = asyncio.run(HandlerDelegateSkill(dispatch_port=port).handle(_request()))
    assert receipt.status == "timeout"
    assert receipt.terminal_failure_cause.value == "timeout"
    paid, cut = receipt.attempts
    assert (paid.failure_class, cut.failure_class) == (
        "quality_gate_failed",
        "timeout",
    )
    assert receipt.metrics.cost_usd == (_COST if price else 0)
    assert receipt.metrics.cost_measured is measured
    assert paid.usage_source.value == ("measured" if measured else "unknown")


@_ANOTHER
def test_ac3_the_dashboards_summary_adds_no_saving_from_that_price(
    answered: str, lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """U10, U11."""
    run = _one(state, monkeypatch, answered)
    assert _summary_saving(state, run) == 0
    row = _write_again(state, run, _COST, cost_savings_usd=0.5)
    assert (row["price_source"], row["cost_usd"]) == (_OTHER[0], _COST)
    assert _summary_saving(state, run) == 0


# ------------------------------------------------------------------------- several calls


@_ANOTHER
@pytest.mark.parametrize("wrong", [0, 1])
def test_ac3_in_a_run_with_two_calls_only_the_good_one_is_measured(
    wrong: int,
    answered: str,
    lists: _Lists,
    state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """U2, U3, V6: the wrong call comes first, or last."""
    names = [_MODEL, _MODEL]
    names[wrong] = answered
    run = _two(state, monkeypatch, *names)
    usage = _usage(state)
    assert (usage[_MODEL].measured, usage[_MODEL].unmeasured_calls) == (_COST, 0)
    assert (usage[answered].measured, usage[answered].unmeasured_calls) == (None, 1)
    assert _single_call(state) == (None, "measured")
    assert sum(day.amount for day in usage.values()) == pytest.approx(
        run.row["cost_usd"]
    )


@_ANOTHER
@pytest.mark.parametrize("wrong", [0, 1])
def test_ac3_one_wrong_call_makes_the_receipt_of_the_run_unknown(
    wrong: int,
    answered: str,
    lists: _Lists,
    state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """U5, and U7 for a run with two calls."""
    names = [_MODEL, _MODEL]
    names[wrong] = answered
    run = _two(state, monkeypatch, *names)
    receipt = _receipt(run)
    said = [a.usage_source.value for a in receipt.attempts]
    assert (said[wrong], said[1 - wrong]) == ("unknown", "measured")
    assert receipt.metrics.cost_measured is False
    assert receipt.metrics.cost_savings_usd is None
    for row in _dashboard(state, run):
        assert row["cost_usd"] is None, row


# ------------------------------------------------------------------------------ in doubt


def test_ac3_a_route_that_cannot_be_classified_is_a_doubt(
    lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """G1: the credential store cannot be read once the provider has answered."""

    def unreadable(_: object) -> bool:
        raise OSError("made up")

    seen = dispatch._AttemptUsage.of

    def of(*args: Any, **more: Any) -> Any:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(dispatch, "_is_customer_byok_route", unreadable)
            return seen(*args, **more)

    monkeypatch.setattr(dispatch._AttemptUsage, "of", of)
    run = _one(state, monkeypatch, DEFAULT_BASELINE_MODEL)
    assert _source(run) == _OTHER
    assert _shown(state, run.id) == _UNKNOWN
    (day,) = _usage(state).values()
    assert day.measured is None


@pytest.mark.parametrize("broken", ["handle", "costs_what_another_model_costs"])
def test_ac3_an_error_in_the_comparison_is_a_doubt(
    broken: str, lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """G2: the run is recorded and answered, and its cost is unknown."""
    from omnimarket.nodes.node_projection_delegation.handlers import (
        handler_run_price_source as module,
    )

    def fails(*_: Any) -> Any:
        raise RuntimeError("made up")

    owner = HandlerRunPriceSource if broken == "handle" else module.ModelRunCall
    monkeypatch.setattr(owner, broken, fails)
    run = _one(state, monkeypatch, DEFAULT_BASELINE_MODEL)
    assert run.receipt["status"] == "completed"
    assert _source(run) == _OTHER
    assert _shown(state, run.id) == _UNKNOWN
    (day,) = _usage(state).values()
    assert day.measured is None


def test_ac3_an_error_while_the_receipt_is_marked_keeps_the_answer(
    lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """G3: the marking cannot read the run's calls; the answer stays, its cost is unknown."""
    seen = HandlerRunPriceSource.receipt

    def unreadable(self: Any, attempts: Any, _: Any) -> Any:
        return seen(self, attempts, [object()])

    monkeypatch.setattr(HandlerRunPriceSource, "receipt", unreadable)
    run = _one(state, monkeypatch, _MODEL)
    # the run keeps the answer without its heading
    answer = _ANSWER.removeprefix("### ANSWER\n")
    assert (run.receipt["status"], run.receipt["content"]) == ("completed", answer)
    assert _receipt(run).metrics.cost_measured is False


# -------------------------------------------------------------------- what must stay as it is


@pytest.mark.parametrize("answered", [_MODEL, _ELSEWHERE])
def test_ac3_the_platform_and_a_shared_store_get_what_they_got_before(
    answered: str, lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """V1: the same record whichever model answered, but for the model's name."""
    _models_dev(monkeypatch, {("openrouter", _MODEL): 0.4})
    _add("openrouter", _MODEL)
    shared = InmemoryDatabaseAdapter()
    port = _port(state, monkeypatch, _good, evidence_db=shared)
    sent: list[Any] = []
    monkeypatch.setattr(port, "_publish_terminal", lambda p, **_: sent.append(p))
    _answers_as(monkeypatch, answered)
    _ask(port, backend_id=_route("openrouter").backend_id, tenant_id="omninode")
    (record,) = sent
    assert record["model_name"] == answered
    metrics = record["metrics"]
    assert (metrics["cost_usd"], metrics["cost_measured"]) == (_COST, True)
    assert metrics["cost_savings_usd"] > 0
    (attempt,) = record["attempts"]
    assert (attempt["usage_source"], attempt["cost_usd"]) == ("measured", _COST)
    assert _OTHER[0] not in json.dumps(record, default=str)
    (call,) = shared.query("usage_by_model_day_calls", {})
    assert (call["usage_source"], float(call["cost_usd"])) == ("measured", _COST)
    (single,) = shared.query("llm_call_metrics", {})
    assert float(single["estimated_cost_usd"]) == _COST


@pytest.mark.parametrize(
    ("answered", "charge"),
    [
        (_MODEL, None),
        (f"{_MODEL}-20251001", None),
        (f"vendor/{_MODEL}", None),
        (_ELSEWHERE, 0.5),
    ],
)
def test_ac3_the_asked_model_and_a_stated_charge_stay_measured(
    answered: str,
    charge: float | None,
    lists: _Lists,
    state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """V3."""
    stated = {} if charge is None else {"cost": charge}
    run = _one(state, monkeypatch, answered, answer=lambda *_: (_ANSWER, stated))
    cost = _COST if charge is None else charge
    assert _usage(state) == {answered: _Usage(cost, 0, cost, 33)}
    assert _single_call(state) == (cost, "measured")
    metrics = _receipt(run).metrics
    assert (metrics.cost_usd, metrics.cost_measured) == (cost, True)
    assert metrics.cost_savings_usd is not None
    assert _summary_saving(state, run) == pytest.approx(run.row["cost_savings_usd"])
    assert (run.row["cost_savings_usd"] > 0) is (charge is None)
    for row in _dashboard(state, run):
        assert float(row["cost_usd"]) == cost


def test_ac3_a_house_route_stays_as_it_is(
    lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """V4: the same call, but the route is not a saved key."""
    monkeypatch.setattr(dispatch, "_is_customer_byok_route", lambda _: False)
    run = _one(state, monkeypatch, _ELSEWHERE)
    assert _source(run) == (None, None)
    assert _usage(state) == {_ELSEWHERE: _Usage(_COST, 0, _COST, 33)}
    assert _single_call(state) == (_COST, "measured")
    assert _receipt(run).metrics.cost_measured is True
    for row in _dashboard(state, run):
        assert float(row["cost_usd"]) == _COST


@pytest.mark.parametrize("store", ["without the column", "of omnimarket#9725"])
def test_ac3_the_dashboard_shows_a_run_from_before_as_before(
    store: str, lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """V7, V8: omnimarket#9725 recorded models.dev for a run that another model answered."""
    run = _one(state, monkeypatch, _ELSEWHERE)
    if store == "without the column":
        _as_before(state)
    else:
        with _records(state) as conn:
            conn.execute("UPDATE delegation_events SET price_source = 'models.dev'")
    for row in _dashboard(state, run):
        assert Decimal(str(row["cost_usd"])) == Decimal("0.0000132")


# ------------------------------------------------------------------- the asked model is free

_ZAI = load_byok_plan_catalog()[("glm", "general_api")]
_ZAI_COSTS = {
    price.model_name: price.input_per_1m_usd + price.output_per_1m_usd
    for price in (_ZAI.pricing, *_ZAI.model_prices)
    if price is not None
}
_ZAI_FREE = next(name for name, usd in _ZAI_COSTS.items() if usd == 0)
_ZAI_PRICED = next(name for name, usd in _ZAI_COSTS.items() if usd > 0)


def _asked_free(
    lists: _Lists,
    state: Path,
    monkeypatch: pytest.MonkeyPatch,
    answered: str,
    *,
    free_tier: bool = False,
) -> _Run:
    """One run on the saved Z.AI key that asks the free model. In a free tier: the key
    before it answers without a text, and the next key takes over the tier of that one."""
    _models_dev(monkeypatch, {})
    names = [answered]
    if free_tier:
        _add("openrouter", _MODEL)
        names = [_MODEL, answered]
    lists.models = [_ZAI_FREE]
    _add("glm", _ZAI_FREE)

    def text(url: str, _: int) -> tuple[str, dict[str, object]]:
        return (_ANSWER if "z.ai" in url else _NO_ANSWER), {}

    port = _port(state, monkeypatch, text)
    _answers_as(monkeypatch, *names)
    run = _ask(port, **({} if free_tier else {"backend_id": _route("glm").backend_id}))
    assert [a["model_id"] for a in run.receipt["attempts"]] == names
    assert (run.row["cost_tier_name"] == "cheap_frontier") is free_tier
    return run


@pytest.mark.parametrize("free_tier", [False, True])
@pytest.mark.parametrize("answered", [_ZAI_PRICED, _ELSEWHERE])
def test_ac3_the_zero_of_a_free_model_is_not_the_price_of_another(
    answered: str,
    free_tier: bool,
    lists: _Lists,
    state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """U12, U13: one that has a price answers, or one that nobody prices."""
    run = _asked_free(lists, state, monkeypatch, answered, free_tier=free_tier)
    assert _source(run) == _OTHER
    assert _shown(state, run.id) == _UNKNOWN
    metrics = _receipt(run).metrics
    assert (metrics.cost_measured, metrics.cost_savings_usd) == (False, None)
    assert _usage(state)[answered].measured is None
    assert _summary_saving(state, run) == 0
    for row in _dashboard(state, run):
        assert set(_money(row).values()) == {None}, row


@pytest.mark.parametrize(
    ("answered", "free_tier"),
    [
        (_ZAI_FREE, False),
        (_ZAI_FREE, True),
        ("some-vendor/some-model:free", False),
    ],
)
def test_ac3_a_free_model_that_answers_stays_free(
    answered: str,
    free_tier: bool,
    lists: _Lists,
    state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """V9: the free model itself, and one whose own name says that it is free."""
    run = _asked_free(lists, state, monkeypatch, answered, free_tier=free_tier)
    assert _source(run) == (None, None)
    assert _receipt(run).metrics.cost_measured is True
    assert _usage(state)[answered].measured == 0
