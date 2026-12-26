# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether a ticket's work already ended and nothing about the ticket changed since (OMN-23376).

It reads nothing: the launch step passes in the line, the ticket's newest TERMINAL and the text the ended lane ran with.
The text is the brief's quoted criterion lines, a ticked box counting as an unticked one. A line is sent when it
continues a pull request, answers or sets itself apart from the ended lane, asks for a criterion that lane did not
deliver, or when either text cannot be read.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.gone_pr import named_prs
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.placement_verdict import (
    _ANSWERS_BLOCK,
    RESEND_REFUSED,
    ModelResendRuling,
)

#: Key prefix of a lane name's notes of the text it was sent with. No lane name starts with ``@``.
TEXT_PREFIX = "@sent-text/"
#: The end outcomes that leave nothing to send; ``partial``, ``blocked`` and the rest are ruled elsewhere.
_FINISHED = frozenset({"done", "no-change", "needs-split"})
_BOX = re.compile(r"\[[ xX]?\]")


def ticket_text(
    criteria: Mapping[str, str] | None, delivers: Sequence[str]
) -> str | None:
    """The quoted criterion lines and the labels a line delivers, as one stored string; None when none is quoted."""
    if criteria is None:
        return None
    return json.dumps(
        {
            "criteria": {k: _BOX.sub("[]", v) for k, v in criteria.items()},
            "delivers": list(delivers),
        },
        sort_keys=True,
    )


def finished_end(
    brief: str,
    pr: str,
    terminal: Mapping[str, str],
    ended_at: datetime,
    now: datetime,
    hold_hours: float,
) -> bool:
    """Whether the newest TERMINAL can hold this line, before any text is compared."""
    if terminal.get("outcome", "").lower() not in _FINISHED or named_prs(pr, brief):
        return False
    if now - ended_at >= timedelta(hours=hold_hours):
        return False
    named = {n.rstrip(".") for m in _ANSWERS_BLOCK.findall(brief) for n in m.split(",")}
    return terminal.get("lane", "") not in named


def judge_finished(
    ticket: str,
    terminal: Mapping[str, str],
    ended_at: datetime,
    asked: str | None,
    ran_with: str | None,
) -> ModelResendRuling | None:
    """Refuses the line when its criteria are the ones the ended lane ran with and it asks for nothing more."""
    if asked is None or ran_with is None:
        return None
    new, old = json.loads(asked), json.loads(ran_with)
    # A job that named no labels delivered every one.
    more = old["delivers"] and not set(new["delivers"]) <= set(old["delivers"])
    if new["criteria"] != old["criteria"] or more:
        return None
    lane = terminal.get("lane", "")
    said = terminal.get("outcome", "")
    if check := terminal.get("rsd-check", ""):
        said = f"{said} rsd-check={check}"
    return ModelResendRuling(
        outcome=RESEND_REFUSED,
        reason=f"REFUSED-RESEND {ticket}: newest TERMINAL of {lane} at {ended_at:%Y-%m-%dT%H:%M:%SZ} says {said} "
        f"and the ticket text is unchanged; name different-task-from={lane} to send it",
    )


__all__ = ["TEXT_PREFIX", "finished_end", "judge_finished", "ticket_text"]
