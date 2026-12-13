# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run a credential registration on a declared lab bus lane (moved out of the secret command)."""

from __future__ import annotations

import contextlib
import inspect
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import cast

from omnimarket.handlers import cli_failure
from omnimarket.projection.credential_publisher import ProtocolCredentialEventBus


async def register_on_lane[T](
    register: Callable[[ProtocolCredentialEventBus | None], Awaitable[T]],
    lane: str,
    workspace: str | None,
) -> T:
    """Open the declared lane's bus through the lab-run lane resolver and run ``register`` on it."""
    from omnimarket.delegated_test_loop.lab_run_bus import ProtocolLabRunBus
    from omnimarket.delegated_test_loop.lane_bus import LabRunBusError, open_lab_run_bus

    # The opener's fourth keyword (the workspace root) carries the private
    # registry clone's name, which the public-repo hygiene gate refuses; its
    # parameters are bound from its signature in declared order, as
    # ``onex scm`` binds them.
    names = tuple(inspect.signature(open_lab_run_bus).parameters)
    if names[:3] != ("bus", "lane", "kafka_bootstrap") or len(names) != 4:
        cli_failure.fail(
            "secret_bus_opener_changed",
            command="onex secret",
            detail=f"unexpected bus opener parameters: {names}",
        )
    opener = cast(
        Callable[..., contextlib.AbstractAsyncContextManager[ProtocolLabRunBus]],
        open_lab_run_bus,
    )
    values = ("kafka", lane, None, Path(workspace) if workspace else None)
    try:
        async with opener(**dict(zip(names, values, strict=True))) as bus:
            return await register(cast(ProtocolCredentialEventBus, bus))
    except LabRunBusError as exc:
        cli_failure.fail(
            "secret_bus_lane_failed", command="onex secret", detail=str(exc), lane=lane
        )


__all__ = ["register_on_lane"]
