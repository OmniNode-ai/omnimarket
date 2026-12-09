# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerDevTagPinSupersede - one open pin update per consumer per package set (OMN-25728).

Pure. Given the cascade's pin update (the successor) and the other open pin
updates of the same consumer, it names the ones to close as superseded and the
comment each carries. An older update is closed only when the successor pins
every package the older one pins at the same or a newer version: a hand repin
that reaches a newer infra than the cascade update has reached stays open until
the cascade update carries that version. While the newest producer dev tag is
younger than the settle window the pin update is held and nothing is closed,
so a stack of producer changes lands as one update at the newest version.
"""

from __future__ import annotations

import re
from typing import Final, Literal

from omnimarket.nodes.node_dev_tag_pin_mover_compute.models.model_dev_tag_pin_supersede import (
    EnumPinSupersedeVerdict,
    ModelOpenPinPr,
    ModelPinSupersedeClose,
    ModelPinSupersedeKept,
    ModelPinSupersedeRequest,
    ModelPinSupersedeResult,
)

_NUMBER: Final = re.compile(r"\d+")


def version_key(version: str) -> tuple[int, ...]:
    """Numeric key of a version string; ``0.38.91`` -> (0, 38, 91)."""
    return tuple(int(part) for part in _NUMBER.findall(version))


def _behind(older: ModelOpenPinPr, successor: ModelOpenPinPr) -> str:
    """Why ``successor`` does not cover ``older``; empty when it does."""
    if not older.packages:
        return "names no pinned package, so no successor can be shown to cover it"
    for dist, version in sorted(older.packages.items()):
        reached = successor.packages.get(dist)
        if reached is None:
            return f"the successor does not pin {dist}"
        if version_key(reached) < version_key(version):
            return f"the successor carries {dist} {reached}, older than {version}"
    return ""


def _comment(older: ModelOpenPinPr, successor: ModelOpenPinPr) -> str:
    pins = ", ".join(f"{d} {v}" for d, v in sorted(successor.packages.items()))
    return (
        f"Superseded by #{successor.number} ({successor.head_ref}), which pins "
        f"{pins}: every package this pin update moves is at the same or a newer "
        f"version there. Closed automatically by the pin cascade; #{older.number} "
        "carries nothing the successor lacks."
    )


class HandlerDevTagPinSupersede:
    """COMPUTE handler: which older open pin updates the successor supersedes."""

    @property
    def handler_type(self) -> Literal["NODE_HANDLER"]:
        return "NODE_HANDLER"

    @property
    def handler_category(self) -> Literal["COMPUTE"]:
        return "COMPUTE"

    def handle(self, request: ModelPinSupersedeRequest) -> ModelPinSupersedeResult:
        age = request.newest_producer_tag_age_seconds
        if age is not None and age < request.settle_seconds:
            return ModelPinSupersedeResult(
                verdict=EnumPinSupersedeVerdict.HELD,
                detail=(
                    f"newest producer dev tag is {age}s old, inside the "
                    f"{request.settle_seconds}s settle window; hold the pin update"
                ),
            )
        others = [
            pr for pr in request.open_prs if pr.number != request.successor.number
        ]
        if not others:
            return ModelPinSupersedeResult(
                verdict=EnumPinSupersedeVerdict.NOTHING_OPEN,
                detail="no other open pin update for this consumer",
            )
        closes: list[ModelPinSupersedeClose] = []
        kept: list[ModelPinSupersedeKept] = []
        for pr in sorted(others, key=lambda p: p.number):
            why = _behind(pr, request.successor)
            if why:
                kept.append(ModelPinSupersedeKept(number=pr.number, reason=why))
            else:
                closes.append(
                    ModelPinSupersedeClose(
                        number=pr.number, comment=_comment(pr, request.successor)
                    )
                )
        return ModelPinSupersedeResult(
            verdict=EnumPinSupersedeVerdict.SUPERSEDE,
            closes=tuple(closes),
            kept=tuple(kept),
            detail=f"{len(closes)} closed, {len(kept)} kept",
        )


__all__ = ["HandlerDevTagPinSupersede", "version_key"]
