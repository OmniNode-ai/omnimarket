# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27474 on the real Postgres write path: a free or local run stores its own saving.

Operator rulings 2026-12-17 ("yes free = $0", "yes local models also $0"): a run on a free model, or on a
free_local route, with a cost of 0 or none and tokens recorded is spend $0, and its saving is its tokens at the
baseline price. The delegation projection derives each row's modelled_savings_usd while it writes
(modelled_run_savings_columns), from the columns RUN_SAVINGS_INPUT_COLUMNS hands it; without the route among them a
local run on a model the manifest does not list stored no saving, while the headline counted it.

Real Postgres, never a mock: the derived write's guard compares every input column with IS NOT DISTINCT FROM, so a
column the table lacks, or binds differently, fails only on a real connection. Runs against the
INTEGRATION_POSTGRES_* database in a disposable schema with the live migrations (the OMN-15909 provisioning), and
skips when that database is not configured.

Failure modes, each with a test below:
  F1  a run on a free model at cost 0 stores no saving
  F2  a run on the local route, on a model the manifest does not list, stores no saving
  F3  the fix prices a paid model the manifest does not list (an unpriced run stores a saving)
"""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest

from omnimarket.nodes.node_projection_delegation.models.model_run_savings_columns import (
    RUN_SAVINGS_INPUT_COLUMNS,
)
from omnimarket.projection.runner import MessageMeta
from tests.test_omn15909_real_postgres_projection_write_path_gate import (
    _provisioned_runner,
    _real_delegation_completed_payload,
)

_UNLISTED = "vendor/unlisted-model"


@pytest.mark.integration
class TestFreeAndLocalRunSavingOnRealPostgres:
    async def test_free_and_local_runs_store_a_saving_and_an_unpriced_one_none(
        self,
    ) -> None:
        """F1, F2, F3."""
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            written: dict[str, str] = {}
            for label, extra in (
                (
                    "free",
                    {
                        "model_used": "vendor/neutral-model:free",
                        "cumulative_attempt_cost": 0.0,
                        "cost_tier_name": "tenant_overlay",
                    },
                ),
                (
                    "local",
                    {
                        "model_used": _UNLISTED,
                        "cumulative_attempt_cost": 0.0,
                        "cost_tier_name": "local",
                    },
                ),
                (
                    "unpriced",
                    {
                        "model_used": _UNLISTED,
                        "cumulative_attempt_cost": 0.0,
                        "cost_tier_name": "cheap_cloud",
                    },
                ),
            ):
                correlation_id = str(uuid4())
                data = {
                    **_real_delegation_completed_payload(
                        correlation_id=correlation_id, tenant_id="beta-business-proof"
                    ),
                    **extra,
                }
                meta = MessageMeta(partition=0, offset=0, fallback_id=correlation_id)
                ok = await runner.project_event(
                    runner._topic_delegation_completed, data, meta
                )
                assert ok is True
                written[label] = correlation_id

            rows = {
                label: await admin_conn.fetchrow(
                    "SELECT modelled_savings_usd, savings_measurement, cost_tier_name"
                    " FROM delegation_events WHERE correlation_id = $1",
                    correlation_id,
                )
                for label, correlation_id in written.items()
            }
            for label in ("free", "local"):
                row = rows[label]
                assert row is not None, label
                assert row["savings_measurement"] == "measured", label
                assert row["modelled_savings_usd"] is not None, label
                assert Decimal(str(row["modelled_savings_usd"])) > Decimal("0"), label
            assert rows["local"]["cost_tier_name"] == "local"
            assert rows["unpriced"] is not None
            assert rows["unpriced"]["modelled_savings_usd"] is None
            assert rows["unpriced"]["savings_measurement"] == "unknown_spend"

    async def test_the_route_columns_the_saving_reads_are_delegation_events_columns(
        self,
    ) -> None:
        """F4: the per-run saving reads the route columns, and the live migrated table has each one."""
        route = {"routed_model", "cost_tier_name", "cost_tier_type"}
        async with _provisioned_runner() as (_runner, admin_conn, schema):
            columns = {
                record["column_name"]
                for record in await admin_conn.fetch(
                    "SELECT column_name FROM information_schema.columns"
                    " WHERE table_schema = $1 AND table_name = 'delegation_events'",
                    schema,
                )
            }
        assert route <= set(RUN_SAVINGS_INPUT_COLUMNS)
        assert route <= columns, sorted(route - columns)
