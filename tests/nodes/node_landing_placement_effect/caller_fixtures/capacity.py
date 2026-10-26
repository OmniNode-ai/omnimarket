# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ModelLandingPoolCapacityRequest:
    readings: tuple[
        Any, ...
    ]  # landing_placement.Reading per pool host, as read_pool returned them
    codex_allowed: frozenset[str] | None = (
        None  # the Codex placement's hosts; None: each reading's own table codex column
    )
    codex_routing: bool = True  # False while LANDING_CODEX_MECHANICAL=0: no Codex worker runs, so no Codex slot counts


@dataclass(frozen=True)
class ModelLandingPoolCapacityResult:
    placed: int
    free: int
    bound: int

    def as_dict(self) -> dict[str, int]:
        return {"placed": self.placed, "free": self.free, "bound": self.bound}


def admitted(r: Any) -> bool:
    return r.error is None and bool(r.host.engines) and r.admission_refusal is None


def codex_ok(r: Any, allowed: frozenset[str]) -> bool:
    """Whether ``r`` runs the Codex engine (``Reading.codex_refusal``, the check ``choose_codex`` places by). A host that passes
    admission and is refused for its slots alone still holds its cap in the bound."""
    why = r.codex_refusal(allowed)
    return why is None or (r.admission_refusal is None and why == r.no_slot_reason)


class HandlerLandingPoolCapacity:
    def handle(
        self, request: ModelLandingPoolCapacityRequest
    ) -> ModelLandingPoolCapacityResult:
        readings = request.readings
        allowed = (
            frozenset(r.host.name for r in readings if r.host.codex)
            if request.codex_allowed is None
            else request.codex_allowed
        )
        codex = [
            request.codex_routing and not r.host.engines and codex_ok(r, allowed)
            for r in readings
        ]
        pairs = list(zip(readings, codex, strict=True))
        return ModelLandingPoolCapacityResult(
            placed=sum(r.placed for r in readings),
            free=sum(r.slots for r, c in pairs if r.host.engines or c),
            bound=sum(
                max(r.cap, r.placed) if admitted(r) or c else r.placed for r, c in pairs
            ),
        )
