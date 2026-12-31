# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The container as onex-api fills it: what the API hands in, then the handlers (OMN-28737)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Request, Response
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_core.utils.util_run_coro_sync import run_coro_sync

from omnimarket.nodes.node_key_to_computer_effect.handlers.handler_key_lock import (
    HandlerKeyLock,
)
from omnimarket.nodes.node_key_to_computer_effect.handlers.handler_key_to_computer import (
    HandlerKeyToComputerAnswer,
    HandlerKeyToComputerCollect,
    HandlerKeyToComputerShow,
    HandlerKeyToComputerStart,
)
from omnimarket.nodes.node_key_to_computer_effect.handlers.handler_key_to_computer_api import (
    HandlerKeyToComputerApi,
)
from omnimarket.nodes.node_key_to_computer_effect.models.model_key_to_computer import (
    ModelKeyToComputerLimits,
    ModelKeyToComputerState,
    ModelKeyToComputerSwitch,
)
from omnimarket.nodes.node_key_to_computer_effect.protocols.protocol_key_to_computer_handlers import (
    ANSWER_REQUEST,
    COLLECT_KEY,
    HOST,
    KEY_LOCK,
    SHOW_REQUEST,
    START_REQUEST,
)
from omnimarket.nodes.node_key_to_computer_effect.protocols.protocol_key_to_computer_host import (
    ProtocolKeyToComputerHost,
)
from tests.nodes.node_key_to_computer_effect.support import LIMITS, Host, sign_in


def build_container(
    host: ProtocolKeyToComputerHost, limits: ModelKeyToComputerLimits
) -> ModelONEXContainer:
    container = ModelONEXContainer()

    def hold(interface: type[Any], instance: object) -> None:
        run_coro_sync(
            container.service_registry.register_instance(
                interface=interface, instance=instance
            )
        )

    hold(HOST, host)
    hold(ModelKeyToComputerLimits, limits)
    hold(KEY_LOCK, HandlerKeyLock())
    hold(START_REQUEST, HandlerKeyToComputerStart(container))
    hold(ANSWER_REQUEST, HandlerKeyToComputerAnswer(container))
    hold(COLLECT_KEY, HandlerKeyToComputerCollect(container))
    hold(SHOW_REQUEST, HandlerKeyToComputerShow(container))
    return container


SWITCHED_ON = "environment: dev\n"


def switched(
    host: Host, folder: Path, text: str | None = SWITCHED_ON
) -> tuple[HandlerKeyToComputerApi, ModelKeyToComputerState]:
    """The API after its start with this text in the switch file; ``None``: no file."""
    switch = folder / "switch.yaml"
    if text is not None:
        switch.write_text(text, encoding="utf-8")
    api = HandlerKeyToComputerApi(build_container(host, LIMITS))
    return api, api.handle(ModelKeyToComputerSwitch(overlay_file=str(switch)))


def served(
    api: HandlerKeyToComputerApi, account: str, cloud_key: Sequence[Any] = ()
) -> httpx.AsyncClient:
    """The router in an app whose middleware stands for onex-api's checked sign-in."""
    app = FastAPI()

    @app.middleware("http")
    async def signed_in(
        request: Request, go_on: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request.state.tenant_id = account
        if "authorization" in request.headers:
            request.state.oidc_claims = sign_in()
        return await go_on(request)

    app.include_router(api.router(cloud_key=cloud_key, person=[], responses={}))
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://api")
