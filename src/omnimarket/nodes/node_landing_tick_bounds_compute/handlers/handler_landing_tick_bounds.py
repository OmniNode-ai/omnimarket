# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing controller tick's duration bounds (OMN-17427).

On 2026-10-19 the controller's last 12 chained ticks ran 323 to 694 s, so it acted 3 to 5 times an hour, and the
receipt's timing named the phases but nothing compared them with what a tick should take. The budget (a tick refuses
before it acts) and the deadline (a running tick ends itself) bound the worst tick; the target is what a tick should
take, and a tick past it says which three leaf phases spent the time. ``read_s`` and ``perform_s`` are sums of other
phases, so they are never ranked.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from omnimarket.nodes.node_landing_tick_bounds_compute.models.model_landing_tick_bounds import (
    ModelLandingTickReplay,
    ModelLandingTickTarget,
    ModelLandingTickTargetRequest,
)

TICK_BUDGET_S = 720.0
BUDGET_ENV = "LANDING_TICK_BUDGET_S"
# A tick still running this long after its start ends itself, with an UNKNOWN receipt naming the deadline, so launchd's
# next start runs a fresh tick instead of nothing: the drain watchdog's kickstart reads a receipt only 20 minutes stale
# and loops_check's running-tick bound is 30. The slowest recorded tick ran 926 s (tick 2853). 0 turns it off.
TICK_DEADLINE_S = 1500.0
DEADLINE_ENV = "LANDING_TICK_DEADLINE_S"
TICK_TARGET_S = 120.0
TARGET_ENV = "LANDING_TICK_TARGET_S"
# A tick's wall-clock budget for starting heavy optional phases (OMN-20413): the controller's own interval. Once a tick
# has spent this long, pre_heal, escalation and release sweeps are left to the next tick; read, decide and merge always
# run. On 2026-12-15 tick 16728 ran 929.8 s against the 300 s interval and the next tick started 20.5 minutes later.
DEFER_AFTER_S = 300.0
DEFER_AFTER_ENV = "LANDING_TICK_DEFER_AFTER_S"
HEAVY_OPTIONAL_PHASES = frozenset({"pre_heal", "escalation", "release"})
PHASE_SUMS = frozenset({"total_s", "read_s", "perform_s"})
TOP_PHASES = 3


def budget_s(env: Mapping[str, str]) -> float:
    """The tick budget; a malformed override raises, as it always has."""
    override = env.get(BUDGET_ENV)
    return float(override) if override is not None else TICK_BUDGET_S


def _float_or(env: Mapping[str, str], name: str, default: float) -> float:
    try:
        return float(env[name]) if env.get(name) is not None else default
    except ValueError:
        return default


def deadline_s(env: Mapping[str, str]) -> float:
    return _float_or(env, DEADLINE_ENV, TICK_DEADLINE_S)


def target_s(env: Mapping[str, str]) -> float:
    return _float_or(env, TARGET_ENV, TICK_TARGET_S)


def defer_after_s(env: Mapping[str, str]) -> float:
    return _float_or(env, DEFER_AFTER_ENV, DEFER_AFTER_S)


def should_defer(phase: str, elapsed_s: float, env: Mapping[str, str]) -> bool:
    """True when ``phase`` is a heavy optional one and the tick has already spent more than its budget."""
    return phase in HEAVY_OPTIONAL_PHASES and elapsed_s > defer_after_s(env)


def replay_with_budget(
    phases: Sequence[tuple[str, float]], env: Mapping[str, str]
) -> ModelLandingTickReplay:
    """Walk a tick's ``(<phase>_s, seconds)`` sequence in order under the budget; a deferred phase spends nothing."""
    elapsed = 0.0
    ran: list[str] = []
    deferred: list[str] = []
    for key, seconds in phases:
        name = key.removesuffix("_s")
        if should_defer(name, elapsed, env):
            deferred.append(name)
            continue
        ran.append(name)
        elapsed += seconds
    return ModelLandingTickReplay(
        defer_after_s=defer_after_s(env), ran=ran, deferred=deferred, total_s=elapsed
    )


class HandlerLandingTickBounds:
    def handle(self, request: ModelLandingTickTargetRequest) -> ModelLandingTickTarget:
        phases = sorted(
            (
                (name, float(s))
                for name, s in request.timing.items()
                if name.endswith("_s")
                and name not in PHASE_SUMS
                and isinstance(s, (int, float))
                and not isinstance(s, bool)
            ),
            key=lambda kv: (-kv[1], kv[0]),
        )
        total = request.timing.get("total_s")
        total_s = float(total) if isinstance(total, (int, float)) else 0.0
        return ModelLandingTickTarget(
            target_s=float(request.target_s),
            total_s=total_s,
            over=total_s > request.target_s,
            top=[[name, s] for name, s in phases[:TOP_PHASES]],
        )


def judge(
    timing: Mapping[str, object], env: Mapping[str, str]
) -> ModelLandingTickTarget:
    """The tick's verdict against the target its environment names."""
    return HandlerLandingTickBounds().handle(
        ModelLandingTickTargetRequest(timing=timing, target_s=target_s(env))
    )
