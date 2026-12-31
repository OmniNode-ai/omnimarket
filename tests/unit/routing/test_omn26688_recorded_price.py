# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A run on a saved key counts at the price it recorded, with its source (OMN-26688 AC3).

Failure modes, listed before the tests. "New" fails on the code before the change:
  P1  new: a run priced by its provider shows as unknown in ``onex metering``, ``--json``
      or ``/metering``: a price onex ships, one from the provider's list, a reported charge
  P2  new: a run priced by models.dev shows as unknown there, or with another figure
  P3  new: the stored source is missing or not the one the call used, or its read time is
      missing; also when the call ran in the separate worker process
  P4  new: a reported charge is stored with models.dev as its source
  P5  new: a run with calls from two sources loses one of them, or a local call before the
      saved key leaves the run unknown
  P6  new: the recorded cost is missing in one of the four places that show it
  P7  new: a run that failed after a paid call does not show its spend, or shows a saving
  P8  a run with no price anywhere gets a figure or a zero
  P9  a run with one call without a source, or one settled by a shrink retry, shows a part
      of its cost as the whole
  P10 a figure of a run recorded before the change differs after the update, after the next
      delegation, or after a later recalculation from what the old rule gives; or the
      update itself starts a recalculation
  P11 new: a recalculation, or a second write without a source, makes the run unknown
      again; or the source stays beside another cost
  P12 the record sent to the platform, or a list of columns shared with it, changes
  P13 the dispatch writes or asks for the new columns in a store that is not the local file
  P14 a price list is asked while metering reads a priced run (what made reading slow; how
      long 25,000 runs take is measured by hand and not timed here)
  P15 a test arm's price, a tier's flat rate, a free model or a stored zero counts as spend
  P16 a store without the new columns or with older views can no longer be read, also one
      that this process cannot write, or one so old that a table is renamed on its update
  P17 new: the rule and the views from before cannot read a store of the new version
  P18 a run whose first model is refused, and that the next model of the customer's list
      answers, shows the refused model's price or source, or shows none
  P19 new: the provider answers with another model than the one asked and states no charge,
      and the cost at the asked model's price is shown as measured
  P20 the asked model under another spelling loses its price: a dated name, a name with or
      without the vendor in front, other letter case
  P21 new: a name that only looks like the asked model keeps the price: the same name from
      another vendor, a longer name, a number that need not be a date, another date
  P22 a charge that the provider states is lost because the name differs
  P23 new: in a run with several calls the cost is shown although another model answered one
  P24 new: a store that already has the views of the first price change (omnimarket#9725)
      keeps them, does not open, or shows a run it recorded in another way
  And new: an error while the source is worked out loses the record of a run whose provider
      has already answered

The runs are real local dispatches; only the provider's answer is made here.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sqlite3
from collections.abc import Callable, Mapping
from decimal import Decimal
from importlib.resources import files
from pathlib import Path
from typing import Any, NamedTuple
from unittest.mock import Mock
from uuid import UUID, uuid4

import httpx
import pytest
from click.testing import CliRunner

from omnimarket.cli.cli_metering import metering_command
from omnimarket.cli.cli_secret import models_group
from omnimarket.handlers import model_catalog
from omnimarket.handlers.routing import byok_model_discovery, byok_provider_backends
from omnimarket.local_deployment import tenant_identity
from omnimarket.models import model_local_install_schema
from omnimarket.models.delegation.wire.model_delegate_skill_terminal_projection import (
    ModelDelegateSkillTerminalProjection,
)
from omnimarket.models.priced_spend import priced_spend
from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
    port_local_delegation_dispatch as dispatch,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_llm_delegation_call as effect,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import transport
from omnimarket.nodes.node_metering_summary_compute import (
    METERING_COLUMNS,
    METERING_SHARED_STORE_COLUMNS,
)
from omnimarket.nodes.node_onex_setup_effect.metering_page import parse_metering
from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    HandlerProjectionDelegation,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_run_price_source import (
    HandlerRunPriceSource,
)
from omnimarket.nodes.node_projection_delegation.models.model_run_savings_columns import (
    RUN_SAVINGS_INPUT_COLUMNS,
)
from omnimarket.pricing import DEFAULT_BASELINE_MODEL
from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter
from omnimarket.projection.sqlite_metering_reader import read_metering_records
from tests.unit.delegation import test_shrink_retry_local_port_omn20172 as shrink
from tests.unit.routing.test_omn26688_ten_providers import (
    _ANSWER,
    _MODEL,
    KEYED,
    _index,
    _Lists,
    _route,
    lists,
    local_server,
    state,
)

__all__ = ["lists", "local_server", "state"]  # fixtures, used by name below

pytestmark = [pytest.mark.unit, pytest.mark.timeout(180)]

_SOURCE = ("price_source", "price_read_at")
#: The model whose price onex ships with the provider: 0.15 and 0.5 US dollars per 1M.
_SHIPPED = (
    byok_provider_backends.load_byok_plan_catalog()[("glm", "general_api")]
    .model_prices[0]
    .model_name
)
_READ_AT = "2026-12-28T06:00:00Z"  # when the models.dev copy of _index was read
_NO_ANSWER = ""  # an answer with no text: the provider counts it, the gate refuses it


@pytest.fixture(autouse=True)
def _own_identity(state: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(
        tenant_identity, "default_evidence_db_path", lambda: state / "records.sqlite"
    )
    tenant_identity.reset_local_tenant_identity_cache()
    yield
    tenant_identity.reset_local_tenant_identity_cache()


class _Run(NamedTuple):
    id: str
    receipt: dict[str, Any]
    row: dict[str, Any]


Answer = Callable[[str, int], tuple[str, Mapping[str, object]]]


def _add(provider: str, *models: str, url: str | None = None) -> None:
    """``onex models add`` for one provider, with its models in order."""
    key = next((p for p in KEYED if p.stored == provider), None)
    args = ["add", key.typed if key else provider, *(("--url", url) if url else ())]
    for model in models:
        args += ["--model", model]
    done = CliRunner().invoke(models_group, args, input=f"{key.key}\n" if key else None)
    assert done.exit_code == 0, (done.output, done.exception)


def _models_dev(
    monkeypatch: pytest.MonkeyPatch, prices: dict[tuple[str, str], float]
) -> None:
    index = _index(prices)
    monkeypatch.setattr(model_catalog, "pricing_models_dev_index", lambda: index)


def _port(
    state: Path, monkeypatch: pytest.MonkeyPatch, answer: Answer, **more: Any
) -> dispatch.LocalDelegationDispatchPort:
    calls: list[str] = []

    def post(*, endpoint_url: str, payload: dict[str, Any], **_: Any) -> Any:
        text, usage = answer(endpoint_url, len(calls))
        calls.append(endpoint_url)
        return transport.ModelTransportResponse(
            status_code=200,
            latency_ms=1,
            json_body={
                "model": payload["model"],
                "choices": [{"message": {"content": text}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 22, **usage},
            },
        )

    monkeypatch.setattr(transport, "post_chat_completion", post)
    monkeypatch.setattr(effect, "_is_endpoint_healthy", lambda _: True)
    monkeypatch.setattr(effect, "_get_served_model_ids", lambda _: None)
    monkeypatch.setattr(dispatch, "RunStepRecorder", Mock())
    store: dict[str, Any] = (
        {} if "evidence_db" in more else {"evidence_db_path": state / "records.sqlite"}
    )
    port = dispatch.LocalDelegationDispatchPort(
        effect_handler=effect.HandlerLlmDelegationCall(),
        **{"effect_process_boundary": False, **store, **more},
    )
    monkeypatch.setattr(port, "_quota_snapshot", Mock(return_value=None))
    monkeypatch.setattr(port, "_deliver_quota_observation", Mock())
    return port


def _ask(port: dispatch.LocalDelegationDispatchPort, **over: Any) -> _Run:
    correlation_id = uuid4()
    receipt = asyncio.run(
        port.dispatch(
            prompt="Explain the tradeoff and cite the evidence.",
            correlation_id=correlation_id,
            max_tokens=256,
            source_file_path=None,
            source_session_id=None,
            wait=True,
            execution_timeout_seconds=60,
            terminal_delivery_margin_seconds=5,
            quality_contract_mode="extend_task_class",
            acceptance_criteria=(),
            task_type="research",
            **{"tenant_id": None, **over},
        )
    )
    (row,) = port._evidence_db.query(
        "delegation_events", {"correlation_id": str(correlation_id)}
    )
    return _Run(str(correlation_id), receipt, dict(row))


def _good(_url: str, _n: int) -> tuple[str, Mapping[str, object]]:
    return _ANSWER, {}


def _run(
    state: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    answer: Answer = _good,
    **more: Any,
) -> _Run:
    """One run pinned to the provider's saved key."""
    return _ask(
        _port(state, monkeypatch, answer, **more),
        backend_id=_route(provider).backend_id,
    )


def _source(run: _Run) -> tuple[Any, Any]:
    return run.row.get("price_source"), run.row.get("price_read_at")


@contextlib.contextmanager
def _records(state: Path) -> Any:
    with contextlib.closing(sqlite3.connect(state / "records.sqlite")) as conn, conn:
        conn.row_factory = sqlite3.Row
        yield conn


def _json(state: Path) -> dict[str, Any]:
    done = CliRunner().invoke(
        metering_command, ["--db", str(state / "records.sqlite"), "--json"]
    )
    assert done.exit_code == 0, (done.output, done.exception)
    return dict(json.loads(done.stdout))


class _Shown(NamedTuple):
    """The spend of one run, in each place that shows it. None is unknown."""

    metering: Decimal | None
    run_measured: bool
    savings: Decimal | None
    routing: Decimal | None


def _usd(value: object) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def _shown(state: Path, run_id: str) -> _Shown:
    """Read back from the store. The routing data is per model: one run in the store."""
    (record,) = [
        r
        for r in read_metering_records(db_path=state / "records.sqlite")
        if r.correlation_id == run_id
    ]
    with _records(state) as conn:
        (measured,) = conn.execute(
            "SELECT savings_measurement FROM delegation_events "
            "WHERE correlation_id = ?",
            (run_id,),
        ).fetchone()
        (sessions,) = conn.execute(
            "SELECT sessions FROM projection_delegation_savings"
        ).fetchone()
        (tiers,) = conn.execute(
            "SELECT by_tier FROM projection_delegation_model_routing"
        ).fetchone()
    (session,) = [s for s in json.loads(sessions) if s["session_id"] == run_id]
    costs = [m["cost_usd"] for t in json.loads(tiers)["tiers"] for m in t["models"]]
    return _Shown(
        record.spend_usd,
        measured == "measured",
        _usd(session["local_cost_usd"]),
        _usd(costs[0]),
    )


def _everywhere(cost: str) -> _Shown:
    return _Shown(Decimal(cost), True, Decimal(cost), Decimal(cost))


_UNKNOWN = _Shown(None, False, None, None)


class _PricedLists(_Lists):
    """Model lists that state a price, as OpenRouter's does (USD per token)."""

    def __call__(self, **more: Any) -> Any:
        answer = super().__call__(**more)
        for row in answer["data"]:
            row["pricing"] = {"prompt": "0.0000004", "completion": "0.0000004"}
        return answer


def _keep_priced_list(
    provider: str, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The provider's own list, read and kept as the page that shows it does."""
    monkeypatch.setattr(byok_model_discovery, "get_models_json", _PricedLists())
    monkeypatch.setattr(model_catalog, "_onex_home", lambda: state)
    model_catalog.list_and_remember_models(provider, "a made-up key")


# ---------------------------------------------------------------- one call, one source


@pytest.mark.parametrize(
    ("case", "cost", "source", "read"),
    [
        ("shipped", "0.00001265", "byok_provider_backends", False),
        ("own list", "0.0000132", "openrouter", True),
        ("models.dev", "0.0000132", "models.dev", True),
        ("reported", "0.5", "provider_reported", False),
        ("reported, no list price", "0.5", "provider_reported", False),
    ],
)
def test_ac3_a_run_on_a_saved_key_counts_at_its_recorded_price(
    case: str,
    cost: str,
    source: str,
    read: bool,
    lists: _Lists,
    state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1, P2, P3, P4, P6. models.dev states another price wherever it must not win."""
    provider = "glm" if case == "shipped" else "openrouter"
    model = _SHIPPED if case == "shipped" else _MODEL
    dearer = 9.0 if case in ("shipped", "own list") else 0.4
    _models_dev(
        monkeypatch,
        {} if case.endswith("no list price") else {(provider, model): dearer},
    )
    lists.models = [model]
    _add(provider, model)
    if case == "own list":
        _keep_priced_list(provider, state, monkeypatch)
    usage = {"cost": 0.5} if case.startswith("reported") else {}

    run = _run(state, monkeypatch, provider, lambda *_: (_ANSWER, usage))

    assert Decimal(str(run.row["cost_usd"])) == Decimal(cost)
    assert _shown(state, run.id) == _everywhere(cost)
    stored, read_at = _source(run)
    assert stored == source
    assert bool(read_at) is read
    if source == "models.dev":
        assert read_at == _READ_AT

    row = _json(state)
    assert Decimal(row["spend_usd"]) == Decimal(cost)
    assert (row["runs_measured"], row["runs_unknown_spend"]) == (1, 0)
    for group in ("by_model", "by_provider"):
        assert [Decimal(r["spend_usd"]) for r in row[group]] == [Decimal(cost)], group
    page = parse_metering(row)
    assert page is not None
    shown = {page.cost, *(m[3] for m in page.models)}
    assert shown == ({"$0.5000"} if cost == "0.5" else shown - {"Not measured"})


def test_ac3_the_source_survives_the_separate_worker_process(
    lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P3: ``onex delegate`` makes the call in a process of its own."""
    _models_dev(monkeypatch, {("openrouter", _MODEL): 0.4})
    _add("openrouter", _MODEL)
    run = _run(state, monkeypatch, "openrouter", effect_process_boundary=True)
    assert run.receipt["status"] == "completed", run.receipt
    assert _source(run) == ("models.dev", _READ_AT)


def test_ac3_a_run_that_failed_after_a_paid_call_shows_its_spend_and_no_saving(
    lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P7."""
    _models_dev(monkeypatch, {("openrouter", _MODEL): 0.4})
    _add("openrouter", _MODEL)
    run = _run(state, monkeypatch, "openrouter", lambda *_: (_NO_ANSWER, {}))
    assert run.receipt["status"] == "failed"
    shown = _shown(state, run.id)
    assert (shown.metering, shown.savings, shown.routing) == (Decimal("0.0000132"),) * 3
    assert _source(run) == ("models.dev", _READ_AT)
    row = _json(state)
    assert Decimal(row["spend_usd"]) == Decimal("0.0000132")
    assert Decimal(row["savings_usd"] or 0) == 0
    assert Decimal(str(run.row["modelled_savings_usd"] or 0)) == 0


def test_ac3_an_error_about_the_source_does_not_lose_the_run(
    lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The provider has answered and is paid: the run is recorded, with no source."""
    _models_dev(monkeypatch, {("openrouter", _MODEL): 0.4})
    _add("openrouter", _MODEL)

    def broken(*_: Any) -> Any:
        raise RuntimeError("made up")

    monkeypatch.setattr(HandlerRunPriceSource, "handle", broken)
    run = _run(state, monkeypatch, "openrouter")
    assert run.receipt["status"] == "completed"
    assert run.row["cost_usd"] == 1.32e-05
    assert _source(run) == (None, None)
    assert _shown(state, run.id) == _UNKNOWN


# ----------------------------------------------------------------- runs with several calls


def _first_refused(_url: str, n: int) -> tuple[str, Mapping[str, object]]:
    return (_NO_ANSWER if n == 0 else _ANSWER), {}


def _tried(run: _Run) -> list[str]:
    assert run.receipt["status"] == "completed", run.receipt
    return [str(a["backend_id"]) for a in run.receipt["attempts"]]


def test_ac3_a_run_with_calls_from_two_sources_keeps_both(
    lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P5: two models on one key, the first at Z.AI's own price."""
    lists.models = [_SHIPPED, _MODEL]
    _models_dev(monkeypatch, {("glm", _MODEL): 0.4})
    _add("glm", _SHIPPED, _MODEL)
    run = _ask(_port(state, monkeypatch, _first_refused))
    assert _tried(run) == ["byok-glm-general"] * 2
    assert _source(run) == ("byok_provider_backends + models.dev", _READ_AT)
    assert _shown(state, run.id) == _everywhere("0.00002585")


def test_ac3_two_calls_from_one_source_name_it_once(
    lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P5: two keys, both priced by models.dev."""
    _models_dev(monkeypatch, {("openrouter", _MODEL): 0.8, ("gemini", _MODEL): 1.2})
    _add("openrouter", _MODEL)
    _add("gemini", _MODEL)
    run = _ask(_port(state, monkeypatch, _first_refused))
    assert _tried(run) == ["byok-openrouter", "byok-gemini"]
    assert _source(run) == ("models.dev", _READ_AT)
    assert _shown(state, run.id) == _everywhere("0.000066")


def test_ac3_a_run_with_two_read_times_keeps_the_older(
    lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P3: the first key is priced from the provider's list, kept just now, and the second
    from the models.dev copy of two days before."""
    _models_dev(monkeypatch, {("gemini", _MODEL): 0.4})
    _add("openrouter", _MODEL)
    _add("gemini", _MODEL)
    _keep_priced_list("openrouter", state, monkeypatch)
    run = _ask(_port(state, monkeypatch, _first_refused))
    assert _tried(run) == ["byok-openrouter", "byok-gemini"]
    assert _source(run) == ("openrouter + models.dev", _READ_AT)
    assert _shown(state, run.id) == _everywhere("0.0000264")


def test_ac3_a_local_call_before_the_saved_key_needs_no_source(
    lists: _Lists, local_server: str, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P5: the local model answers first and is refused; it cost nothing."""
    _models_dev(monkeypatch, {("reflection", _MODEL): 0.4})
    _add("reflection", _MODEL)
    _add("local", _MODEL, url=local_server)
    run = _ask(_port(state, monkeypatch, _first_refused))
    assert _tried(run)[0].startswith("local")
    assert _tried(run)[1:] == ["byok-reflection"]
    assert _source(run) == ("models.dev", _READ_AT)
    assert _shown(state, run.id) == _everywhere("0.0000132")


@pytest.mark.parametrize("unpriced", ["openrouter", "gemini", "both"])
def test_ac3_a_run_with_an_unpriced_call_stays_unknown(
    unpriced: str, lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P8, P9: a saved key's call with no price costs 0 in the record. It runs in a tier
    that the routing settings declare free, and still it is a call nobody could price."""
    prices = {(p, _MODEL): 0.4 for p in ("openrouter", "gemini") if p != unpriced}
    _models_dev(monkeypatch, {} if unpriced == "both" else prices)
    _add("openrouter", _MODEL)
    _add("gemini", _MODEL)
    run = _ask(_port(state, monkeypatch, _first_refused))
    assert _tried(run) == ["byok-openrouter", "byok-gemini"]
    assert _source(run) == (None, None)
    if unpriced != "both":
        assert _shown(state, run.id) == _UNKNOWN
        assert _json(state)["spend_usd"] is None


_THIRD = "fixture-model-3"


@pytest.mark.parametrize(
    ("models", "says", "priced", "cost", "source"),
    [
        # The refused model has a price that onex ships; the one that answered has not.
        ((_SHIPPED, _MODEL), (404, 200), {_MODEL: 0.4}, "0.0000132", "models.dev"),
        # The other way round, with a far higher price for the refused one.
        (
            (_MODEL, _SHIPPED),
            (404, 200),
            {_MODEL: 9.0},
            "0.00001265",
            "byok_provider_backends",
        ),
        # Nobody prices the refused model, and it used nothing.
        ((_THIRD, _MODEL), (404, 200), {_MODEL: 0.4}, "0.0000132", "models.dev"),
        # Only the refused model has a price: it is not lent to the one that answered.
        ((_SHIPPED, _MODEL), (404, 200), {}, None, None),
        # Refused, then a paid answer without a text, then the one that is used.
        (
            (_THIRD, _SHIPPED, _MODEL),
            (404, 0, 200),
            {_THIRD: 9.0, _MODEL: 0.4},
            "0.00002585",
            "byok_provider_backends + models.dev",
        ),
    ],
    ids=["listed", "shipped", "refused unpriced", "answer unpriced", "two paid"],
)
def test_ac3_the_price_is_that_of_the_model_that_answered(
    models: tuple[str, ...],
    says: tuple[int, ...],
    priced: dict[str, float],
    cost: str | None,
    source: str | None,
    lists: _Lists,
    state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P18: the key's first model is not offered to it (HTTP 404), so the run asks the next
    model of the customer's list on the same key (OMN-28736)."""
    lists.models = list(models)
    _models_dev(monkeypatch, {("glm", model): usd for model, usd in priced.items()})
    _add("glm", *models)
    asked: list[str] = []

    def text(*_: Any) -> tuple[str, Mapping[str, object]]:
        return (_ANSWER if says[len(asked) - 1] else _NO_ANSWER), {}

    port = _port(state, monkeypatch, text)
    answer = transport.post_chat_completion

    def refuse_or_answer(**call: Any) -> Any:
        asked.append(call["payload"]["model"])
        if says[len(asked) - 1] != 404:
            return answer(**call)
        body = {"error": {"code": 404, "message": "The model does not exist"}}
        request = httpx.Request("POST", call["endpoint_url"])
        return httpx.Response(404, request=request, json=body).raise_for_status()

    monkeypatch.setattr(transport, "post_chat_completion", refuse_or_answer)
    run = _ask(port)

    assert tuple(asked) == models
    assert _tried(run) == ["byok-glm-general"] * len(models)
    assert run.row["model_name"] == models[-1]
    assert _source(run)[0] == source
    assert bool(_source(run)[1]) is ("models.dev" in (source or ""))
    if cost is None:
        assert run.row["cost_usd"] is None
    else:
        assert _shown(state, run.id) == _everywhere(cost)


#: What the store says when nothing prices the model that answered.
_OTHER = ("other_model_answered", None)


def _answers_as(monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    """The provider names these models in its answers, call by call, whatever was asked."""
    answer = transport.post_chat_completion
    left = list(names)

    def renamed(**call: Any) -> Any:
        response = answer(**call)
        response.json_body["model"] = left.pop(0)
        return response

    monkeypatch.setattr(transport, "post_chat_completion", renamed)


@pytest.mark.parametrize(
    ("asked", "answered", "same"),
    [
        # P19
        (_MODEL, "other-vendor/fallback-model", False),
        (f"vendor/{_MODEL}", "other-vendor/fallback-model", False),
        (_MODEL, DEFAULT_BASELINE_MODEL, False),  # on the built-in price list
        # P20
        (_MODEL, f"{_MODEL}-20251001", True),
        (_MODEL, f"{_MODEL}-2025-10-01", True),
        (_MODEL, f"{_MODEL}@20251001", True),
        (f"vendor/{_MODEL}", _MODEL, True),
        (_MODEL, f"vendor/{_MODEL}", True),
        (f"vendor/{_MODEL}", f"{_MODEL}-20251001", True),
        (_MODEL, _MODEL.upper(), True),
        # P21
        (f"vendor/{_MODEL}", f"other-vendor/{_MODEL}", False),
        (_MODEL, f"{_MODEL}-mini", False),
        (_MODEL, f"{_MODEL}1", False),
        (_MODEL, f"{_MODEL}-0905", False),
        (_MODEL, f"{_MODEL}-20251399", False),
        (_MODEL, f"{_MODEL}-mini-20251001", False),
        (f"{_MODEL}-20250101", f"{_MODEL}-20251001", False),
        (f"{_MODEL}-20251001", _MODEL, False),
    ],
)
def test_ac3_the_price_of_the_asked_model_counts_only_for_that_model(
    asked: str,
    answered: str,
    same: bool,
    lists: _Lists,
    state: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P19 to P21: the cost is worked out at the asked model's price, so it is shown only
    when the answer names that model. When the names leave a doubt, it is unknown."""
    lists.models = [asked]
    _models_dev(monkeypatch, {("openrouter", asked): 0.4})
    _add("openrouter", asked)
    port = _port(state, monkeypatch, _good)
    _answers_as(monkeypatch, answered)
    run = _ask(port, backend_id=_route("openrouter").backend_id)
    assert run.row["model_name"] == answered
    assert run.row["cost_usd"] == 1.32e-05
    assert _source(run) == (("models.dev", _READ_AT) if same else _OTHER)
    assert _shown(state, run.id) == (_everywhere("0.0000132") if same else _UNKNOWN)


def test_ac3_a_stated_charge_counts_whatever_model_answered(
    lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P22: the charge is the provider's own figure for the model that answered."""
    _models_dev(monkeypatch, {("openrouter", _MODEL): 0.4})
    _add("openrouter", _MODEL)
    port = _port(state, monkeypatch, lambda *_: (_ANSWER, {"cost": 0.5}))
    _answers_as(monkeypatch, "other-vendor/fallback-model")
    run = _ask(port, backend_id=_route("openrouter").backend_id)
    assert _source(run) == ("provider_reported", None)
    assert _shown(state, run.id) == _everywhere("0.5")


@pytest.mark.parametrize("swapped", [0, 1])
def test_ac3_one_call_answered_by_another_model_leaves_the_run_unknown(
    swapped: int, lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P23: two paid calls; the provider changed the model in the first or in the second."""
    _models_dev(monkeypatch, {(p, _MODEL): 0.4 for p in ("openrouter", "gemini")})
    _add("openrouter", _MODEL)
    _add("gemini", _MODEL)
    names = [_MODEL, _MODEL]
    names[swapped] = "other-vendor/fallback-model"
    port = _port(state, monkeypatch, _first_refused)
    _answers_as(monkeypatch, *names)
    run = _ask(port)
    assert _tried(run) == ["byok-openrouter", "byok-gemini"]
    assert run.row["cost_usd"] == 2.64e-05
    assert _source(run) == _OTHER
    assert _shown(state, run.id) == _UNKNOWN


def test_ac3_a_run_with_no_price_anywhere_stays_unknown(
    lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P8."""
    _models_dev(monkeypatch, {})
    _add("opencode", _MODEL)
    run = _run(state, monkeypatch, "opencode")
    assert _source(run) == (None, None)
    assert _shown(state, run.id) == _UNKNOWN
    assert _json(state)["spend_usd"] is None


class _PricedShrink(shrink._Effect):
    """The shrink test's model, each call at a price of models.dev."""

    def __call__(self, request: Any) -> Any:
        return (
            super()
            .__call__(request)
            .model_copy(
                update={
                    "actual_cost_usd": Decimal("0.01"),
                    "price_source": "models.dev",
                    "price_read_at": _READ_AT,
                }
            )
        )


@pytest.mark.parametrize("split", [True, False])
def test_ac3_a_run_settled_by_a_shrink_retry_stays_unknown(
    split: bool, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P9. Without the split the same run escalates and has a source: the control."""
    shrink._arm(monkeypatch, shrink_caps=split)
    monkeypatch.setattr(dispatch, "_is_customer_byok_route", lambda _: True)
    store = state / "records.sqlite"
    asked, receipt = shrink._ask(store, _PricedShrink(good_at_temperature=None))
    (row,) = SqliteDatabaseAdapter(store).query(
        "delegation_events", {"correlation_id": str(asked)}
    )
    kinds = {a.get("attempt_kind") for a in receipt["attempts"]}
    assert ("split_child" in kinds) is split
    assert float(row["cost_usd"]) > 0
    assert row.get("price_source") == (None if split else "models.dev")


# --------------------------------------------------------- what must not count as spend


@pytest.mark.parametrize("case", ["test arm", "flat rate", "free model", "zero"])
def test_ac3_a_cost_that_is_no_price_of_the_provider_does_not_count(
    case: str, lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P15."""
    model = f"{_MODEL}:free" if case == "free model" else _MODEL
    lists.models = [model]
    _models_dev(monkeypatch, {})
    _add("openrouter", model)
    usage: dict[str, object] = {}
    if case == "test arm":
        arms = Mock()
        arms.eval_arm_price_per_1m.return_value = (Decimal("0.4"), Decimal("0.4"))
        monkeypatch.setattr(effect, "load_delegation_routing_overlay", lambda: arms)
    elif case == "flat rate":
        flat = effect._PricedCost(
            Decimal("0.5"),
            Decimal("1"),
            Decimal("0.5"),
            effect.EnumCostBasis.CLOUD_API_COST,
            None,
            None,
        )
        monkeypatch.setattr(effect, "_priced_cost", lambda *_a, **_k: flat)
    else:
        usage = {"cost": 0.5 if case == "free model" else 0}
    run = _run(state, monkeypatch, "openrouter", lambda *_: (_ANSWER, usage))
    assert (float(run.row["cost_usd"] or 0) > 0) is (case != "zero")
    if case in ("test arm", "flat rate"):
        assert _source(run) == (None, None)
    assert _shown(state, run.id) == _UNKNOWN


def test_ac3_a_house_call_with_a_reported_charge_stays_unknown(
    lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P15: the same call, but the route is not a saved key."""
    _models_dev(monkeypatch, {})
    _add("openrouter", _MODEL)
    monkeypatch.setattr(dispatch, "_is_customer_byok_route", lambda _: False)
    run = _run(state, monkeypatch, "openrouter", lambda *_: (_ANSWER, {"cost": 0.5}))
    assert _source(run) == (None, None)
    assert _shown(state, run.id) == _UNKNOWN


# ------------------------------------------------------- runs and stores from before


#: The savings rule of the version before this change. A stored saving is recalculated when
#: the rule's version differs, and this change must not cause that. Whoever changes the
#: version on purpose, so that stores do recalculate, puts the new text here.
_RULE_BEFORE = (
    "2026-12-21: priced by the model that ran (model_name, then delegated_to), spend from a named price only;"
    " a free model or free_local route with a cost of 0 or none and tokens recorded is spend 0; a run on the"
    " customer's own key is priced by its stored metered source (OMN-27474)"
)


def _as_before(state: Path) -> None:
    """The store as the version before this change left it: its views, its savings rule,
    no new column."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            model_local_install_schema, "RUN_SAVINGS_RULE_VERSION", _RULE_BEFORE
        )
        rule_step = model_local_install_schema.run_savings_rule_step()
    with _records(state) as conn:
        recorded = conn.execute(
            "UPDATE omnimarket_sqlite_store_steps SET step = ? "
            "WHERE step LIKE 'omn25863_run_savings_rule_%'",
            (rule_step,),
        )
        assert recorded.rowcount == 1
        views = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'view'"
        ).fetchall()
        for (name,) in views:
            conn.execute(f"DROP VIEW {name}")
        have = {r[1] for r in conn.execute("PRAGMA table_info(delegation_events)")}
        for column in _SOURCE:
            if column in have:
                conn.execute(f"ALTER TABLE delegation_events DROP COLUMN {column}")
        conn.execute(
            "DELETE FROM omnimarket_sqlite_store_steps WHERE step LIKE 'omn26688%'"
        )
        for name, node, step in _VIEWS_BEFORE:
            conn.execute(_view_sql(node, step))
            assert conn.execute(f"SELECT count(*) FROM {name}")
        # The other views are the same in both versions.
        conn.execute(
            "DELETE FROM omnimarket_sqlite_store_steps WHERE step LIKE '%summary%'"
            " OR step LIKE '%quality%' OR step LIKE '%daily%'"
            " OR step LIKE '%routing_quality%'"
        )


_VIEWS_BEFORE = (
    (
        "projection_delegation_savings",
        "node_projection_savings",
        "delegation_savings_view_free_model_zero.sql",
    ),
    (
        "projection_delegation_model_routing",
        "node_projection_delegation",
        "delegation_model_routing_view_v8.sql",
    ),
)


def _view_sql(node: str, name: str) -> str:
    return (
        files(f"omnimarket.nodes.{node}")
        .joinpath("sqlite", name)
        .read_text(encoding="utf-8")
    )


def _figures(state: Path, ids: list[str]) -> list[tuple[Any, ...]]:
    marks = ", ".join("?" for _ in ids)
    spend = {
        r.correlation_id: r.spend_usd
        for r in read_metering_records(db_path=state / "records.sqlite")
    }
    with _records(state) as conn:
        rows = conn.execute(
            "SELECT correlation_id, cost_usd, modelled_savings_usd, "
            "savings_baseline_model, savings_pricing_manifest_version, "
            f"savings_measurement FROM delegation_events WHERE correlation_id IN ({marks})"
            " ORDER BY correlation_id",
            ids,
        ).fetchall()
        (sessions,) = conn.execute(
            "SELECT sessions FROM projection_delegation_savings"
        ).fetchone()
    served = {s["session_id"]: s for s in json.loads(sessions)}
    return [(*tuple(row), spend[row[0]], served[row[0]]) for row in rows]


def _recalculate(state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """What the store does by itself when a new price list came with an update."""
    lines = model_local_install_schema._manifest_price_lines()
    monkeypatch.setattr(
        model_local_install_schema,
        "run_savings_rule_step",
        lambda: "omn25863_run_savings_rule_of_a_new_price_list",
    )
    assert lines
    SqliteDatabaseAdapter(state / "records.sqlite").query("delegation_events", {})


def test_ac3_runs_from_before_keep_every_figure(
    lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P10: one run whose model has a built-in price and one whose model has none, each
    with a saving stated against another baseline than today's."""
    listed = DEFAULT_BASELINE_MODEL
    lists.models = [_MODEL, listed]
    _models_dev(monkeypatch, {("openrouter", m): 0.4 for m in lists.models})
    _add("openrouter", _MODEL)
    old = [_run(state, monkeypatch, "openrouter").id for _ in range(2)]
    _as_before(state)
    with _records(state) as conn:
        conn.execute(
            "UPDATE delegation_events SET model_name = ?, delegated_to = ?, "
            "modelled_savings_usd = '0.777', savings_measurement = 'measured', "
            "savings_baseline_model = 'an-earlier-one' WHERE correlation_id = ?",
            (listed, listed, old[0]),
        )
        conn.execute(
            "UPDATE delegation_events SET modelled_savings_usd = NULL, "
            "savings_measurement = 'unknown_spend', "
            "savings_baseline_model = 'an-earlier-one' WHERE correlation_id = ?",
            (old[1],),
        )
    before = _figures(state, old)
    spends = {row[0]: row[-2] for row in before}
    assert spends == {old[0]: Decimal("0.0000132"), old[1]: None}

    SqliteDatabaseAdapter(state / "records.sqlite").query("delegation_events", {})
    assert _figures(state, old) == before, "the update changed a run from before"
    _run(state, monkeypatch, "openrouter")
    assert _figures(state, old) == before, "the next delegation changed one"

    _recalculate(state, monkeypatch)
    after = {row[0]: row for row in _figures(state, old)}
    # 11 tokens in and 22 out at 2 and 10 US dollars per 1M, less what the run cost.
    assert after[old[0]][1:4] == (1.32e-05, "0.0002288", listed)
    assert after[old[1]][1:3] == (1.32e-05, None)
    assert (after[old[1]][5], after[old[1]][6]) == ("unknown_spend", None)


@pytest.mark.parametrize("writable", [True, False])
def test_ac3_a_store_from_before_is_still_read(
    writable: bool, lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P16."""
    _models_dev(monkeypatch, {("openrouter", _MODEL): 0.4})
    _add("openrouter", _MODEL)
    run = _run(state, monkeypatch, "openrouter")
    _as_before(state)
    store = state / "records.sqlite"
    if not writable:
        store.chmod(0o444)
        state.chmod(0o555)
    try:
        (record,) = read_metering_records(db_path=store)
        assert (record.tokens_in, record.spend_usd) == (11, None)
        (row,) = SqliteDatabaseAdapter(store).query(
            "delegation_events", {"correlation_id": run.id}
        )
        assert row["cost_usd"] == 1.32e-05
        for view, *_ in _VIEWS_BEFORE:
            assert SqliteDatabaseAdapter(store).query(view, {})
    finally:
        state.chmod(0o755)
        store.chmod(0o644)


def test_ac3_a_store_of_the_first_price_change_gets_the_new_views(
    lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P24: such a store has the columns and the two steps of omnimarket#9725."""
    lists.models = [_MODEL]
    _models_dev(monkeypatch, {("openrouter", _MODEL): 0.4})
    _add("openrouter", _MODEL)
    old = _run(state, monkeypatch, "openrouter")
    with _records(state) as conn:
        for name, node, sql in (
            (*_VIEWS_BEFORE[0][:2], "delegation_savings_view_recorded_price.sql"),
            (*_VIEWS_BEFORE[1][:2], "delegation_model_routing_view_v9.sql"),
        ):
            conn.execute(f"DROP VIEW {name}")
            conn.execute(_view_sql(node, sql))
        gone = conn.execute(
            "DELETE FROM omnimarket_sqlite_store_steps "
            "WHERE step LIKE 'omn26688%other_model_answered'"
        )
        assert gone.rowcount == 2
    before = _shown(state, old.id)
    assert before == _everywhere("0.0000132")

    SqliteDatabaseAdapter(state / "records.sqlite").query("delegation_events", {})
    assert _shown(state, old.id) == before
    with _records(state) as conn:
        conn.execute(
            "UPDATE delegation_events SET price_source = ?, model_name = ?",
            (_OTHER[0], DEFAULT_BASELINE_MODEL),
        )
    shown = _shown(state, old.id)
    assert (shown.metering, shown.savings, shown.routing) == (None,) * 3


def test_ac3_a_store_with_the_oldest_claims_table_still_opens(
    lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P16: its update renames that table, and SQLite refuses a rename while a view names a
    column that is not there yet."""
    _models_dev(monkeypatch, {("openrouter", _MODEL): 0.4})
    _add("openrouter", _MODEL)
    old = _run(state, monkeypatch, "openrouter")
    _as_before(state)
    with _records(state) as conn:
        conn.execute("DROP TABLE delegate_skill_command_claims")
        conn.execute(
            "CREATE TABLE delegate_skill_command_claims "
            "(correlation_id TEXT PRIMARY KEY, tenant_id TEXT, claimed_at TEXT, "
            "terminal_json TEXT)"
        )
        gone = conn.execute(
            "DELETE FROM omnimarket_sqlite_store_steps "
            "WHERE step = 'omn21349_claims_delivery_id_shape'"
        )
        assert gone.rowcount == 1
    run = _run(state, monkeypatch, "openrouter")
    assert _source(run) == ("models.dev", _READ_AT)
    spends = {
        r.correlation_id: r.spend_usd
        for r in read_metering_records(db_path=state / "records.sqlite")
    }
    assert spends == {old.id: None, run.id: Decimal("0.0000132")}


# ------------------------------------------------------------------------- written again


def _write_again(
    state: Path, run: _Run, cost: float | None, **metrics: float
) -> dict[str, Any]:
    """The run's own terminal once more, by a writer that knows no source."""
    terminal = ModelDelegateSkillTerminalProjection.from_payload(
        {
            "status": "completed",
            "correlation_id": run.id,
            "task_type": "research",
            "tenant_id": run.row["tenant_id"],
            "delegated_to": run.row["delegated_to"],
            "model_name": run.row["model_name"],
            "response": _ANSWER,
            "metrics": {
                "input_tokens": 11,
                "output_tokens": 22,
                "total_tokens": 33,
                "latency_ms": 1,
                "cost_usd": cost or 0.0,
                **metrics,
            },
        }
    )
    store = SqliteDatabaseAdapter(state / "records.sqlite")
    HandlerProjectionDelegation(
        publisher=dispatch._LocalEvidenceNoRepublishPublisher()
    ).project_delegate_skill_terminal(terminal, store)
    (row,) = store.query("delegation_events", {"correlation_id": run.id})
    return dict(row)


@pytest.mark.parametrize(
    "again", ["recalculated", "same cost", "no cost", "other cost"]
)
def test_ac3_a_source_stays_with_the_cost_it_priced(
    again: str, lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P11."""
    _models_dev(monkeypatch, {("openrouter", _MODEL): 0.4})
    _add("openrouter", _MODEL)
    run = _run(state, monkeypatch, "openrouter")
    assert _source(run) == ("models.dev", _READ_AT)
    if again == "recalculated":
        _recalculate(state, monkeypatch)
    else:
        costs = {"same cost": 1.32e-05, "no cost": None, "other cost": 0.7}
        row = _write_again(state, run, costs[again])
        assert row["cost_usd"] == (0.7 if again == "other cost" else 1.32e-05)
        kept = (None, None) if again == "other cost" else ("models.dev", _READ_AT)
        assert (row["price_source"], row["price_read_at"]) == kept
    expected = _UNKNOWN if again == "other cost" else _everywhere("0.0000132")
    assert _shown(state, run.id) == expected


# --------------------------------------------------------------- the platform's record


def test_ac3_the_platform_gets_what_it_got_before(
    lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P12: the record that goes on the bus, and the two lists both writers share."""
    _models_dev(monkeypatch, {("openrouter", _MODEL): 0.4})
    _add("openrouter", _MODEL)
    port = _port(state, monkeypatch, _good)
    sent: list[Any] = []
    monkeypatch.setattr(port, "_publish_terminal", lambda p, **_: sent.append(dict(p)))
    _ask(port, backend_id=_route("openrouter").backend_id)
    (payload,) = sent
    text = json.dumps(payload, default=str)
    assert "models.dev" not in text
    assert not [name for name in _SOURCE if name in text]
    assert RUN_SAVINGS_INPUT_COLUMNS == (
        "tenant_id",
        "created_at",
        "timestamp",
        "task_type",
        "delegated_to",
        "model_name",
        "tokens_input",
        "tokens_output",
        "cost_usd",
        "terminal_failure_cause",
        "routed_model",
        "cost_tier_name",
        "cost_tier_type",
        "cost_measurement_source",
    )
    assert METERING_SHARED_STORE_COLUMNS == (
        "terminal_failure_cause",
        "cost_tier_name",
        "cost_measurement_source",
        "cost_tier_type",
    )
    assert not set(_SOURCE) & set(METERING_COLUMNS)


def test_ac3_a_store_that_is_not_the_local_file_gets_no_new_column(
    lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P13: an overlay can point the local dispatch at a shared store."""

    asked: list[str] = []

    class _Shared(InmemoryDatabaseAdapter):
        def upsert_returning(self, *args: Any, **more: Any) -> Any:
            asked.extend((*args[2], *more.get("input_columns", ())))
            return super().upsert_returning(*args, **more)

    _models_dev(monkeypatch, {("openrouter", _MODEL): 0.4})
    _add("openrouter", _MODEL)
    run = _ask(
        _port(state, monkeypatch, _good, evidence_db=_Shared()),
        backend_id=_route("openrouter").backend_id,
        tenant_id="omninode",
    )
    assert {"cost_usd", "cost_tier_name"} <= set(asked)
    assert not set(_SOURCE) & {*asked, *run.row}


def test_ac3_metering_reads_a_recorded_price_and_asks_nobody(
    lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P14: a list asked once per run made reading 100 times slower."""
    _models_dev(monkeypatch, {("openrouter", _MODEL): 0.4})
    _add("openrouter", _MODEL)
    _run(state, monkeypatch, "openrouter")
    with _records(state) as conn:
        # A row that names its key's route here too, the one name the reader looks up.
        conn.execute("UPDATE delegation_events SET delegated_to = 'byok-openrouter'")
    asked: list[object] = []

    def refuse(*args: Any, **_: Any) -> Any:
        asked.append(args)

    monkeypatch.setattr(byok_provider_backends, "byok_model_price_with_source", refuse)
    monkeypatch.setattr(model_catalog, "models_dev_price_with_read_time", refuse)
    monkeypatch.setattr(model_catalog, "pricing_models_dev_index", refuse)
    (record,) = read_metering_records(db_path=state / "records.sqlite")
    assert (record.tokens_out, record.spend_usd) == (22, Decimal("0.0000132"))
    assert _json(state)["runs_total"] == 1
    assert asked == []


def test_ac3_the_version_before_still_reads_the_store(
    lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P17: after a rollback the run is unknown again, and nothing fails or is lost."""
    _models_dev(monkeypatch, {("openrouter", _MODEL): 0.4})
    _add("openrouter", _MODEL)
    run = _run(state, monkeypatch, "openrouter")
    assert _source(run) == ("models.dev", _READ_AT)
    before = {k: v for k, v in run.row.items() if k not in _SOURCE}
    assert priced_spend(run.row) == Decimal("0.0000132")
    assert priced_spend({**before, "backend_id": None}) is None
    with _records(state) as conn:
        for name, node, sql in _VIEWS_BEFORE:
            conn.execute(f"DROP VIEW {name}")
            conn.execute(_view_sql(node, sql))
    shown = _shown(state, run.id)
    assert (shown.savings, shown.routing) == (None, None)
    with _records(state) as conn:
        kept = conn.execute(
            "SELECT cost_usd, price_source FROM delegation_events"
        ).fetchone()
    assert tuple(kept) == (1.32e-05, "models.dev")
    assert UUID(run.id)
