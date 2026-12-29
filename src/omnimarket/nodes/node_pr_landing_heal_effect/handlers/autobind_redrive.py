# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ask the autobind producer again for a PR a batch window declined (OMN-27685).

The window emitter declines a PR that arrives while its repository's batch window has CI in flight, and nothing rebuilds
for that PR once the window merges. One re-drive per head and blocking window, once the window merged or closed, at most
the settings store's cap per head and inside the dispatches the quota leaves. It re-triggers the producer only; it
never writes evidence.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from typing import Any, Protocol

from omnimarket.handlers.operating_limits import read_limits
from omnimarket.models.model_operating_limits import ModelPrLandingHealLimits
from omnimarket.nodes.node_pr_landing_heal_effect.models.model_pr_landing_heal import (
    ModelAutobindDispatch,
    ModelHealOutcome,
    ModelHealState,
    ModelPrLandingHealRequest,
)

WINDOW_IN_FLIGHT_RE = re.compile(
    r"reason=skip:WINDOW_IN_FLIGHT\b.*?batch window companion:\s*OCC#(\d+)", re.S
)
WINDOW_OVER = ("MERGED", "CLOSED")
LIMITS_RECORD = "pr_landing_heal_limits"


class AutobindPort(Protocol):
    """One re-dispatch of the autobind producer for one PR: ``(outcome, detail)``, ``dispatched`` when it took."""

    def dispatch(self, subject: str) -> tuple[str, str]: ...


AUTOBIND_PORT: type[Any] = AutobindPort


def redrive(
    request: ModelPrLandingHealRequest, resolve_port: Callable[[], AutobindPort]
) -> tuple[ModelHealState, tuple[ModelHealOutcome, ...]]:
    """The re-drives due for the targets, with the new memory.

    Raises:
        LimitsUnreadError: a re-drive may be due and the stored cap is not read.
        LookupError: a re-drive is due and no dispatch port resolves.
        ValueError: the request names no ``read_budget``.
    """
    if request.read_budget is None:
        raise ValueError("autobind_redrive needs read_budget")
    state = request.state.model_copy(deep=True)
    live = set(request.targets) | set(request.open_subjects)
    state.autobind_seen = {
        k: v for k, v in state.autobind_seen.items() if k.rpartition("@")[0] in live
    }
    state.autobind_dispatched = {
        k: v
        for k, v in state.autobind_dispatched.items()
        if k.rpartition("@")[0] in live
    }
    for subject, summary in request.declines.items():
        if subject in request.targets:
            key = f"{subject}@{request.targets[subject]}"
            match = WINDOW_IN_FLIGHT_RE.search(summary)
            if match:
                state.autobind_seen[key] = int(match.group(1))
            else:
                state.autobind_seen.pop(key, None)
    cap: int | None = None  # read from the store only when a re-drive may be due
    budget = request.read_budget
    port: AutobindPort | None = None
    rows: list[ModelHealOutcome] = []
    for subject, head in sorted(request.targets.items()):
        key = f"{subject}@{head}"
        window = state.autobind_seen.get(key)
        if window is None:
            continue
        tries = state.autobind_dispatched.get(key, ())
        window_state = request.window_states.get(window, "UNKNOWN")
        if (
            any(t.window == window and t.outcome == "dispatched" for t in tries)
            or window_state not in WINDOW_OVER
        ):
            continue
        if cap is None:
            cap = read_limits(
                LIMITS_RECORD, ModelPrLandingHealLimits
            ).autobind_max_per_head
        if len(tries) >= cap:
            continue
        start = time.monotonic()
        if budget <= 0:
            outcome, detail = "skipped", "quota governor cap reached this tick"
        else:
            budget -= 1
            if port is None:
                try:
                    port = resolve_port()
                except Exception as exc:
                    raise LookupError(f"{type(exc).__name__}: {exc}") from exc
            try:
                outcome, detail = port.dispatch(subject)
            except Exception as exc:  # one dispatch's failure never stops the tick
                outcome, detail = "error", f"{type(exc).__name__}: {exc}"[:200]
            state.autobind_dispatched[key] = (
                *tries,
                ModelAutobindDispatch(window=window, at=request.now, outcome=outcome),
            )
        rows.append(
            ModelHealOutcome(
                kind="autobind_redrive",
                subject=subject,
                head_sha=head,
                outcome=outcome,
                detail=detail,
                elapsed_s=round(time.monotonic() - start, 2),
                window=f"OCC#{window}",
                window_state=window_state,
            )
        )
    return state, tuple(rows)
