# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The local store's delegation savings view, one step per revision.

The SQLite counterpart of node_projection_savings migration 090's savings view
serves the local delegation.savings.v1 exposure. Revisions in order: the view
with each run's stored call provenance; unpriced_call_count appended (the
counterpart of migration 096); savings money restricted to measured runs with
each basis counted; and a run with no stored cost served with a null session
cost instead of 0, so the page can say the cost was not measured.

Each revision is its own step: a store that has recorded one never runs it
again, so a later revision is a new tuple here, never an edit to an old SQL file.
The store's migration runner (SqliteDatabaseAdapter) records and runs the steps
in this order.
"""

from __future__ import annotations

import sqlite3
from importlib.resources import files

from omnimarket.models.model_local_install_schema import add_later_columns

_PACKAGE = "omnimarket.nodes.node_projection_savings"

DELEGATION_SAVINGS_VIEW_STEPS = (
    (
        "omn20008_delegation_savings_view",
        "sqlite/delegation_savings_view.sql",
        "created the delegation savings view",
    ),
    (
        "omn20717_delegation_savings_unpriced_view",
        "sqlite/delegation_savings_view_unpriced.sql",
        "re-created the delegation savings view with its unpriced-call count",
    ),
    (
        "omn21206_delegation_savings_measured_view",
        "sqlite/delegation_savings_view_measured.sql",
        "restricted savings money to measured runs and counted each basis",
    ),
    (
        "omn24224_delegation_savings_null_cost_view",
        "sqlite/delegation_savings_view_null_cost.sql",
        "served a run with no stored cost as a null session cost",
    ),
    (
        "omn24615_delegation_savings_one_definition_view",
        "sqlite/delegation_savings_view_one_definition.sql",
        "served each run's modelled saving, none for a failed run, with its baseline",
    ),
    (
        "omn24615_delegation_savings_priced_spend_view",
        "sqlite/delegation_savings_view_priced_spend.sql",
        "served spend from a named price only and read a store with no call record as measured",
    ),
    (
        "omn25862_delegation_savings_one_unpriced_rule",
        "sqlite/delegation_savings_view_one_unpriced_rule.sql",
        "counted a run as unpriced by the metering headline's rule",
    ),
    (
        "omn26413_delegation_savings_one_unpriced_population",
        "sqlite/delegation_savings_view_one_unpriced_population.sql",
        "counted unpriced only over the runs the metering headline classes as priced or unknown spend",
    ),
    (
        "omn27474_delegation_savings_free_runs_zero",
        "sqlite/delegation_savings_view_free_runs_zero.sql",
        "priced a run on a free model or a free route with no cost at 0",
    ),
    (
        "omn27474_delegation_savings_free_model_zero",
        "sqlite/delegation_savings_view_free_model_zero.sql",
        "priced a run on a ':free' model id with a stored zero and tokens at 0 on any route",
    ),
    (
        "omn26688_delegation_savings_recorded_price",
        "sqlite/delegation_savings_view_recorded_price.sql",
        "priced a run at its stored cost when it recorded where its price came from",
    ),
    (
        "omn26688_delegation_savings_other_model_answered",
        "sqlite/delegation_savings_view_other_model_answered.sql",
        "left a run unpriced when another model than the one asked answered it",
    ),
)


def create_delegation_savings_view(conn: sqlite3.Connection, resource: str) -> None:
    """Drop the savings view and create the revision ``resource`` defines.

    Dropped first so a store that holds an older definition takes this one. The columns
    that a later revision reads are added before any view names them: these are the first
    steps that need them, and SQLite refuses the table rename of a later step while a view
    names a missing column (OMN-26688).
    """
    add_later_columns(conn)
    conn.execute("DROP VIEW IF EXISTS projection_delegation_savings")
    conn.execute(files(_PACKAGE).joinpath(resource).read_text("utf-8"))
