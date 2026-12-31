# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Decide, on each runtime tick, whether the lab lane refresh command goes out now (OMN-17541).

The window and interval are the contract's own schedule block, read from contract.yaml and never
from an env var. Whether today's refresh already ran is read from the receipts the projection route
returns, never a file, a log line or this handler's memory; the one thing held in memory is the set
of command keys already emitted, which only stops a sub-second tick from re-emitting before the
receipt lands (a restart loses it, and the receipt upsert plus the lease make a duplicate a no-op).

The read binding is the one the contract's read_binding block declares: the settings document that
refers to the database, else, when the store holds no such record, the projection
read binding. A read with neither fails with the block's one missing_reason.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, time, timedelta
from importlib.resources import files
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

import yaml
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick
from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayError,
    NodeOverlayNotFoundError,
)
from omnimarket.handlers.projection_read_binding_host_overlay import (
    resolve_projection_read_binding,
)
from omnimarket.nodes.node_lane_mirror_refresh_scheduled_effect.adapters.projection_lane_receipt_reader import (
    LaneReceiptReadError,
    ProjectionLaneReceiptReader,
)
from omnimarket.nodes.node_lane_mirror_refresh_scheduled_effect.models.model_lane_read_binding_setting import (
    ModelLaneReadBindingSetting,
)
from omnimarket.nodes.node_lane_mirror_refresh_scheduled_effect.models.model_lane_refresh import (
    EnumReceiptState,
    EnumRefreshDecision,
    ModelLaneReceipt,
    ModelLaneRefreshCommand,
    ModelLaneRefreshDecision,
    ModelRefreshSchedule,
)
from omnimarket.nodes.node_lane_mirror_refresh_scheduled_effect.models.model_lane_refresh_tick_request import (
    ModelLaneRefreshDecisionRequest,
)
from omnimarket.projection.postgres_read_database import PostgresReadDatabaseAdapter
from omnimarket.projection.runner import ModelProjectionRuntimeBinding
from omnimarket.protocols.protocol_tenant_row_query import ProtocolTenantRowQuery

_OK = (EnumReceiptState.GATED_OK, EnumReceiptState.NO_MOVE)


def _parse_window(text: str) -> tuple[time, time]:
    start, _, end = text.partition("-")
    return time.fromisoformat(start.strip()), time.fromisoformat(end.strip())


def _load_contract() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(
        files("omnimarket.nodes.node_lane_mirror_refresh_scheduled_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return loaded


def load_read_binding() -> dict[str, str]:
    """Read the read_binding block of this node's own contract.yaml."""
    block: dict[str, str] = _load_contract()["read_binding"]
    return block


def load_schedule() -> ModelRefreshSchedule:
    """Read the schedule block of this node's own contract.yaml."""
    raw = _load_contract()["schedule"]
    start, end = _parse_window(raw["window_local"])
    return ModelRefreshSchedule(
        window_start=start,
        window_end=end,
        timezone=raw["timezone"],
        min_interval_hours=raw["min_interval_hours"],
        retry_max_attempts=raw["retry"]["max_attempts"],
        retry_base_seconds=raw["retry"]["base_seconds"],
        retry_reasons=tuple(raw["retry"]["transient_reasons"]),
        receipts_table=raw["receipts_table"],
    )


class HandlerLaneRefreshSchedule:
    def __init__(self, schedule: ModelRefreshSchedule | None = None) -> None:
        self._schedule = schedule or load_schedule()
        self._emitted: set[tuple[str, str, str]] = set()

    def handle(
        self, request: ModelLaneRefreshDecisionRequest
    ) -> ModelLaneRefreshDecision:
        sch = self._schedule
        tz = ZoneInfo(sch.timezone)
        local = request.now.astimezone(tz)
        day = local.date()
        window_open = local.time() >= sch.window_start
        in_window = sch.window_start <= local.time() <= sch.window_end
        todays = sorted(
            (
                r
                for r in request.receipts
                if r.lane_id == request.lane_id
                and r.ended_at is not None
                and r.ended_at.astimezone(tz).date() == day
            ),
            key=lambda r: (r.attempt, r.ended_at or datetime.min.replace(tzinfo=UTC)),
        )
        if any(r.state in _OK for r in todays):
            return ModelLaneRefreshDecision(decision=EnumRefreshDecision.DONE_TODAY)
        interval = timedelta(hours=sch.min_interval_hours)
        if any(
            r.state in _OK and r.ended_at and request.now - r.ended_at < interval
            for r in request.receipts
            if r.lane_id == request.lane_id
        ):
            return ModelLaneRefreshDecision(decision=EnumRefreshDecision.DONE_TODAY)
        if not window_open:
            return ModelLaneRefreshDecision(decision=EnumRefreshDecision.WAIT_WINDOW)
        if not todays:
            return self._emit(request.lane_id, day.isoformat(), "schedule", 1)
        last = todays[-1]
        if last.state is EnumReceiptState.FAILED_DIRTY:
            return ModelLaneRefreshDecision(
                decision=EnumRefreshDecision.ALERT_FAILED_DIRTY,
                alert=f"{request.lane_id}: refresh ended FAILED_DIRTY, no retry",
            )
        if last.state is EnumReceiptState.GATE_FAILED:
            return ModelLaneRefreshDecision(
                decision=EnumRefreshDecision.NO_RETRY_GATE_FAILED
            )
        if last.state is EnumReceiptState.IN_PROGRESS:
            return ModelLaneRefreshDecision(decision=EnumRefreshDecision.IN_FLIGHT)
        if last.reason not in sch.retry_reasons:
            return ModelLaneRefreshDecision(
                decision=EnumRefreshDecision.NO_RETRY_REASON
            )
        if last.attempt >= sch.retry_max_attempts:
            return ModelLaneRefreshDecision(
                decision=EnumRefreshDecision.RETRIES_EXHAUSTED
            )
        if not in_window:
            return ModelLaneRefreshDecision(
                decision=EnumRefreshDecision.RETRY_WINDOW_CLOSED
            )
        assert last.ended_at is not None
        wait = timedelta(seconds=sch.retry_base_seconds * 2 ** (last.attempt - 1))
        if request.now < last.ended_at + wait:
            return ModelLaneRefreshDecision(decision=EnumRefreshDecision.WAIT_BACKOFF)
        return self._emit(
            request.lane_id,
            day.isoformat(),
            f"retry-{last.attempt + 1}",
            last.attempt + 1,
        )

    def _emit(
        self, lane_id: str, day: str, trigger: str, attempt: int
    ) -> ModelLaneRefreshDecision:
        command = ModelLaneRefreshCommand(
            lane_id=lane_id, schedule_day=day, trigger=trigger, attempt=attempt
        )
        if command.key in self._emitted:
            return ModelLaneRefreshDecision(
                decision=EnumRefreshDecision.ALREADY_EMITTED
            )
        self._emitted.add(command.key)
        return ModelLaneRefreshDecision(
            decision=EnumRefreshDecision.FIRE, command=command
        )


DEFAULT_LANE_ID = "shared"


class LaneReceiptBindingError(RuntimeError):
    """The runtime has no projection read binding the receipts could be read through."""

    def __init__(self, reason: str, detail: str) -> None:
        self.reason = reason
        super().__init__(f"{reason}: {detail}")


def open_projection_reader(
    *,
    store: ProtocolOverlayStore | None = None,
) -> ProtocolTenantRowQuery:
    """A read-only reader over the database the declared read binding names."""
    declared = load_read_binding()
    reason = declared["missing_reason"]
    setting = f"{declared['settings_overlay_id']}.{declared['settings_key']}"
    url: str | None = None
    try:
        try:
            document = load_store_setting(
                declared["settings_overlay_id"],
                ModelLaneReadBindingSetting,
                store=store,
            )
        except NodeOverlayNotFoundError:
            document = None
        if document is None or document.read_database_ref is None:
            binding = resolve_projection_read_binding()
            url = None if binding is None else binding.resolve_database_url()
        else:
            # A read needs the database reference only, not a bus binding's Kafka fields.
            url = ModelProjectionRuntimeBinding.model_construct(
                kafka_bootstrap_servers="",
                database_url_secret_ref=document.read_database_ref,
            ).resolve_database_url()
    except (NodeOverlayError, RuntimeError) as exc:
        # The class name only: a load error can quote a value.
        raise LaneReceiptBindingError(
            reason, f"{setting}: {type(exc).__name__}"
        ) from exc
    if url is None:
        raise LaneReceiptBindingError(
            reason,
            f"set the settings store key {setting}, or give this runtime a "
            "projection read binding",
        )
    contract = _load_contract()
    receipts_table = contract["schedule"]["receipts_table"]
    schema = next(
        entry["schema"]
        for entry in contract["db_io"]["db_tables"]
        if entry["name"] == receipts_table
    )
    parts = urlsplit(url)
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key != "options"
    ]
    query.append(("options", f"-csearch_path={schema}"))
    url = urlunsplit(
        (
            parts.scheme,
            parts.netloc,
            parts.path,
            urlencode(query, quote_via=quote),
            parts.fragment,
        )
    )
    return PostgresReadDatabaseAdapter(url, tenant_id=None)


def _projection_receipts(lane_id: str) -> tuple[ModelLaneReceipt, ...]:
    """The live binding: the projection read binding's reader over the receipts table the contract names."""
    read = ProjectionLaneReceiptReader(
        open_projection_reader, load_schedule().receipts_table
    )
    try:
        return read(lane_id)
    except LaneReceiptReadError as exc:
        cause = exc.__cause__
        if not isinstance(cause, LaneReceiptBindingError):
            raise
        # The runtime logs this message alone, so the one reason goes into it.
        raise LaneReceiptReadError(f"{exc}: {cause.reason}") from cause


class HandlerLaneRefreshTick:
    """The tick entry point: read the receipts through the projection route, decide, return the command."""

    def __init__(
        self,
        *,
        lane_id: str = DEFAULT_LANE_ID,
        read_receipts: Callable[[str], tuple[ModelLaneReceipt, ...]] | None = None,
        schedule: ModelRefreshSchedule | None = None,
    ) -> None:
        self._lane_id = lane_id
        self._read = read_receipts or _projection_receipts
        self._schedule = schedule or load_schedule()
        self._decider = HandlerLaneRefreshSchedule(self._schedule)

    def handle(self, request: ModelRuntimeTick) -> ModelLaneRefreshCommand | None:
        sch = self._schedule
        local = request.now.astimezone(ZoneInfo(sch.timezone)).time()
        if not sch.window_start <= local <= sch.window_end:
            return None  # no refresh can be due outside the window: do not read
        decision = self._decider.handle(
            ModelLaneRefreshDecisionRequest(
                lane_id=self._lane_id,
                now=request.now,
                receipts=self._read(self._lane_id),
            )
        )
        return decision.command


__all__: list[str] = [
    "DEFAULT_LANE_ID",
    "HandlerLaneRefreshSchedule",
    "HandlerLaneRefreshTick",
    "LaneReceiptBindingError",
    "load_schedule",
    "open_projection_reader",
]
