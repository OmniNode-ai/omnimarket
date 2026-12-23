# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the shared lab admission limits: the contract defaults, each overridden by the settings store (OMN-28225).

The defaults are ``settings.defaults.admit`` of the node_host_capability_compute contract; the override is the
settings store's record of overlay id ``node_host_capability_compute``. A declared store that does not answer, or
holds an invalid value, raises; it is never read as holding nothing. A process that declares no store keeps the
contract defaults.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from importlib import resources
from typing import TYPE_CHECKING, Any

import yaml

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.declared_source import (
    resolve_declared_overlay_store,
)
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayStoreUnansweredError,
)
from omnimarket.models.model_admit_bars import (
    ModelAdmitBars,
    ModelAdmitBarsOverlay,
    ModelAdmitBarsOverride,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

OVERLAY_ID = "node_host_capability_compute"


def contract_admit_defaults() -> dict[str, Any]:
    """The ``settings.defaults.admit`` block of the packaged node_host_capability_compute contract."""
    text = (
        resources.files(f"omnimarket.nodes.{OVERLAY_ID}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return dict(yaml.safe_load(text)["settings"]["defaults"]["admit"])


def _declared(environ: Mapping[str, str]) -> ProtocolOverlayStore | None:
    try:
        return resolve_declared_overlay_store(environ)
    except OSError:
        raise
    except (
        Exception
    ) as exc:  # any wiring failure is one fact: the declared store did not answer
        raise NodeOverlayStoreUnansweredError(
            f"{OVERLAY_ID}: the declared settings store could not be built "
            f"({type(exc).__name__})",
            overlay_id=OVERLAY_ID,
        ) from None


def load_admit_bars(
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> ModelAdmitBars:
    """The limits in force."""
    env = os.environ if environ is None else environ
    stored = load_store_setting(
        OVERLAY_ID,
        ModelAdmitBarsOverlay,
        env,
        store=_declared(env) if store is None else store,
        default=ModelAdmitBarsOverlay(admit=ModelAdmitBarsOverride()),
    )
    override = stored.admit.model_dump(exclude_none=True)
    return ModelAdmitBars.model_validate({**contract_admit_defaults(), **override})


__all__ = ["OVERLAY_ID", "contract_admit_defaults", "load_admit_bars"]
