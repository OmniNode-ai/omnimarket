# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A time and an amount of money as a person reads them (OMN-26620 AC214).

What onex prints for programs (``--json``) keeps the stored values.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

__all__ = ["shown_money", "shown_time", "times_shown"]


def shown_time(moment: datetime | str) -> str:
    """``9 Dec 2026, 08:35`` on this computer's clock; a text that is no time stays as it
    is."""
    if isinstance(moment, str):
        said = moment
        try:
            moment = datetime.fromisoformat(said)
        except ValueError:
            return said
    here = moment.astimezone()
    return f"{here.day} {here:%b %Y, %H:%M}"  # %-d is not known everywhere


def times_shown(text: str, *stamps: str | None) -> str:
    """``text``, in which each of ``stamps`` stands as a person reads it."""
    for stamp in filter(None, stamps):
        text = text.replace(stamp, shown_time(stamp))
    return text


def shown_money(amount: Decimal | float, places: int = 4) -> str:
    """``$0.0012``, and ``-$0.1970`` for a loss."""
    digits = f"{abs(amount):,.{places}f}"
    loss = amount < 0 and digits.strip("0.,")
    return f"{'-' if loss else ''}${digits}"
