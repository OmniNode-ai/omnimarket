# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Apply provider quota to Claude GLM through its declared agent route."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from omnimarket.enums.enum_harness_rung_refusal import EnumHarnessRungRefusal
from omnimarket.events.provider_quota import (
    EnumProviderQuotaSource,
    ModelProviderQuotaObserved,
)
from omnimarket.inference.provider_quota_observation import (
    ProtocolProviderQuotaObservationSink,
    build_quota_observation,
)
from omnimarket.inference.provider_quota_policy import classify_quota_response
from omnimarket.inference.provider_quota_state import (
    ModelProviderQuotaSnapshot,
    endpoint_is_metered,
    quota_block_for_backend,
)
from omnimarket.models.delegation.wire.model_bifrost_delegation_config import (
    EnumDelegationHarness,
    ModelDelegationBackendConfig,
)
from omnimarket.models.model_harness_backend_call import ModelHarnessRunReceipt

logger = logging.getLogger(__name__)


class HandlerHarnessQuota:
    """Use the declared child endpoint and reference name. Never resolve a key."""

    def __init__(
        self,
        *,
        agents: Mapping[str, Mapping[str, Any]],
        snapshot: Callable[[], ModelProviderQuotaSnapshot],
        sink: ProtocolProviderQuotaObservationSink,
        source: EnumProviderQuotaSource,
    ) -> None:
        self._agent = agents.get(EnumDelegationHarness.CLAUDE_GLM.value, {})
        self._snapshot = snapshot
        self._sink = sink
        self._source = source

    def _route(self) -> tuple[str, str]:
        url = self._agent.get("env", {}).get("ANTHROPIC_BASE_URL")
        refs = self._agent.get("secret_env", {})
        names = [
            refs[key]
            for key in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY")
            if key in refs
        ]
        if (
            not isinstance(url, str)
            or not endpoint_is_metered(url)
            or len(names) != 1
            or not isinstance(names[0], str)
            or not names[0].strip()
        ):
            raise ValueError("No single metered GLM route")
        return url, names[0]

    async def handle(
        self,
        backend: ModelDelegationBackendConfig,
        observed: Sequence[ModelProviderQuotaObserved],
    ) -> EnumHarnessRungRefusal | None:
        if backend.harness is not EnumDelegationHarness.CLAUDE_GLM:
            return None
        try:
            if not backend.model_name:
                return EnumHarnessRungRefusal.QUOTA_UNREADABLE
            url, ref = self._route()
            snapshot = await asyncio.to_thread(self._snapshot)
            if not snapshot.readable:
                return EnumHarnessRungRefusal.QUOTA_UNREADABLE
            for event in observed:
                snapshot = snapshot.with_observation(event)
            if quota_block_for_backend(
                snapshot,
                endpoint_url=url,
                api_key_ref=ref,
                model_name=backend.model_name,
            ):
                return EnumHarnessRungRefusal.PROVIDER_QUOTA
        except Exception as exc:
            logger.warning("Harness quota unavailable (%s)", type(exc).__name__)
            return EnumHarnessRungRefusal.QUOTA_UNREADABLE
        return None

    def observe(
        self,
        backend: ModelDelegationBackendConfig,
        receipt: ModelHarnessRunReceipt,
        request_id: UUID,
    ) -> ModelProviderQuotaObserved | None:
        if (
            backend.harness is not EnumDelegationHarness.CLAUDE_GLM
            or not backend.model_name
            or not receipt.quota_code
            or not receipt.quota_message
        ):
            return None
        url, ref = self._route()
        now = datetime.now(UTC)
        # Normalize the provider refusal for classification only. Do not report an unobserved HTTP status.
        verdict = classify_quota_response(
            status_code=429,
            endpoint_url=url,
            body={
                "error": {"code": receipt.quota_code, "message": receipt.quota_message}
            },
            headers={},
            now=now,
        )
        event = build_quota_observation(
            tenant_id=None,
            endpoint_url=url,
            api_key_ref=ref,
            model_name=backend.model_name,
            succeeded=False,
            observed_at=now,
            latency_ms=int(receipt.wall_seconds * 1000),
            source=self._source,
            correlation_id=request_id,
            verdict=verdict,
        )
        if event is not None:
            try:
                self._sink.emit(event)
            except Exception as exc:
                logger.warning(
                    "Harness quota delivery unavailable (%s)", type(exc).__name__
                )
        return event
