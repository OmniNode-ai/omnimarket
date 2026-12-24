# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ask the serving unit about one failed check attempt and return one shadow record.

Every failure, from the overlay to the response body, is a refused record; ``handle`` does not raise it.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import httpx
from pydantic import BaseModel, ConfigDict, StrictFloat, StrictInt

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayNotFoundError,
)
from omnimarket.models.ci_red_shadow import (
    EnumCiRedShadowDecider,
    EnumCiRedTrialClass,
    ModelCiRedShadowRecord,
    ModelCiRedShadowRequest,
)
from omnimarket.nodes.node_ci_red_decision_shadow_effect.models import (
    EnumCiRedShadowRefusal,
    ModelCiRedDecisionShadowOverlay,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

NODE_NAME = "node_ci_red_decision_shadow_effect"
#: What a record holds when no overlay names an adapter or a threshold.
UNBOUND_ADAPTER = "unbound"
UNBOUND_THRESHOLD = 1.0


class _UnitAnswer(BaseModel):
    """The serving unit's response body."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    adapter_sha: str
    probabilities: dict[EnumCiRedTrialClass, StrictFloat | StrictInt]

    def is_distribution(self) -> bool:
        values = self.probabilities.values()
        return (
            set(self.probabilities) == set(EnumCiRedTrialClass)
            and all(math.isfinite(v) and 0.0 <= v <= 1.0 for v in values)
            and math.isclose(sum(values), 1.0, abs_tol=1e-6)
        )


def _record(
    request: ModelCiRedShadowRequest,
    *,
    overlay: ModelCiRedDecisionShadowOverlay | None,
    latency_ms: int | None,
    probabilities: dict[EnumCiRedTrialClass, float] | None = None,
    refusal: EnumCiRedShadowRefusal | None = None,
) -> ModelCiRedShadowRecord:
    adapter_sha = overlay.adapter_sha if overlay else UNBOUND_ADAPTER
    threshold = overlay.threshold if overlay else UNBOUND_THRESHOLD
    answer = probabilities or {}
    predicted = max(answer, key=lambda c: answer[c]) if answer else None
    key = json.dumps([*request.attempt_key(), adapter_sha], separators=(",", ":"))
    return ModelCiRedShadowRecord(
        repo=request.repo,
        pr=request.pr,
        head_sha=request.head_sha,
        check_name=request.check_name,
        job_id=request.job_id,
        run_attempt=request.run_attempt,
        record_key=hashlib.sha256(key.encode()).hexdigest(),
        adapter_sha=adapter_sha,
        decider=EnumCiRedShadowDecider.REFUSED
        if refusal
        else EnumCiRedShadowDecider.MODEL,
        predicted_class=predicted,
        probabilities=answer,
        threshold=threshold,
        confident=predicted is not None and answer[predicted] >= threshold,
        refusal_reason=refusal.value if refusal else None,
        latency_ms=latency_ms,
        emitted_at=datetime.now(UTC),
    )


class HandlerCiRedDecisionShadow:
    #: ``None`` is the real network, the process environment and the store it declares; a test sets them.
    transport: httpx.BaseTransport | None = None
    environ: Mapping[str, str] | None = None
    store: ProtocolOverlayStore | None = None

    def handle(self, request: ModelCiRedShadowRequest) -> ModelCiRedShadowRecord:
        try:
            overlay = load_store_setting(
                NODE_NAME,
                ModelCiRedDecisionShadowOverlay,
                self.environ,
                store=self.store,
            )
        except NodeOverlayNotFoundError:
            return _record(
                request,
                overlay=None,
                latency_ms=None,
                refusal=EnumCiRedShadowRefusal.OVERLAY_UNBOUND,
            )
        except Exception:  # any other load failure is one fact: no usable overlay
            return _record(
                request,
                overlay=None,
                latency_ms=None,
                refusal=EnumCiRedShadowRefusal.OVERLAY_INVALID,
            )
        started = time.monotonic()
        answer = self._ask(overlay, request)
        latency_ms = max(0, round((time.monotonic() - started) * 1000))
        if isinstance(answer, EnumCiRedShadowRefusal):
            return _record(
                request, overlay=overlay, latency_ms=latency_ms, refusal=answer
            )
        return _record(
            request, overlay=overlay, latency_ms=latency_ms, probabilities=answer
        )

    def _ask(
        self,
        overlay: ModelCiRedDecisionShadowOverlay,
        request: ModelCiRedShadowRequest,
    ) -> dict[EnumCiRedTrialClass, float] | EnumCiRedShadowRefusal:
        body = {
            "adapter_sha": overlay.adapter_sha,
            "adapter_path": overlay.adapter_path,
            "state": json.dumps(request.model_dump(mode="json"), sort_keys=True),
        }
        try:
            with httpx.Client(
                transport=self.transport,
                timeout=overlay.request_timeout_s,
                trust_env=False,
                follow_redirects=False,
            ) as client:
                response = client.post(overlay.endpoint_url, json=body)
        except httpx.TimeoutException:
            return EnumCiRedShadowRefusal.TIMED_OUT
        except httpx.TransportError:
            return EnumCiRedShadowRefusal.UNIT_UNREACHABLE
        except Exception:  # the caller is never raised to
            return EnumCiRedShadowRefusal.UNEXPECTED_ERROR
        if response.status_code != httpx.codes.OK:
            return EnumCiRedShadowRefusal.UNIT_ERROR
        try:
            unit = _UnitAnswer.model_validate_json(response.content)
        except ValueError:
            return EnumCiRedShadowRefusal.INVALID_RESPONSE
        if not unit.is_distribution():
            return EnumCiRedShadowRefusal.INVALID_RESPONSE
        if unit.adapter_sha != overlay.adapter_sha:
            return EnumCiRedShadowRefusal.ADAPTER_MISMATCH
        return {label: float(value) for label, value in unit.probabilities.items()}


__all__ = ["HandlerCiRedDecisionShadow"]
