# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The three money columns of ``savings_estimates``, at the column's own scale.

OMN-27474. The columns are ``NUMERIC(18, 6)`` and the table carries
``CHECK (savings_usd = cloud_cost_usd - local_cost_usd)``. Postgres rounds each
column on its own, so three values that agree exactly but carry more than six
decimals can disagree once stored: with a baseline of 0.000100 and a measured
cost of 0.0000125 the stored cost is 0.000013 and the stored saving 0.000088.
The two costs are rounded here, the way Postgres rounds a numeric, and the
saving is taken from the rounded pair.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Protocol

_COLUMN_SCALE = Decimal("0.000001")


def stored_savings_amounts(
    local_cost_usd: Decimal, cloud_cost_usd: Decimal
) -> tuple[Decimal, Decimal, Decimal]:
    """Return ``(local_cost_usd, cloud_cost_usd, savings_usd)`` as stored."""
    local = local_cost_usd.quantize(_COLUMN_SCALE, rounding=ROUND_HALF_UP)
    cloud = cloud_cost_usd.quantize(_COLUMN_SCALE, rounding=ROUND_HALF_UP)
    return local, cloud, cloud - local


class ProtocolSavingsCosts(Protocol):
    """Anything that carries the two costs a savings row is made from."""

    @property
    def local_cost_usd(self) -> Decimal: ...

    @property
    def cloud_cost_usd(self) -> Decimal: ...


def stored_savings_columns(costs: ProtocolSavingsCosts) -> dict[str, Decimal]:
    """The three money columns of the row ``costs`` builds, keyed by name."""
    local, cloud, savings = stored_savings_amounts(
        costs.local_cost_usd, costs.cloud_cost_usd
    )
    return {"local_cost_usd": local, "cloud_cost_usd": cloud, "savings_usd": savings}
