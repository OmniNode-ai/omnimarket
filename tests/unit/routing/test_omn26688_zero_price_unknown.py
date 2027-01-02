# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A Reflection AI price that nobody states is unknown, and not $0 (OMN-26688 AC17).

Reflection AI publishes no price. models.dev lists its model at zero, which onex read as
free. ``_BEAM_ENTRY`` is that entry as models.dev served it on 2026-12-30, without the
parts that no price or size is read from. The shipped price list is used as it is.

Failure modes, listed before the tests. "Guard" passes on the code before the change too:
  Z1  a run on this computer is stored or shown at $0, or counts a saving: with the kept
      copy of models.dev, and with the shipped price list
  Z2  the cloud record stores $0 as a measured cost
  Z3  the model's row in the TUI, or its details, show $0.00
  Z4  a zero on one side only is read as a price, so a run counts a part of its cost
  Z5  guard: a price above zero no longer counts
  Z6  guard: a charge that the provider reports no longer counts
  Z7  guard: a zero that the provider's own list states becomes unknown
  Z8  guard: a model that is free at another provider becomes unknown
  Z9  guard: the sizes from models.dev are lost together with the price
  Z10 guard: the mark of Reflection AI also stands on another provider, whose free
      models then become unknown
  Z11 the cloud record of a run without a price, at any provider, stores the whole
      comparison price as a saving; guard: a run with a price keeps its saving
  Z12 guard: a saving that an earlier event stored comes back into the cloud record
      when a later event says that the cost is unknown
"""

from __future__ import annotations

import json
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from omnimarket.cli.cli_metering import metering_command
from omnimarket.cli.cli_secret import models_group
from omnimarket.events.llm_delegation_call import ModelLlmDelegationCallRequest
from omnimarket.handlers import model_catalog
from omnimarket.handlers.routing.byok_model_listing import list_byok_models
from omnimarket.handlers.routing.byok_provider_backends import (
    resolve_byok_provider_backend,
)
from omnimarket.local_deployment import tenant_identity
from omnimarket.models.priced_spend import priced_spend
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    _attempt_records,
    _cost_measured,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
    port_local_delegation_dispatch as dispatch,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_llm_delegation_call as effect,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import transport
from omnimarket.nodes.node_onex_setup_effect.cli_model_table import (
    price_pair,
    price_text,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    TABLE,
    HandlerProjectionDelegation,
    ModelTaskDelegatedEvent,
    _canonical_result_to_task_delegated_payload,
    _unpriced_cost_as_null,
)
from omnimarket.pricing import build_premium_counterfactual
from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter
from omnimarket.projection.tenant_registry_resolution import (
    TENANT_REGISTRY_MIRROR_TABLE,
)
from tests.unit.nodes.node_projection_delegation.test_cloud_dev_byok_terminal_spend_fold_omn27585 import (
    _fold,
    _stored_row,
    _terminal,
)
from tests.unit.routing.test_omn26688_ten_providers import (
    KEYED,
    _delegate,
    _Lists,
    _route,
    lists,
    state,
)

__all__ = ["lists", "state"]  # fixtures, used by name below

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_BEAM = "Beam-1.0-501B-A23B"
_BEAM_ENTRY: dict[str, Any] = {
    "id": _BEAM,
    "name": "Beam 1.0 501B A23B",
    "limit": {"context": 1048576, "output": 131072},
    "cost": {"input": 0, "output": 0, "cache_read": 0},
}
_SHIPPED_LIST = (
    Path(model_catalog.__file__).parents[1]
    / "data/model_prices/model_price_list.v1.json"
)
#: The first model that the shipped list states as free at OpenRouter.
_FREE = min(
    model
    for model, price in json.loads(_SHIPPED_LIST.read_text(encoding="utf-8"))[
        "providers"
    ]["openrouter"].items()
    if price == [0, 0]
)

#: The suite empties the price index for every test; this is the one that a session reads.
_PRODUCTION_PRICING_INDEX = model_catalog.pricing_models_dev_index

Keep = Callable[..., None]


def _models_dev_id(provider: str) -> str:
    return str(model_catalog.models_dev_provider_id(provider) or "")


#: Every provider with a key, except Reflection AI, that models.dev lists.
_OTHERS = tuple(
    one.stored
    for one in KEYED
    if one.stored != "reflection" and _models_dev_id(one.stored)
)


@pytest.fixture
def keep(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Keep:
    """An ONEX home of its own, with the production price read. Called, it keeps a copy
    of models.dev there that states ``cost`` for Beam. Not called, the shipped list holds."""
    monkeypatch.setattr(model_catalog, "_onex_home", lambda: tmp_path)
    monkeypatch.setattr(
        model_catalog, "pricing_models_dev_index", _PRODUCTION_PRICING_INDEX
    )

    def write(**cost: float) -> None:
        beam = {**_BEAM_ENTRY, "cost": {**_BEAM_ENTRY["cost"], **cost}}
        free = {"id": _FREE, "cost": {"input": 0, "output": 0}}
        name = str(model_catalog.catalog_config()["models_dev"]["cache_file"])
        copy = tmp_path / name
        copy.parent.mkdir(exist_ok=True)
        copy.write_text(
            json.dumps(
                {
                    "reflection": {"models": {_BEAM: beam}},
                    **{
                        _models_dev_id(one): {"models": {_FREE: free}}
                        for one in _OTHERS
                    },
                }
            ),
            encoding="utf-8",
        )

    return write


@pytest.fixture(params=["kept copy", "shipped list"])
def source(request: pytest.FixtureRequest, keep: Keep) -> str:
    if request.param == "kept copy":
        keep()
    index = model_catalog.pricing_models_dev_index()
    # The control: this source does state a zero, so an unknown below is our reading of it.
    assert ("reflection", _BEAM) in index.models
    return str(request.param)


def _run(
    provider: str, model: str, lists: _Lists, state: Path, monkeypatch: Any
) -> tuple[dict[str, Any], bool | None]:
    """One real local dispatch of 11 tokens in and 22 out: its row, read back from the
    store, and whether its answer says that the cost was measured."""
    monkeypatch.setattr(
        tenant_identity, "default_evidence_db_path", lambda: state / "records.sqlite"
    )
    tenant_identity.reset_local_tenant_identity_cache()
    answers: list[dict[str, Any]] = []
    real = dispatch.LocalDelegationDispatchPort.dispatch

    async def seen(self: Any, **asked: Any) -> dict[str, Any]:
        answers.append(await real(self, **asked))
        return answers[-1]

    monkeypatch.setattr(dispatch.LocalDelegationDispatchPort, "dispatch", seen)
    lists.models = [model]
    (one,) = [p for p in KEYED if p.stored == provider]
    done = CliRunner().invoke(
        models_group, ["add", one.typed, "--model", model], input=f"{one.key}\n"
    )
    assert done.exit_code == 0, done.output
    sent = _delegate(_route(provider).backend_id, state, monkeypatch, tenant_id=None)
    tenant_identity.reset_local_tenant_identity_cache()
    return sent.row, _cost_measured(_attempt_records(answers[0]))


def _metering(state: Path) -> dict[str, Any]:
    done = CliRunner().invoke(
        metering_command, ["--db", str(state / "records.sqlite"), "--json"]
    )
    assert done.exit_code == 0, (done.output, done.exception)
    return dict(json.loads(done.stdout))


def _row_in_the_tui(provider: str, listed: dict[str, Any]) -> Any:
    """The model's row as the TUI builds it: the provider's list first, then models.dev."""
    listing = list_byok_models(provider, "unused", get=lambda **_: {"data": [listed]})
    return model_catalog.listed_catalog_entry(
        provider,
        listing.models[0],
        model_catalog.pricing_models_dev_index(),
        provider_label=provider,
    )


def test_ac17_a_local_run_has_no_cost_and_no_saving(
    source: str, lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Z1."""
    row, measured = _run("reflection", _BEAM, lists, state, monkeypatch)

    assert (row["model_name"], row["tokens_input"]) == (_BEAM, 11)
    assert row["cost_usd"] is None, "an unknown price is stored as a number"
    assert priced_spend(row) is None
    assert (row["modelled_savings_usd"], row["savings_measurement"]) == (
        None,
        "unknown_spend",
    )
    # The result in the TUI draws a cost, and a saving, only when this is not False.
    assert measured is False
    shown = _metering(state)
    assert (shown["runs_measured"], shown["runs_unknown_spend"]) == (0, 1)
    assert shown["spend_usd"] is None
    assert not shown["savings_usd"]


def _cloud_terminal(
    provider: str = "reflection", model: str = _BEAM
) -> dict[str, object]:
    """A completed terminal on a customer's key."""
    terminal = _terminal(model=model, prompt=219, completion=5)
    backend = resolve_byok_provider_backend(provider)
    assert backend is not None
    terminal.update(
        endpoint_url=backend.endpoint_url,
        route=backend.backend_id,
        provider=backend.provider,
    )
    history = terminal["escalation_history"]
    assert isinstance(history, list)
    history[0]["backend_ref"] = backend.backend_id
    return terminal


def _cloud_row() -> dict[str, object]:
    """That terminal's row, as the cloud stores it."""
    return _unpriced_cost_as_null(_stored_row(_cloud_terminal()))


def _with_a_comparison(provider: str, model: str) -> ModelTaskDelegatedEvent:
    """The ``task-delegated`` event of a run, which carries the price of the premium
    model that the saving is counted against."""
    fields: dict[str, Any] = {
        **_canonical_result_to_task_delegated_payload(_cloud_terminal(provider, model)),
        "premium_counterfactual": build_premium_counterfactual(
            prompt_tokens=219, completion_tokens=5
        ),
    }
    event = ModelTaskDelegatedEvent(**fields)
    assert event.premium_counterfactual is not None
    assert event.premium_counterfactual.counterfactual_cost_usd > 0
    return event


def _written_with_a_comparison(
    monkeypatch: pytest.MonkeyPatch, provider: str, model: str
) -> dict[str, object]:
    """The row that the real writer stores for that event."""
    event = _with_a_comparison(provider, model)
    handler, db = HandlerProjectionDelegation(), InmemoryDatabaseAdapter()
    db.tables[TENANT_REGISTRY_MIRROR_TABLE] = [
        {"tenant_slug": "acme", "tenant_uuid": event.tenant_id}
    ]
    monkeypatch.setattr(handler, "_publish_row_snapshot", lambda _written: None)
    handler.project(event, db)
    (row,) = db.query(TABLE)
    return row


@pytest.mark.parametrize(
    ("provider", "model"),
    [("reflection", _BEAM), ("openrouter", "example-vendor/unlisted-model")],
)
def test_ac17_the_cloud_record_of_an_unpriced_run_has_no_saving(
    source: str, monkeypatch: pytest.MonkeyPatch, provider: str, model: str
) -> None:
    """Z11."""
    row = _written_with_a_comparison(monkeypatch, provider, model)
    assert (row["model_name"], row["cost_usd"]) == (model, None)
    assert row["cost_savings_usd"] == 0, "a saving is counted against an unknown cost"
    assert row["premium_counterfactual"], "the comparison itself is no longer stored"


def test_ac17_the_cloud_record_of_a_priced_run_keeps_its_saving(
    keep: Keep, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Z11, the guard."""
    keep(input=0.4, output=0.4)
    row = _written_with_a_comparison(monkeypatch, "reflection", _BEAM)
    assert row["cost_usd"] == pytest.approx(224 * 0.4 / 1_000_000)
    assert float(str(row["cost_savings_usd"])) > 0


def test_ac17_the_cloud_record_has_no_cost(source: str) -> None:
    """Z2."""
    row = _cloud_row()
    assert row["cost_usd"] is None, "an unknown price is stored as a number"
    assert row["cost_measurement_source"] == "no_cost_model"
    summary = _fold([row])
    assert (summary.runs_measured, summary.runs_unknown_spend) == (0, 1)
    assert summary.spend_usd is None


def test_ac17_the_model_row_shows_an_unknown_price(source: str) -> None:
    """Z3, Z9."""
    entry = _row_in_the_tui("reflection", {"id": _BEAM})
    assert entry.input_usd_per_million is None
    assert entry.output_usd_per_million is None
    assert entry.cache_read_usd_per_million is None
    assert "price" not in entry.sources
    assert "$" not in price_pair(entry) + price_text(entry)
    if source == "kept copy":
        assert (entry.context_tokens, entry.max_output_tokens) == (1048576, 131072)


@pytest.mark.parametrize("side", ["input", "output"])
def test_ac17_a_zero_on_one_side_is_no_price(keep: Keep, side: str) -> None:
    """Z4: the other side is stated, and the run still has no whole price."""
    keep(**{side: 5})
    assert model_catalog.models_dev_price_per_1m("reflection", _BEAM) is None
    assert _cloud_row()["cost_usd"] is None
    entry = model_catalog.runtime_catalog_entry("reflection", _BEAM)
    stated = {
        "input": entry.input_usd_per_million,
        "output": entry.output_usd_per_million,
    }
    assert stated == {"input": None, "output": None, side: Decimal(5)}


def test_ac17_a_price_above_zero_counts(
    keep: Keep, lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Z5, on both paths and in the row."""
    keep(input=0.4, output=0.4)
    assert _cloud_row()["cost_usd"] == pytest.approx(224 * 0.4 / 1_000_000)
    assert price_pair(_row_in_the_tui("reflection", {"id": _BEAM})) == "$0.40 / $0.40"
    row, measured = _run("reflection", _BEAM, lists, state, monkeypatch)
    assert measured is True
    assert Decimal(str(row["cost_usd"])) == Decimal("0.0000132")


def test_ac17_a_reported_charge_counts(
    source: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Z6."""
    monkeypatch.setattr(effect, "_is_endpoint_healthy", lambda *_a, **_k: True)
    monkeypatch.setattr(effect, "_get_served_model_ids", lambda *_a, **_k: None)
    monkeypatch.setattr(
        transport,
        "post_chat_completion",
        lambda **_: transport.ModelTransportResponse(
            status_code=200,
            latency_ms=1,
            json_body={
                "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 22, "cost": 0.5},
            },
        ),
    )
    result = effect.HandlerLlmDelegationCall()(
        ModelLlmDelegationCallRequest(
            request_id="req",
            correlation_id="corr",
            causation_id="caus",
            model_id=_BEAM,
            endpoint_ref="http://localhost:8000",
            prompt="Explain a hash map.",
            prompt_hash="hash",
            task_type="document",
            model_tier="cheap_cloud",
            provider="byok-reflection",
            timeout_seconds=60.0,
        )
    )
    assert result.success
    assert result.actual_cost_usd == Decimal("0.5")


def test_ac17_a_zero_in_the_providers_own_list_stays_a_price(source: str) -> None:
    """Z7: then Reflection AI itself says that the model is free."""
    own = {"id": _BEAM, "pricing": {"prompt": "0", "completion": "0"}}
    assert price_pair(_row_in_the_tui("reflection", own)) == "$0.00 / $0.00"


def test_ac17_a_model_that_is_free_elsewhere_stays_free(source: str) -> None:
    """Z8."""
    assert model_catalog.models_dev_price_per_1m("openrouter", _FREE) == (
        Decimal(0),
        Decimal(0),
    )
    assert price_pair(_row_in_the_tui("openrouter", {"id": _FREE})) == "$0.00 / $0.00"


@pytest.mark.parametrize("provider", _OTHERS)
def test_ac17_a_zero_at_every_other_provider_is_a_price(
    keep: Keep, provider: str
) -> None:
    """Z10."""
    keep()
    assert model_catalog.models_dev_price_per_1m(provider, _FREE) == (
        Decimal(0),
        Decimal(0),
    )


def test_ac17_a_stored_saving_does_not_come_back(
    source: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Z12: the record was written before this change, then an event arrives again."""
    handler, db = HandlerProjectionDelegation(), InmemoryDatabaseAdapter()
    event = _with_a_comparison("reflection", _BEAM)
    db.tables[TENANT_REGISTRY_MIRROR_TABLE] = [
        {"tenant_slug": "acme", "tenant_uuid": event.tenant_id}
    ]
    monkeypatch.setattr(handler, "_publish_row_snapshot", lambda _written: None)
    handler.project(event, db)
    (stored,) = db.tables[TABLE]
    stored["cost_savings_usd"] = 0.5
    handler.project(event, db)
    (row,) = db.query(TABLE)
    assert (row["cost_usd"], row["cost_savings_usd"]) == (None, 0)
