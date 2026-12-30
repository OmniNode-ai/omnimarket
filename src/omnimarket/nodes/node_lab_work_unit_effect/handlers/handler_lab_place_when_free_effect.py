# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Place a unit, and while the only refusals will pass, judge it again (OMN-21470).

The wait bound is read from the settings store at the folder and key the node contract declares under ``unit_wait``.
No bound stored or readable: the first answer stands and says so.
"""

from __future__ import annotations

import asyncio
import logging
import time
from importlib import resources
from typing import Any, Literal

import yaml
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from pydantic import BaseModel, ConfigDict

from omnimarket.handlers.delegation_scenario_settings import (
    SecretStoreSettingsReader,
)
from omnimarket.models.model_lab_pool_place import ModelPlacement
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_place_when_free import (
    ModelLabPlaceWhenFreeRequest,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols.protocol_lab_placement_source import (
    ProtocolLabPlacementSource,
)

logger = logging.getLogger(__name__)

#: Construction reads nothing; a read logs in through the host's own store identity.
_STORE_READER = SecretStoreSettingsReader()
#: The container key of the source. Typed open: the container takes a protocol, which mypy refuses as ``type[...]``.
_SOURCE_KEY: Any = ProtocolLabPlacementSource


class _BoundSetting(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    folder: str
    key: str


def _bound_setting() -> _BoundSetting:
    contract = resources.files("omnimarket.nodes.node_lab_work_unit_effect")
    document = yaml.safe_load(contract.joinpath("contract.yaml").read_text("utf-8"))
    return _BoundSetting.model_validate(document["unit_wait"]["bound_setting"])


class HandlerLabPlaceWhenFreeEffect:
    """EFFECT handler: the lab-work caller's placement, waited for within the stored bound."""

    def __init__(self, container: ModelONEXContainer) -> None:
        # The source is resolved when a unit is placed, so the runtime can build the handler from the container alone.
        self._container = container

    @classmethod
    async def over(
        cls, source: ProtocolLabPlacementSource, **fields: object
    ) -> ModelPlacement:
        """Place the unit ``fields`` state over what ``source`` hears: the caller's entry (`onex lab-work run`)."""
        container = ModelONEXContainer()
        await container.service_registry.register_instance(_SOURCE_KEY, source)
        handler = cls(container)
        return await handler.handle(ModelLabPlaceWhenFreeRequest.model_validate(fields))

    @property
    def handler_type(self) -> Literal["NODE_HANDLER"]:
        return "NODE_HANDLER"

    @property
    def handler_category(self) -> Literal["EFFECT"]:
        return "EFFECT"

    async def handle(self, request: ModelLabPlaceWhenFreeRequest) -> ModelPlacement:
        source: ProtocolLabPlacementSource = self._container.get_service(_SOURCE_KEY)
        stated = request.model_dump(
            exclude={"window_seconds", "cadence_seconds", "wait"}
        )
        await source.collect(request.window_seconds)
        heard = len(source.advertisements())
        placement = source.place(**stated)
        if not (request.wait and placement.worth_waiting):
            return placement
        setting = _bound_setting()
        bound = await self._stored_bound(setting)
        if bound is None:
            return _with_detail(
                placement,
                f"no unit wait bound is stored or readable ({setting.folder}{setting.key}): "
                "answered at once",
            )
        logger.warning(
            "%s\nlab-work: a host refuses only for now; judging again on new "
            "advertisements, waiting up to %gs",
            placement.describe(),
            bound,
        )
        started = time.monotonic()
        while (
            placement.worth_waiting and (left := bound - time.monotonic() + started) > 0
        ):
            await asyncio.sleep(min(request.cadence_seconds, left))
            count = len(source.advertisements())
            if count > heard:
                heard = count
                placement = source.place(**stated)
        if placement.placed:
            return placement
        return _with_detail(
            placement,
            f"waited {time.monotonic() - started:.0f}s for a free host; "
            f"the wait bound is {bound:g}s",
        )

    async def _stored_bound(self, setting: _BoundSetting) -> float | None:
        try:
            secret = await _STORE_READER.read(setting.folder, setting.key)
            value = None if secret is None else float(secret.get_secret_value())
        except Exception as exc:
            logger.warning("unit wait bound not read: %s", type(exc).__name__)
            return None
        return value if value is not None and value > 0 else None


def _with_detail(placement: ModelPlacement, line: str) -> ModelPlacement:
    detail = "\n".join(part for part in (placement.detail, line) if part)
    return placement.model_copy(update={"detail": detail})


__all__ = ["HandlerLabPlaceWhenFreeEffect"]
