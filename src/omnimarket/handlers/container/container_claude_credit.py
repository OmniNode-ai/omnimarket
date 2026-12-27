# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Binding site of the Claude credit counter: the budget authority on the shared database (OMN-27099)."""

from __future__ import annotations

import os
from collections.abc import Callable
from importlib.resources import files

import yaml

from omnimarket.models.claude_review_budget.model_review_budget_admission import (
    ModelReviewBudgetCommand,
    ModelReviewBudgetDecision,
)
from omnimarket.models.overlay_documents.model_claude_api_credits_overlay import (
    ModelClaudeApiCreditsOverlay,
)
from omnimarket.nodes.node_claude_review_budget_admission_effect import (
    HandlerClaudeReviewBudgetAdmission,
)
from omnimarket.nodes.node_claude_review_budget_admission_effect.handlers.store_review_budget_postgres import (
    PostgresReviewBudgetStore,
    postgres_connector,
)
from omnimarket.nodes.node_claude_review_budget_compute import HandlerClaudeReviewBudget

_NODE_PACKAGE = "omnimarket.nodes.node_llm_delegation_call_effect"

Admission = Callable[[ModelReviewBudgetCommand], ModelReviewBudgetDecision]
AdmissionFactory = Callable[[ModelClaudeApiCreditsOverlay], Admission]


def pricing_of(credits: ModelClaudeApiCreditsOverlay) -> HandlerClaudeReviewBudget:
    """The pricing manifest, and the setting's own prices for a model it does not carry."""
    return HandlerClaudeReviewBudget(
        declared_prices={
            model: (p.input_usd_per_million, p.output_usd_per_million)
            for model, p in credits.prices.items()
        }
    )


def shared_admission(credits: ModelClaudeApiCreditsOverlay) -> Admission:
    """The budget authority on the database the call effect's contract names."""
    policy = credits.policy()
    waits = credits.counter
    if waits is None:
        raise ValueError("the setting names no wait for the counter")
    if waits.database is None:
        raise ValueError("the setting names no database for the counter")
    contract = yaml.safe_load(
        files(_NODE_PACKAGE).joinpath("contract.yaml").read_text(encoding="utf-8")
    )
    dsn_env = str(contract["claude_api_credits"]["counter_dsn_env"])
    dsn = os.environ.get(dsn_env, "").strip()
    if not dsn:
        raise ValueError(f"{dsn_env} is not set on this host")

    store = PostgresReviewBudgetStore(
        postgres_connector(dsn, connect_timeout_seconds=waits.connect_timeout_seconds),
        lock_timeout_ms=waits.lock_timeout_ms,
        database=waits.database,
    )
    return HandlerClaudeReviewBudgetAdmission(
        store=store,
        policy=policy,
        pricing=pricing_of(credits),
        clock=store.clock,
    ).handle


__all__ = ["Admission", "AdmissionFactory", "pricing_of", "shared_admission"]
