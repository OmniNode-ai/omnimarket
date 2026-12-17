# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The dev runtime's /ready body and parse counts, read into one reading per open-work item (OMN-21592).

The readout port fetches the body and the counts; node_boot_hotload_prove_running_compute decides
each item. A runtime that cannot be read gives UNKNOWN for every item, never a guess, and a number
the runtime does not serve reads NOT_RUNNING as unread. Named break: boot the runtime with a contract
left unattached, a boot-time YAML parse or a contract parsed twice. It reads only.
"""

from __future__ import annotations

import re

from omnimarket.models.boot_hotload.model_boot_hotload import ModelItemReading
from omnimarket.models.model_host_reading import EnumHostProbe, ModelProbeReading
from omnimarket.models.model_reading import EnumReadingOutcome, EnumReadingVerdict
from omnimarket.nodes.node_host_reading_effect.overlay import ModelRuntimeReadySettings
from omnimarket.nodes.node_host_reading_effect.protocols import (
    ProtocolRuntimeReadout,
)

_PROBE = EnumHostProbe.RUNTIME_READY
#: The items the prove-running node decides, in its order; an unreadable runtime gives each one an UNKNOWN row.
ITEMS = ("W138", "W139", "W140", "W141", "W150")


def _token(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _unknown(reason: str) -> tuple[ModelProbeReading, ...]:
    return tuple(
        ModelProbeReading(
            probe=_PROBE,
            verdict=EnumReadingVerdict.UNKNOWN,
            outcome=EnumReadingOutcome.SOURCE_UNREADABLE,
            reasons=(reason,),
            cells={"item": item, "number": "-", "state": "UNKNOWN"},
        )
        for item in ITEMS
    )


def _reading(item: ModelItemReading) -> ModelProbeReading:
    running = item.verdict == "RUNNING"
    return ModelProbeReading(
        probe=_PROBE,
        verdict=EnumReadingVerdict.WORKING
        if running
        else EnumReadingVerdict.NOT_WORKING,
        outcome=EnumReadingOutcome.READ,
        reasons=(_token(item.check),),
        cells={
            "item": item.item,
            "number": "-" if item.number is None else str(item.number),
            "state": item.verdict,
        },
    )


def read_runtime_ready(
    settings: ModelRuntimeReadySettings,
    readout: ProtocolRuntimeReadout,
) -> tuple[ModelProbeReading, ...]:
    """One reading per item, in the prove-running node's order."""
    try:
        result = readout.read(settings)
    except (OSError, ValueError) as exc:
        return _unknown(f"runtime-read-failed-{_token(type(exc).__name__)}")
    return tuple(_reading(item) for item in result.items)
