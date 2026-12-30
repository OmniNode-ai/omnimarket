# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The dev runtime's /ready body, read as a typed body (OMN-21592).

Three numbers come out of one body: the boot wired count (the attached contracts against the declared
boot set), the parse counts (the boot's YAML parses and each contract's own total) and the time to ready.
A number the body does not serve reads ``unread`` and the reading is NOT_WORKING with a named reason: an
unread number is never a pass. A body that cannot be fetched or is not the readout is UNKNOWN. A contract's
name never enters a row; only counts do. It reads only: it is never a gate, a stop or an admission.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from pydantic import ValidationError

from omnimarket.models.boot_hotload.model_boot_hotload import ModelParseCounts
from omnimarket.models.model_host_reading import EnumHostProbe, ModelProbeReading
from omnimarket.models.model_reading import EnumReadingOutcome, EnumReadingVerdict
from omnimarket.nodes.node_host_reading_effect.overlay import (
    ModelRuntimeReadyProbeSettings,
)
from omnimarket.nodes.node_host_reading_effect.protocols import (
    ProtocolRuntimeReadySource,
)

_PROBE = EnumHostProbe.RUNTIME_READY
_UNREAD = "unread"
_CONTRACT_ATTACH = ("details", "supplemental_readiness", "contract_attach")


def _at(body: Mapping[str, Any], path: tuple[str, ...]) -> Any:
    node: Any = body
    for key in path:
        node = node.get(key) if isinstance(node, Mapping) else None
    return node


def _unknown(reason: str, drill: bool) -> ModelProbeReading:
    return ModelProbeReading(
        probe=_PROBE,
        verdict=EnumReadingVerdict.UNKNOWN,
        outcome=EnumReadingOutcome.SOURCE_UNREADABLE,
        reasons=(reason,),
        cells={"drill": "yes" if drill else "no"},
    )


def _names(block: Mapping[str, Any], key: str) -> set[str]:
    value = block.get(key)
    return {str(item) for item in value} if isinstance(value, list) else set()


def _parse_counts(value: Any) -> ModelParseCounts | None:
    try:
        return ModelParseCounts.model_validate(value)
    except ValidationError:
        return None


def _time_to_ready(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if value >= 0 else None


def read_runtime_ready(
    source: ProtocolRuntimeReadySource,
    settings: ModelRuntimeReadyProbeSettings,
    *,
    drill: bool = False,
) -> ModelProbeReading:
    """Fetch the /ready body once and map the three numbers to a host reading."""
    try:
        text = source.read()
    except OSError:
        return _unknown("ready-body-unreadable", drill)
    try:
        body = json.loads(text)
    except ValueError:
        return _unknown("ready-body-invalid", drill)
    attach = _at(body, _CONTRACT_ATTACH) if isinstance(body, Mapping) else None
    if not isinstance(attach, Mapping):
        return _unknown("ready-body-invalid", drill)
    required = _names(attach, "required_contracts")
    attached = _names(attach, "attached_contracts")
    counts = _parse_counts(_at(body, settings.parse_counts_path))
    seconds = _time_to_ready(_at(body, settings.time_to_ready_path))
    reasons: list[str] = []
    if not required or attached != required:
        reasons.append("boot-set-not-attached")
    if counts is None:
        reasons.append("parse-counts-unread")
    if seconds is None:
        reasons.append("time-to-ready-unread")
    by_contract = counts.by_contract if counts is not None else {}
    cells = {
        "drill": "yes" if drill else "no",
        "wired": str(len(attached)),
        "required": str(len(required)),
        "parse_boot": str(counts.boot_yaml_parses) if counts is not None else _UNREAD,
        "parse_contracts": str(len(by_contract)) if counts is not None else _UNREAD,
        "parse_max": str(max(by_contract.values(), default=0))
        if counts is not None
        else _UNREAD,
        "time_to_ready_s": f"{seconds:g}" if seconds is not None else _UNREAD,
    }
    return ModelProbeReading(
        probe=_PROBE,
        verdict=EnumReadingVerdict.NOT_WORKING
        if reasons
        else EnumReadingVerdict.WORKING,
        outcome=EnumReadingOutcome.READ,
        reasons=tuple(reasons) or ("boot-set-attached",),
        cells=cells,
    )
