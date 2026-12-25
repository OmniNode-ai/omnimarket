# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Publish one delegation bus probe request per interval, on the runtime tick.

handle takes the runtime tick and returns the delegation request every delegation node on the bus can serve, or None when
the interval is not due. The probe's prompt, task class and cadence are this node's contract (probe_schedule); the request's
correlation id carries its own issue time, which the judge node reads back. Nothing here names a host, a port or a model.
The request names the tenant declared for the lane, read from settings; with none declared the tick refuses once per interval.
"""

from __future__ import annotations

from datetime import UTC
from pathlib import Path

import yaml
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.config.settings import get_settings
from omnimarket.events.delegation import ModelDelegationRequest
from omnimarket.handlers.routing.customer_key_terminus import lane_chain_tenant_ids
from omnimarket.models.delegation_bus_probe import encode_probe_correlation_id

_CONTRACT_PATH = Path(__file__).parent.parent / "contract.yaml"


def _schedule(contract_path: Path) -> tuple[int, str, str]:
    raw = yaml.safe_load(contract_path.read_text(encoding="utf-8"))["probe_schedule"]
    interval = raw["probe_interval_seconds"]
    if not isinstance(interval, int) or interval <= 0:
        raise ValueError(
            f"{contract_path}: probe_schedule.probe_interval_seconds must be a positive integer"
        )
    return interval, str(raw["task_type"]), str(raw["prompt"])


def _lane_tenant() -> str:
    """The tenant declared for this lane: the runtime's own, else its one lane-chain tenant."""
    configured = get_settings().onex_tenant_id.strip()
    if configured:
        return configured
    declared = lane_chain_tenant_ids()
    if len(declared) == 1:
        return next(iter(declared))
    raise ValueError(
        "delegation bus probe not published: ONEX_TENANT_ID is unset and "
        f"ONEX_LANE_CHAIN_TENANT_IDS declares {len(declared)} tenants, not one; "
        "the delegation projection refuses a terminal with no tenant"
    )


class HandlerDelegationBusProbeTrigger:
    """One probe request per wall-clock interval of the tick."""

    def __init__(self, *, interval_seconds: int | None = None) -> None:
        interval, self._task_type, self._prompt = _schedule(_CONTRACT_PATH)
        self.interval_seconds = (
            interval_seconds if interval_seconds is not None else interval
        )
        # The only state is a throttle bucket; losing it on restart probes one interval early.
        self._last_bucket: int | None = None

    def handle(self, request: ModelRuntimeTick) -> ModelDelegationRequest | None:
        now = request.now.astimezone(UTC)
        bucket = int(now.timestamp()) // self.interval_seconds
        if self._last_bucket is not None and bucket <= self._last_bucket:
            return None
        self._last_bucket = bucket
        return ModelDelegationRequest.model_validate(
            {
                "prompt": self._prompt,
                "task_type": self._task_type,
                "source_session_id": "delegation-bus-probe",
                "correlation_id": encode_probe_correlation_id(now),
                "emitted_at": now,
                "tenant_id": _lane_tenant(),
            }
        )


__all__: list[str] = ["HandlerDelegationBusProbeTrigger"]
