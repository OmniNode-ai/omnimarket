# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A customer-key terminal folds with spend for every paid model on the shipped price list (OMN-27585).

The sibling fold test walks two placeholder models with stubbed prices. This one reads the
OpenRouter models and prices the repository ships, so the models a tenant's key serves are
walked with their own ids: terminal, projection cost step, metering fold.
"""

from __future__ import annotations

import json
import re
from decimal import Decimal
from importlib.resources import files
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_projection_delegation.handlers import byok_actual_cost
from tests.unit.nodes.node_projection_delegation.test_cloud_dev_byok_terminal_spend_fold_omn27585 import (
    _fold,
    _stored_row,
    _terminal,
)

pytestmark = pytest.mark.unit

PROMPT, COMPLETION = 219, 5


def _shipped_openrouter_prices() -> dict[str, tuple[Decimal, Decimal]]:
    """The paid OpenRouter models of the shipped price list, USD per 1M (input, output)."""
    document = json.loads(
        files("omnimarket")
        .joinpath("data/model_prices/model_price_list.v1.json")
        .read_text(encoding="utf-8")
    )
    return {
        model: (Decimal(str(price[0])), Decimal(str(price[1])))
        for model, price in document["providers"]["openrouter"].items()
        if price[0] > 0 and price[1] > 0 and not model.endswith(":free")
    }


def _models_ac1_names() -> set[str]:
    """The model ids the OMN-27585 contract's AC1 statement names."""
    contract = Path(__file__).parents[4] / "contracts" / "OMN-27585.yaml"
    requirements = yaml.safe_load(contract.read_text(encoding="utf-8"))["requirements"]
    statement = requirements[0]["acceptance"][0]["statement"]
    named = re.search(r"for (\S+/\S+) and (\S+/\S+) -- falsifier", statement)
    assert named is not None, statement
    return set(named.groups())


def test_every_shipped_paid_openrouter_model_folds_as_measured_with_spend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prices = _shipped_openrouter_prices()
    monkeypatch.setattr(
        byok_actual_cost,
        "models_dev_price_with_read_time",
        lambda _provider, model: (
            (prices[model], "2026-12-05T23:45:02+00:00") if model in prices else None
        ),
    )
    # AC1 names these two, so a price list that drops either one must not pass.
    assert _models_ac1_names() <= prices.keys()

    unmeasured: list[str] = []
    for model in prices:
        row = _stored_row(_terminal(model=model, prompt=PROMPT, completion=COMPLETION))
        summary = _fold([row])
        if not (
            summary.runs_measured == 1
            and summary.runs_unknown_spend == 0
            and summary.spend_usd is not None
            and summary.spend_usd > 0
            and (summary.tokens_in, summary.tokens_out) == (PROMPT, COMPLETION)
        ):
            unmeasured.append(model)

    assert unmeasured == []
