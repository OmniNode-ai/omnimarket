# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read each provider's public price list when it is due, and keep it (OMN-26688 AC20).

The runtime tick arrives every second and almost always finds nothing due. The time of the
next read is therefore looked at first, and it is moved on before any work starts, so that
no failure, not even an unexpected one, repeats with the next tick.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from importlib import resources

import yaml
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.handlers.model_catalog import catalog_config, stated_number
from omnimarket.handlers.routing.byok_model_listing import ModelByokModelListing
from omnimarket.models.schedule_trigger.model_schedule_trigger import (
    ModelScheduleRunEvent,
)
from omnimarket.nodes.node_provider_price_refresh_effect.container.container_provider_price_refresh import (
    PROVIDER_PRICE_STORE,
    READ_PUBLIC_LIST,
)
from omnimarket.nodes.node_provider_price_refresh_effect.models import (
    ModelProviderListedPrice,
    ModelProviderPriceRefreshConfig,
    ModelProviderPriceStoreRequest,
)
from omnimarket.nodes.node_provider_price_refresh_effect.protocols.protocol_provider_price_store import (
    ProtocolProviderPriceStore,
)

logger = logging.getLogger(__name__)

_CONFIG = ModelProviderPriceRefreshConfig.model_validate(
    yaml.safe_load(
        resources.files("omnimarket.nodes.node_provider_price_refresh_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )["config"]["provider_price_refresh"]
)
_INTERVAL = timedelta(seconds=_CONFIG.run_interval_seconds)
_RETRY = timedelta(seconds=_CONFIG.retry_seconds)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _is_due(at: datetime, now: datetime) -> bool:
    """Also true for a time that no read can have set: the clock was once ahead."""
    return not now < at <= now + _INTERVAL + _RETRY


def _listed_prices(
    listing: ModelByokModelListing,
) -> tuple[ModelProviderListedPrice, ...]:
    """The prices as decimals; one that is no finite number of 0 or more is left empty."""
    return tuple(
        ModelProviderListedPrice(
            model_id=model.id,
            input_usd_per_million=stated_number(model.input_usd_per_million),
            output_usd_per_million=stated_number(model.output_usd_per_million),
            context_tokens=model.context_tokens,
            max_output_tokens=model.max_output_tokens,
        )
        for model in listing.models
    )


class HandlerProviderPriceRefresh:
    """The runtime keeps one of it, whose memory holds the times of the next reads."""

    store: ProtocolProviderPriceStore = PROVIDER_PRICE_STORE
    read_list: Callable[[str], ModelByokModelListing] = staticmethod(READ_PUBLIC_LIST)
    clock: Callable[[], datetime] = staticmethod(_utc_now)

    _reading = threading.Lock()
    #: No tick before this time does anything.
    _next_at: datetime | None = None
    #: When each provider's list is due; None until the table was asked.
    _due: dict[str, datetime] | None = None

    def handle(self, request: ModelRuntimeTick) -> ModelScheduleRunEvent | None:
        """The run event of a read, or None for a tick that finds nothing due."""
        now = self.clock()
        if self._next_at is not None and not _is_due(self._next_at, now):
            return None
        if not self._reading.acquire(blocking=False):
            return None
        try:
            failures = self._refresh(now)
        finally:
            self._reading.release()
        if failures is None:
            return None
        if failures:
            logger.warning("Provider prices were not all renewed: %s", failures)
        else:
            logger.info("Provider prices renewed; next read at %s", self._next_at)
        return ModelScheduleRunEvent(
            job_id=_CONFIG.job_id,
            node_name="node_provider_price_refresh_effect",
            tick_id=str(request.tick_id),
            scheduled_for=request.now,
            fired_at=now,
            outcome="failed" if failures else "completed",
            detail="; ".join(f"{name}: {why}" for name, why in failures.items()),
        )

    def _refresh(self, now: datetime) -> dict[str, str] | None:
        """Read and keep what is due. What failed, by name; None when nothing was due."""
        self._next_at = now + _RETRY
        settings = catalog_config()["provider_listing"]
        if self._due is None:
            known = self.store.handle(ModelProviderPriceStoreRequest(read_at=now))
            if known.refused:
                return known.refused
            newest = known.newest_reads
            self._due = {
                name: newest[name] + _INTERVAL if name in newest else now
                for name in settings["public"]
            }
        due = [name for name, at in self._due.items() if _is_due(at, now)]
        self._due.update(dict.fromkeys(due, self._next_at))
        failures: dict[str, str] = {}
        lists: dict[str, tuple[ModelProviderListedPrice, ...]] = {}
        for name in due:
            refused: str
            try:
                listing = self.read_list(name)
                if listing.outcome == "listed" and listing.models:
                    lists[name] = _listed_prices(listing)
                    continue
                refused = listing.outcome if listing.outcome != "listed" else "empty"
            except Exception as exc:  # One odd answer must not cost the other lists.
                refused = type(exc).__name__
            failures[name] = str(settings["refused_words"].get(refused, refused))
        if lists:
            request = ModelProviderPriceStoreRequest(read_at=now, lists=lists)
            failures |= self.store.handle(request).refused
        renewed = lists.keys() - failures.keys()
        self._due.update(dict.fromkeys(renewed, now + _INTERVAL))
        self._next_at = min(self._due.values())
        return failures if due else None


__all__ = ["HandlerProviderPriceRefresh"]
