# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The plain words ``onex metering`` says about runs and a store with no tasks (OMN-26620)."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Literal, Protocol

import click

NO_TASKS = (
    "No tasks yet. Adding or testing a model is not counted. "
    "Usage shows after your first delegated task."
)


class _Reconciliation(Protocol):
    @property
    def recorded_savings_usd(self) -> Decimal | None: ...

    @property
    def recorded_savings_runs(self) -> int: ...


class _Sized(Protocol):
    def __len__(self) -> int: ...


def runs_text(count: int) -> str:
    """``1 run``, ``2 runs``."""
    return f"{count:,} run{'' if count == 1 else 's'}"


def said_no_tasks(
    as_json: bool, kind: Literal["day", "all"], read_records: Callable[[], _Sized]
) -> bool:
    """OMN-26620 AC56: a store holding only model checks has no task to report.

    Says so and returns True; the records are read only when it could apply."""
    if as_json or kind != "all" or read_records():
        return False
    click.echo(NO_TASKS)
    return True


def recorded_savings_lines(
    recon: _Reconciliation, usd: Callable[[Decimal | None], str]
) -> list[str]:
    """The reconciliation block for savings recorded when each task ran."""
    return [
        f"Savings recorded at the time  {usd(recon.recorded_savings_usd)} "
        f"over {runs_text(recon.recorded_savings_runs)}",
        "  The savings recorded when each task ran. The price they were compared with",
        "  was not kept, so use them as a check only. They are not the figure above.",
    ]
