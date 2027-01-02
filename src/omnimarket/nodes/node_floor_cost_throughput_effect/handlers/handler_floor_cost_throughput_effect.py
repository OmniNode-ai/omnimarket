# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The cost-and-throughput effect: read the floor's recorded documents, fold them, write the panel.

A step of the factory floor publish, after the simple floor step. The fold is ``node_floor_cost_throughput_compute``; this node makes
the readings and writes ``cost-throughput.json``. A document that is absent or unparsable is not passed to the fold, so every figure
that depends on it reads UNREADABLE. The integration record's cumulative counts are kept as dated readings in a file of this node's
own (one per new ``as_of``), because a per-hour rate needs two readings and the floor keeps only the latest.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from omnimarket.handlers.floor_projection import publish_with_overlay
from omnimarket.handlers.overlay_store.declared_source import (
    resolve_process_overlay_store,
)
from omnimarket.models.floor_cost_throughput import (
    ModelCostThroughputRequest,
    ModelDayOverDayReport,
    ModelSeenRunningPoint,
    ModelSeenRunningSeries,
    ModelSourceDocument,
)
from omnimarket.models.floor_projection import (
    ModelFloorProjectionEnvelope,
    ModelFloorProjectionPublishOverlay,
)
from omnimarket.nodes.node_floor_cost_throughput_compute.handlers.handler_floor_cost_throughput import (
    HandlerFloorCostThroughput,
)
from omnimarket.nodes.node_floor_cost_throughput_effect.models.model_floor_cost_throughput_effect import (
    ModelCostThroughputRuntime,
    ModelFloorCostThroughputRequest,
    ModelFloorCostThroughputResult,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

OWN_NODE = "node_floor_cost_throughput_effect"
OWN_CONTRACT = Path(__file__).resolve().parents[1] / "contract.yaml"
_STAMP = "%Y-%m-%dT%H:%M:%SZ"
FLOOR_SIMPLE_NODE = "node_floor_simple_effect"
DELEGATION_NODE = "node_floor_delegation_history_compute"
SEEN_READ = "floor-simple.json integration.counts.seen_running at integration.as_of (kept readings)"


def load_runtime(contract_path: Path = OWN_CONTRACT) -> ModelCostThroughputRuntime:
    raw = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    return ModelCostThroughputRuntime.model_validate(raw["runtime"])


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _load(path: Path) -> tuple[dict[str, Any], str] | None:
    """The parsed JSON object and its modified time as a UTC stamp, or None when the file is absent or not a JSON object."""
    try:
        data = json.loads(path.read_bytes())
        stamp = datetime.fromtimestamp(path.stat().st_mtime, UTC).strftime(_STAMP)
    except (OSError, ValueError):
        return None
    return (data, stamp) if isinstance(data, dict) else None


def _oldest(
    documents: tuple[ModelSourceDocument | None, ...], now: datetime
) -> datetime | None:
    """The oldest source read time, ``now`` when no source was read, None when a read time cannot be aged."""
    try:
        stamps = [datetime.fromisoformat(d.read_at) for d in documents if d]
    except ValueError:
        return None
    if any(s.tzinfo is None for s in stamps):
        return None
    return min(stamps, default=now)


class HandlerFloorCostThroughputEffect:
    """Runs the cost-and-throughput step."""

    def __init__(
        self,
        runtime: ModelCostThroughputRuntime | None = None,
        clock: Callable[[], datetime] | None = None,
        environ: Mapping[str, str] | None = None,
        store_of: Callable[
            [Mapping[str, str]],
            tuple[ProtocolOverlayStore | None, Mapping[str, str]],
        ] = resolve_process_overlay_store,
        publish: Callable[[ModelFloorProjectionEnvelope], Awaitable[bool]]
        | None = None,
    ) -> None:
        self._rt = runtime or load_runtime()
        self._clock = clock or (lambda: datetime.now(UTC))
        self._environ = os.environ if environ is None else environ
        self._store_of = store_of
        self._publish = publish

    def handle(
        self, request: ModelFloorCostThroughputRequest
    ) -> ModelFloorCostThroughputResult:
        rt = self._rt
        home_text = request.home or self._environ.get(rt.home_env, "")
        if not home_text:
            return ModelFloorCostThroughputResult(
                ok=False, detail=f"no registry home: pass --home or set {rt.home_env}"
            )
        data_dir = Path(home_text) / rt.data_dir_relpath
        now = self._clock().astimezone(UTC)

        simple = _load(data_dir / rt.floor_simple_name)
        history = _load(data_dir / rt.delegation_history_name)
        day = _load(data_dir / rt.day_over_day_name)

        floor_simple = (
            ModelSourceDocument(
                node=FLOOR_SIMPLE_NODE,
                data_read="floor-simple.json numbers[merges]",
                read_at=str(simple[0].get("generated_at") or simple[1]),
                document=simple[0],
            )
            if simple
            else None
        )
        delegation = (
            ModelSourceDocument(
                node=DELEGATION_NODE,
                data_read="delegation-history.json models and series[task_kind=*].hours",
                read_at=str(history[0].get("generated_at") or history[1]),
                document=history[0],
            )
            if history
            else None
        )
        seen = self._keep_readings(
            data_dir / rt.readings_name, simple[0] if simple else None, now
        )
        report: ModelDayOverDayReport | None = None
        if day:
            try:
                report = ModelDayOverDayReport.model_validate(day[0])
            except ValueError:
                report = None

        panel = HandlerFloorCostThroughput().handle(
            ModelCostThroughputRequest(
                generated_at=now.strftime(_STAMP),
                floor_simple=floor_simple,
                delegation_history=delegation,
                seen_running_series=seen,
                day_over_day=report,
            )
        )
        target = data_dir / rt.output_name
        _write_atomic(target, panel.model_dump_json(indent=1).encode())
        result = ModelFloorCostThroughputResult(
            ok=True,
            wrote=str(target),
            detail=f"{panel.unreadable_count} figures read UNREADABLE",
            unreadable=panel.unreadable_count,
            as_of=_oldest((floor_simple, delegation), now),
        )
        return asyncio.run(self._publish_panel(result, panel.model_dump(mode="json")))

    async def _publish_panel(
        self, result: ModelFloorCostThroughputResult, payload: dict[str, Any]
    ) -> ModelFloorCostThroughputResult:
        """Publish the panel with its own time, on the bus the settings store's record names.

        No store, or no record, publishes nothing, so the projection ages and the page reads it unread. A declared bus that
        cannot be reached, or a panel that cannot be aged, is a failed step.
        """

        def unpublished(why: str, ok: bool) -> ModelFloorCostThroughputResult:
            return result.model_copy(
                update={"ok": ok, "detail": f"{result.detail}; not published: {why}"}
            )

        try:
            store = self._store_of(self._environ)[0]
            record = None if store is None else await store.read_current(OWN_NODE)
            if record is None:
                return unpublished("the settings store holds no bus record", True)
            overlay = ModelFloorProjectionPublishOverlay.model_validate(
                record.get("document")
            )
            if result.as_of is None:
                return unpublished("a source's read time cannot be aged", False)
            envelope = ModelFloorProjectionEnvelope(
                projection_id=overlay.projection_id,
                as_of=result.as_of,
                producer=f"{OWN_NODE}:{socket.gethostname()}",
                payload=payload,
            )
            if self._publish is not None:
                published = await self._publish(envelope)
            else:
                published = await publish_with_overlay(
                    overlay, self._environ, self._rt.topic, envelope
                )
        except Exception as exc:  # a store or bus failure is reported, not a traceback
            return unpublished(type(exc).__name__, False)
        return result.model_copy(update={"published": published})

    def _keep_readings(
        self, path: Path, simple: dict[str, Any] | None, now: datetime
    ) -> ModelSeenRunningSeries | None:
        """Append the integration record's counts when its ``as_of`` is new, drop what is older than the keep window, return the series."""
        kept: list[ModelSeenRunningPoint] = []
        previous = _load(path)
        if previous:
            for raw in previous[0].get("points", []):
                try:
                    kept.append(ModelSeenRunningPoint.model_validate(raw))
                except ValueError:
                    continue
        integration = simple.get("integration") if simple else None
        counts = integration.get("counts") if isinstance(integration, dict) else None
        if (
            isinstance(integration, dict)
            and integration.get("status") == "read"
            and isinstance(counts, dict)
            and isinstance(counts.get("merged"), int)
            and isinstance(counts.get("seen_running"), int)
            and isinstance(integration.get("as_of"), str)
            and integration["as_of"] not in {p.read_at for p in kept}
        ):
            kept.append(
                ModelSeenRunningPoint(
                    read_at=integration["as_of"],
                    merged=counts["merged"],
                    seen_running=counts["seen_running"],
                )
            )
        cutoff = (now - timedelta(days=self._rt.readings_keep_days)).strftime(_STAMP)
        kept = sorted((p for p in kept if p.read_at >= cutoff), key=lambda p: p.read_at)
        if not kept:
            return None
        _write_atomic(
            path,
            json.dumps({"points": [p.model_dump() for p in kept]}, indent=1).encode(),
        )
        return ModelSeenRunningSeries(
            node=FLOOR_SIMPLE_NODE, data_read=SEEN_READ, points=tuple(kept)
        )
