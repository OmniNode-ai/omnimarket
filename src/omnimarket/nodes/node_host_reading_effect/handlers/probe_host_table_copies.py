# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Each lab host holds the lab host table its settings store records (OMN-24558, OMN-27592).

This probe runs the drift node's read in probe mode on the running host and maps its result to a host reading row:
the store record's revision and digest against those of the copy this host has loaded. Named break: leave a host
holding an older revision. It reads only: it never writes a row of the drift node, a gate, a stop or an admission.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    NodeOverlayNotFoundError,
)
from omnimarket.models.model_host_reading import EnumHostProbe, ModelProbeReading
from omnimarket.models.model_host_table_copies_drift import (
    ModelHostTableDriftCommand,
    ModelHostTableDriftResult,
)
from omnimarket.models.model_reading import EnumReadingOutcome, EnumReadingVerdict
from omnimarket.nodes.node_host_reading_effect.protocols import (
    ProtocolHostTableCopies,
)
from omnimarket.nodes.node_host_table_copies_drift_compute.handlers.handler_host_table_copies_drift import (
    HandlerHostTableCopiesDrift,
)
from omnimarket.nodes.node_reading_compute.handlers.handler_reading_compute import (
    reason_token,
)

_PROBE = EnumHostProbe.HOST_TABLE_COPIES


def _drill(drill: bool) -> str:
    return "yes" if drill else "no"


def _unknown(reason: str, drill: bool) -> ModelProbeReading:
    return ModelProbeReading(
        probe=_PROBE,
        verdict=EnumReadingVerdict.UNKNOWN,
        outcome=EnumReadingOutcome.SOURCE_UNREADABLE,
        reasons=(reason,),
        cells={"drill": _drill(drill)},
    )


def _cells(result: ModelHostTableDriftResult, drill: bool) -> dict[str, str]:
    """The result's own cells and the drill cell the hourly source requires."""
    return {"drill": _drill(drill), **HandlerHostTableCopiesDrift.cells(result)}


def read_host_table_copies(
    copies: ProtocolHostTableCopies,
    host: str,
    clock: Callable[[], datetime],
    *,
    drill: bool = False,
) -> ModelProbeReading:
    """Run the record against loaded read on ``host`` in probe mode and map its result."""
    try:
        overlay = copies.overlay()
    except NodeOverlayNotFoundError:
        return _unknown("drift-overlay-not-found", drill)
    except NodeOverlayError:
        return _unknown("drift-overlay-invalid", drill)
    handler = HandlerHostTableCopiesDrift(
        overlay=overlay,
        host=host,
        source=copies.source(overlay),
        appender=None,
        clock=clock,
    )
    result = handler.handle(
        ModelHostTableDriftCommand(
            correlation_id=f"host-table-copies-{host}",
            write=False,
        )
    )
    if result.status == "failed":
        return _unknown("drift-run-failed", drill)
    if result.verdict is EnumReadingVerdict.UNKNOWN:
        return ModelProbeReading(
            probe=_PROBE,
            verdict=EnumReadingVerdict.UNKNOWN,
            outcome=EnumReadingOutcome.SOURCE_UNREADABLE,
            reasons=result.reasons,
            cells={"copies": str(len(result.copies)), "drill": _drill(drill)},
        )
    reasons = list(result.reasons)
    if result.verdict is EnumReadingVerdict.NOT_WORKING:
        limit = overlay.publish.max_named
        reasons.extend(
            f"drift-{reason_token(item.host)}-{reason_token(item.field)}"
            for item in result.differences[:limit]
        )
        if len(result.differences) > limit:
            reasons.append(f"and-{len(result.differences) - limit}-more")
    return ModelProbeReading(
        probe=_PROBE,
        verdict=result.verdict,
        outcome=EnumReadingOutcome.READ,
        reasons=tuple(reasons),
        cells=_cells(result, drill),
    )
