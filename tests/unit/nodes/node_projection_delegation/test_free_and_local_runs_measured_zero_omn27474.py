# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27474 AC2: a run on a route declared free or local is measured at $0.

Operator rulings 2026-12-17: "yes free = $0" and "yes local models also $0". They
replace the 2026-12-05 rule that a model off the price list stays "Not measured".
Jonah limited them on 2026-12-18: only a route the routing settings declare free
or local counts as a measured $0; a paid route with no stored cost, including a
":free" model id on the customer's tenant_overlay route, stays "Not measured", so
a missing cost never reads as free.

AC38 (operator ruling 2026-12-24): a model id ending ``:free`` with a stored cost
of exactly 0 and tokens recorded is a measured $0 on any route, the customer's
tenant_overlay route included. A ``:free`` id with no stored cost still stays
"Not measured".

Measured 2026-12-17: on dev.dash.omninode.ai all 19 runs of the test tenant used
free OpenRouter models and the metering summary read 0 of 19 measured; the local
store read 16 of 1,703 runs measured and 1,643 unknown spend, every run on the
``local`` route (Qwen4-35B-A3B on our own GPUs). ``priced_spend`` named a price
source only from the pricing manifest, a BYOK backend or the overlay ``metered``
source, so a zero cost on a ``:free`` model or a ``free_local`` route was never
spend, although ``historical_unpriced_zero`` beside it already reads both as free.

Failure modes this file is written against:

* a customer-key run on the route the routing settings declare free
  (``cheap_frontier``) with tokens and a zero cost folds as unknown spend;
* a ``:free`` model id with no stored cost on a route not declared free folds
  as measured $0;
* (AC38) a ``:free`` model id with a stored cost of exactly 0 and tokens on the
  customer's tenant_overlay route, with or without the recorded tier type
  ``metered`` (dev run 2026-12-24), folds as unknown spend;
* a paid model's stored zero on the customer's route becomes measured $0;
* a ``:free`` model id with a stored zero and no tokens is priced at $0;
* (review 2026-12-25) a positive cost on a ``:free`` model id is taken as spend
  where the projection recorded the customer's key with a ``metered`` source;
* (review 2026-12-25) a model the pricing manifest prices above zero turns its
  stored zero on the customer's route into measured $0;
* (review 2026-12-25) a ``:free`` model id with no tokens is priced at $0 when
  the pricing manifest lists it at $0;
* a run on the ``local`` route with a zero or missing cost folds as unknown spend
  (the local bug), including because the local SQLite read never selects the
  route columns;
* a positive stored cost on a free model or route is taken as spend;
* a paid model off the price list becomes measured $0;
* a failed run with no tokens counts as measured, unless it ended
  ``returned_to_caller`` (AC60);
* a measured free run carries no saving against the baseline;
* (AC60) the saving of a completed run is above zero, but is not its tokens at
  the baseline price;
* (AC60) a failed local run with tokens folds as unknown spend, or is given a
  saving;
* (AC60) a ``returned_to_caller`` run with no tokens or with estimated usage
  folds as unknown tokens.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from omnibase_core.enums.enum_credential_source import EnumCredentialSource
from omnibase_core.models.delegation.wire.model_delegation_result import (
    ModelDelegationResult,
)

import omnimarket.models.priced_spend as priced_spend_module
from omnimarket import pricing
from omnimarket.models.priced_spend import priced_spend
from omnimarket.nodes.node_metering_summary_compute.handlers.handler_metering_summary import (
    HandlerMeteringSummary,
)
from omnimarket.nodes.node_metering_summary_compute.models.model_metering_record_row import (
    METERING_USAGE_COLUMN,
    metering_record_from_row,
)
from omnimarket.nodes.node_metering_summary_compute.models.model_metering_summary import (
    ModelCounterfactualBaseline,
    ModelMeteringRecord,
    ModelMeteringSummary,
    ModelMeteringSummaryRequest,
    ModelMeteringWindow,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    ModelTaskDelegatedEvent,
    _canonical_result_to_task_delegated_payload,
    _measure_actual_cost,
)
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter
from omnimarket.projection.sqlite_metering_reader import read_metering_records

pytestmark = pytest.mark.unit

OPENROUTER = "https://openrouter.ai/api/v1/chat/completions"
CREATED = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
FREE_MODEL = "vendor/neutral-model:free"


def _manifest_paid_model() -> str:
    """A model the real pricing manifest prices above zero, read from it so the test names no model."""
    table = pricing._load_table()
    return next(
        name
        for name, entry in sorted(table.models.items())
        if entry.input_cost_per_1k > 0 and entry.output_cost_per_1k > 0
    )


LOCAL_MODEL = "vendor/local-model"
#: A cloud baseline at $2.00 in / $10.00 out per million, as the dev baseline read 2026-12-17.
BASELINE = ModelCounterfactualBaseline(
    model="vendor/baseline-model",
    price_in_per_1k=Decimal("0.002"),
    price_out_per_1k=Decimal("0.010"),
    as_of="2026-12-17",
    pricing_manifest_version="1.0.0",
    source="pricing_manifest",
)


def _free_terminal(
    prompt: int, completion: int, tier: str = "tenant_overlay"
) -> dict[str, object]:
    """One completed customer-key run on a free OpenRouter model; dev stored them on tenant_overlay."""
    result = ModelDelegationResult(
        correlation_id=uuid4(),
        task_type="summarization",
        model_used=FREE_MODEL,
        endpoint_url=OPENROUTER,
        route="byok-openrouter",
        provider="openrouter",
        credential_source=EnumCredentialSource.CUSTOMER_KEY,
        content="answer",
        quality_passed=True,
        quality_score=1.0,
        latency_ms=15636,
        prompt_tokens=prompt,
        completion_tokens=completion,
        total_tokens=prompt + completion,
        fallback_to_claude=False,
        cumulative_attempt_cost=0.0,
        final_attempt_cost=0.0,
        cost_tier_name=tier,
        tenant_id=str(UUID("b5143306-28e4-4e8d-a8c2-f4a25b9cd23b")),
        escalation_history=(
            {
                "tier_name": tier,
                "model_used": FREE_MODEL,
                "prompt_tokens": prompt,
                "completion_tokens": completion,
                "cost_usd": 0.0,
                "backend_ref": "byok-openrouter",
                "acceptance_decision": "accept",
            },
        ),
    )
    return result.model_dump(mode="json")


def _stored_cloud_row(terminal: dict[str, object]) -> dict[str, object]:
    """The columns the shared (Postgres) metering read takes, as the projection stores them."""
    event = ModelTaskDelegatedEvent(
        **_canonical_result_to_task_delegated_payload(terminal)
    )
    measurement = _measure_actual_cost(event)
    return {
        "correlation_id": event.correlation_id,
        "created_at": CREATED,
        "delegated_to": event.delegated_to,
        "model_name": event.model_name,
        "task_type": event.task_type,
        "tokens_input": event.tokens_input,
        "tokens_output": event.tokens_output,
        "cost_usd": measurement.cost_usd,
        "cost_savings_usd": measurement.cost_savings_usd,
        "cost_tier_name": measurement.cost_tier_name,
        "cost_measurement_source": measurement.cost_measurement_source,
        METERING_USAGE_COLUMN: "measured",
    }


def _local_row(
    *,
    cost: float | None,
    tokens: tuple[int, int] = (1200, 300),
    model: str = LOCAL_MODEL,
    tier: str = "local",
    cause: str | None = None,
) -> dict[str, object]:
    """One row as the local store holds it (read 2026-12-17: tier ``local``, no tier type)."""
    return {
        "correlation_id": str(uuid4()),
        "created_at": CREATED.isoformat(),
        "delegated_to": model,
        "model_name": model,
        "task_type": "research",
        "tokens_input": tokens[0],
        "tokens_output": tokens[1],
        "cost_usd": cost,
        "cost_savings_usd": 0.0,
        "cost_tier_name": tier,
        "cost_tier_type": None,
        "terminal_failure_cause": cause,
    }


def _fold(records: list[ModelMeteringRecord]) -> ModelMeteringSummary:
    return HandlerMeteringSummary().handle(
        ModelMeteringSummaryRequest(
            window=ModelMeteringWindow(
                label="all", start=None, end=datetime(2026, 12, 18, tzinfo=UTC)
            ),
            records=tuple(records),
            baseline=BASELINE,
        )
    )


def _fold_rows(rows: list[dict[str, object]]) -> ModelMeteringSummary:
    return _fold([r for r in map(metering_record_from_row, rows) if r is not None])


def test_free_route_customer_key_runs_fold_as_measured_zero_spend_with_savings() -> (
    None
):
    rows = [
        _stored_cloud_row(_free_terminal(400 + i, 120 + i, tier="cheap_frontier"))
        for i in range(12)
    ]

    summary = _fold_rows(rows)

    assert summary.runs_total == 12
    assert summary.runs_unknown_spend == 0
    assert summary.runs_measured == 12
    assert summary.spend_usd == Decimal("0")
    assert summary.savings_usd is not None
    assert summary.savings_usd > 0


@pytest.mark.parametrize("tier_type", [None, "metered"])
def test_a_free_model_with_a_stored_zero_folds_as_measured_zero_on_any_route(
    tier_type: str | None,
) -> None:
    """AC38: a ":free" id with a stored 0 and tokens on the customer's route is a measured $0.

    The recorded tier type ``metered`` is the dev run of 2026-12-24, which read
    "Not measured" on every dashboard page before this rule.
    """
    rows = [
        _stored_cloud_row(_free_terminal(400 + i, 120 + i))
        | {"cost_tier_type": tier_type}
        for i in range(12)
    ]
    # Instrument: the projection stored a zero, not a missing cost, so each run is AC38's case.
    assert all(row["cost_usd"] == 0 for row in rows)
    assert all(priced_spend(row) == Decimal("0") for row in rows)

    summary = _fold_rows(rows)

    assert summary.runs_total == 12
    assert summary.runs_unknown_spend == 0
    assert summary.runs_measured == 12
    assert summary.spend_usd == Decimal("0")
    assert summary.savings_usd is not None
    assert summary.savings_usd > 0


def test_a_free_model_with_no_stored_cost_stays_unknown_spend() -> None:
    """A missing cost never reads as free: a ":free" id with no stored cost off a free route stays unknown."""
    rows = [
        _stored_cloud_row(_free_terminal(400 + i, 120 + i)) | {"cost_usd": None}
        for i in range(12)
    ]
    assert all(priced_spend(row) is None for row in rows)

    summary = _fold_rows(rows)

    assert summary.runs_total == 12
    assert summary.runs_unknown_spend == 12
    assert summary.runs_measured == 0


@pytest.mark.parametrize("source", ["no_cost_model", "metered"])
def test_a_positive_cost_on_a_free_model_on_the_customer_route_is_not_spend(
    source: str,
) -> None:
    """F29: a positive cost on a ":free" id is no price, the metered source included.

    A metered source on the customer's tenant_overlay route makes any other
    model's positive cost a price (OMN-27585); on a ":free" id it contradicts
    the id, so it stays unknown, as the savings view leaves it.
    """
    row = _stored_cloud_row(_free_terminal(400, 120)) | {
        "cost_usd": 0.0042,
        "cost_measurement_source": source,
    }
    assert row["cost_tier_name"] == "tenant_overlay"
    assert priced_spend(row) is None

    summary = _fold_rows([row])

    assert summary.runs_unknown_spend == 1
    assert summary.runs_measured == 0


def test_a_paid_models_stored_zero_on_the_customer_route_stays_unknown() -> None:
    """The 2026-12-18 limit still holds for an id not named ":free": its stored zero is not a price."""
    paid = "acme/model-nobody-prices-omn27474"
    row = _stored_cloud_row(_free_terminal(400, 120)) | {
        "model_name": paid,
        "delegated_to": paid,
        "cost_tier_type": "metered",
    }
    assert row["cost_usd"] == 0
    assert priced_spend(row) is None

    summary = _fold_rows([row])

    assert summary.runs_unknown_spend == 1
    assert summary.runs_measured == 0


def test_a_free_model_with_a_stored_zero_and_no_tokens_is_not_priced() -> None:
    row = _stored_cloud_row(_free_terminal(400, 120)) | {
        "tokens_input": 0,
        "tokens_output": 0,
    }
    assert priced_spend(row) is None


@pytest.mark.parametrize("tier_type", [None, "metered"])
def test_a_listed_paid_models_stored_zero_on_the_customer_route_stays_unknown(
    tier_type: str | None,
) -> None:
    """F30: a stored zero is no price on a model the pricing manifest prices above zero.

    The 2026-12-18 limit: only a route the routing settings declare free or
    local makes a zero a measured $0, and the manifest's price says the run
    cost money.
    """
    paid = _manifest_paid_model()
    row = _stored_cloud_row(_free_terminal(400, 120)) | {
        "model_name": paid,
        "delegated_to": paid,
        "cost_tier_type": tier_type,
    }
    assert row["cost_tier_name"] == "tenant_overlay"
    assert row["cost_usd"] == 0
    assert priced_spend(row) is None

    summary = _fold_rows([row])

    assert summary.runs_unknown_spend == 1
    assert summary.runs_measured == 0


def test_a_free_model_the_manifest_lists_with_no_tokens_is_not_priced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F31: a ":free" run with no tokens stays out, even where the pricing manifest lists the id at $0.

    Today's manifest lists no ":free" id, so the test adds one to a copy of it.
    """
    table = pricing._load_table()
    zero = next(iter(table.models.values())).model_copy(
        update={"input_cost_per_1k": 0, "output_cost_per_1k": 0}
    )
    listed = table.model_copy(update={"models": {**table.models, FREE_MODEL: zero}})
    # Instrument: the copy lists the id at $0, so the manifest rule would price it.
    entry = listed.get_entry(FREE_MODEL)
    assert entry is not None
    assert entry.input_cost_per_1k == 0
    assert entry.output_cost_per_1k == 0
    monkeypatch.setattr(priced_spend_module, "_load_table", lambda: listed)
    row = _stored_cloud_row(_free_terminal(400, 120)) | {
        "tokens_input": 0,
        "tokens_output": 0,
    }
    assert row["cost_usd"] == 0
    assert priced_spend(row) is None

    summary = _fold_rows([row])

    assert summary.runs_measured == 0


@pytest.mark.parametrize("cost", [0.0, None])
def test_a_local_route_run_folds_as_measured_zero_spend(cost: float | None) -> None:
    assert priced_spend(_local_row(cost=cost)) == Decimal("0")

    summary = _fold_rows([_local_row(cost=cost)])

    assert summary.runs_measured == 1
    assert summary.runs_unknown_spend == 0
    assert summary.spend_usd == Decimal("0")
    assert summary.savings_usd is not None
    assert summary.savings_usd > 0


def test_a_positive_cost_on_a_free_model_or_route_is_not_spend() -> None:
    cloud = _stored_cloud_row(_free_terminal(400, 120, tier="cheap_frontier"))
    cloud["cost_usd"] = 0.0042
    cloud["cost_measurement_source"] = "no_cost_model"
    assert priced_spend(cloud) is None
    assert priced_spend(_local_row(cost=0.0042)) is None


def test_a_paid_model_off_the_price_list_stays_unknown() -> None:
    row = _local_row(
        cost=0.0, model="acme/model-nobody-prices-omn27474", tier="cheap_cloud"
    )
    assert priced_spend(row) is None
    summary = _fold_rows([row])
    assert summary.runs_unknown_spend == 1
    assert summary.runs_measured == 0


def test_a_failed_run_with_no_tokens_is_not_measured() -> None:
    summary = _fold_rows([_local_row(cost=None, tokens=(0, 0), cause="timeout")])
    assert summary.runs_measured == 0
    assert summary.runs_unknown_tokens == 1


def test_a_completed_local_run_saves_exactly_its_tokens_at_the_baseline_price() -> None:
    """AC60: the amount, not only that it is above zero."""
    summary = _fold_rows([_local_row(cost=0.0, tokens=(1316, 206))])
    assert summary.savings_usd == Decimal("0.004692")


@pytest.mark.parametrize("cost", [0.0, None])
def test_a_failed_local_run_with_tokens_is_measured_with_no_saving(
    cost: float | None,
) -> None:
    """AC60: a failed run replaced no work, so it saves nothing."""
    summary = _fold_rows([_local_row(cost=cost, cause="quality_gate_refused")])
    assert (summary.runs_failed, summary.runs_measured) == (1, 1)
    assert summary.runs_unknown_spend == 0
    assert summary.spend_usd == Decimal("0")
    assert summary.savings_usd == Decimal("0")


@pytest.mark.parametrize(
    "recorded",
    [
        {"tokens_input": 0, "tokens_output": 0},
        {METERING_USAGE_COLUMN: "estimated"},
    ],
    ids=["no_tokens", "estimated_usage"],
)
def test_a_returned_run_is_measured_with_no_saving(
    recorded: dict[str, object],
) -> None:
    """AC60: ``returned_to_caller`` is measured whatever its tokens and calls (OMN-21264 AC3)."""
    returned = _local_row(cost=None, cause="returned_to_caller")
    summary = _fold_rows([{**returned, **recorded}])
    assert (summary.runs_measured, summary.runs_unknown_tokens) == (1, 0)
    assert summary.runs_unknown_spend == 0
    assert summary.spend_usd == Decimal("0")
    assert summary.savings_usd == Decimal("0")


def test_the_local_store_read_carries_the_route_to_the_spend_check(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "delegation.sqlite"
    SqliteDatabaseAdapter(db_path).query("delegation_events")
    rows = [_local_row(cost=0.0), _local_row(cost=None)]
    conn = sqlite3.connect(db_path)
    try:
        for row in rows:
            keys = ", ".join(row)
            marks = ", ".join("?" for _ in row)
            conn.execute(
                f"INSERT INTO delegation_events ({keys}) VALUES ({marks})",
                tuple(row.values()),
            )
        conn.commit()
    finally:
        conn.close()

    records = read_metering_records(db_path=db_path)

    assert len(records) == 2
    assert [r.spend_usd for r in records] == [Decimal("0"), Decimal("0")]
    summary = _fold(list(records))
    assert summary.runs_measured == 2
    assert summary.spend_usd == Decimal("0")
