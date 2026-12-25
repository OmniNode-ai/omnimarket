# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read a runtime's /ready body and parse counts into one RUNNING or NOT_RUNNING reading per open-work item.

Four numbers decide five items. The boot-wired count (attached against the declared boot set) decides the eager boot
set item and the overlay boot set item, because both claim that one fact. The boot's YAML parse count, each contract's
parse count and the lazy-start serving set decide one item each. A number the runtime does not serve is None and its item
reads NOT_RUNNING with the word "unread": an unread number is never read as a pass.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from omnimarket.models.boot_hotload.model_boot_hotload import (
    ModelBootHotloadRequest,
    ModelBootHotloadResult,
    ModelItemReading,
    ModelParseCounts,
)


def _reading(
    item: str, check: str, number: int | None, running: bool, observed: str
) -> ModelItemReading:
    return ModelItemReading(
        item=item,
        check=check,
        verdict="RUNNING" if running else "NOT_RUNNING",
        number=number,
        observed=observed,
    )


def _names(block: Mapping[str, Any], key: str) -> tuple[str, ...]:
    value = block.get(key)
    return tuple(str(v) for v in value) if isinstance(value, list) else ()


def _contract_attach(ready: Mapping[str, Any]) -> Mapping[str, Any]:
    node: Any = ready
    for key in ("details", "supplemental_readiness", "contract_attach"):
        node = node.get(key) if isinstance(node, Mapping) else None
    return node if isinstance(node, Mapping) else {}


def _boot_wired(item: str, check: str, ca: Mapping[str, Any]) -> ModelItemReading:
    required = _names(ca, "required_contracts")
    attached = _names(ca, "attached_contracts")
    observed = f"{len(attached)} of {len(required)} attached"
    running = bool(required) and set(attached) == set(required)
    return _reading(item, check, len(attached), running, observed)


def _boot_parses(counts: ModelParseCounts | None) -> ModelItemReading:
    check = "boot_parses_zero_yaml"
    if counts is None:
        return _reading(
            "W139",
            check,
            None,
            False,
            "unread: the readout carries no boot parse count",
        )
    return _reading(
        "W139",
        check,
        counts.boot_yaml_parses,
        counts.boot_yaml_parses == 0,
        f"{counts.boot_yaml_parses} boot parses",
    )


def _parsed_once(counts: ModelParseCounts | None) -> ModelItemReading:
    check = "each_contract_parsed_once"
    if counts is None:
        return _reading(
            "W141",
            check,
            None,
            False,
            "unread: the readout carries no per-contract parse count",
        )
    most = max(counts.by_contract.values(), default=0)
    running = bool(counts.by_contract) and all(
        n == 1 for n in counts.by_contract.values()
    )
    return _reading(
        "W141",
        check,
        most,
        running,
        f"{len(counts.by_contract)} contracts, most parses of one: {most}",
    )


def _first_request(ca: Mapping[str, Any]) -> ModelItemReading:
    check = "first_request_loads_outside_boot_set"
    lazy = ca.get("lazy_start")
    if not isinstance(lazy, Mapping):
        return _reading(
            "W140", check, None, False, "unread: the readout has no lazy_start block"
        )
    serving = _names(lazy, "serving_contracts")
    outside = [
        name for name in serving if name not in set(_names(ca, "required_contracts"))
    ]
    count = lazy.get("serving_count")
    number = count if isinstance(count, int) else len(serving)
    return _reading(
        "W140",
        check,
        number,
        number >= 1 and bool(outside),
        f"{number} serving, {len(outside)} outside the boot set",
    )


class HandlerBootHotloadProveRunning:
    """``handle(ModelBootHotloadRequest) -> ModelBootHotloadResult``."""

    def handle(self, request: ModelBootHotloadRequest) -> ModelBootHotloadResult:
        ca = _contract_attach(request.ready)
        return ModelBootHotloadResult(
            target=request.target,
            read_at=request.read_at,
            items=(
                _boot_wired("W138", "boot_wired_equals_boot_set", ca),
                _boot_parses(request.parse_counts),
                _first_request(ca),
                _parsed_once(request.parse_counts),
                _boot_wired("W150", "boot_set_declared_by_overlay", ca),
            ),
        )
