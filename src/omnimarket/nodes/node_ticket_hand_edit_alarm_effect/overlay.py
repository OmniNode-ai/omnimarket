# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Settings of the ticket hand-edit alarm effect, read at evaluation time.

Defaults are the contract's ``settings_defaults``. The settings store's document for this node, when the process's
bootstrap inputs name a store and it holds one, overrides them key by key. No settings file is read. A store that does not
answer refuses; one that holds no record leaves the defaults. Nothing reads the store while the runtime wires the node.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml
from omnibase_spi.protocols.storage import ProtocolOverlayStore
from pydantic import ValidationError

from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.handlers.overlay_store.reader_store import (
    OverlayAbsentFromStoreError,
    StoreOverlayReader,
)
from omnimarket.handlers.overlay_store.store_wiring import (
    KIND_INPUT,
    build_overlay_store,
    environ_secrets,
)
from omnimarket.models.overlay_documents.model_ticket_hand_edit_alarm_overlay import (
    ModelTicketHandEditAlarmOverlay,
)
from omnimarket.nodes.node_ticket_hand_edit_alarm_effect.models import (
    ModelTicketHandEditSettings,
)

OVERLAY_ID = NODE_NAME = "node_ticket_hand_edit_alarm_effect"
_CONTRACT = Path(__file__).with_name("contract.yaml")


def env_store(environ: Mapping[str, str] | None = None) -> ProtocolOverlayStore | None:
    """The store the bootstrap inputs name, or ``None`` when they name no kind (the contract defaults then hold)."""
    env = os.environ if environ is None else environ
    if not env.get(KIND_INPUT, "").strip():
        return None
    return build_overlay_store(env, fetch_secrets=environ_secrets(env))


def _stored_document(store: ProtocolOverlayStore) -> dict[str, object]:
    async def read() -> dict[str, object]:
        try:
            return dict(await StoreOverlayReader(store).read_document(OVERLAY_ID))
        except OverlayAbsentFromStoreError:
            return {}

    try:
        # A fresh loop on its own thread: the caller may already be inside a running loop.
        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, read()).result()
    except (
        Exception
    ) as exc:  # any backend failure is one fact: the store did not answer
        raise NodeOverlayError(
            f"{OVERLAY_ID}: the settings store did not answer ({type(exc).__name__})"
        ) from None


def load_settings(
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> ModelTicketHandEditSettings:
    """The contract defaults, each overridden by the store's value; a store that fails or holds an invalid value raises ``NodeOverlayError``."""
    settings = contract_defaults()
    store = store if store is not None else env_store(environ)
    if store is not None:
        try:
            stored = ModelTicketHandEditAlarmOverlay.model_validate(
                _stored_document(store)
            )
        except ValidationError as exc:
            fields = sorted(
                {".".join(str(part) for part in err["loc"]) for err in exc.errors()}
            )
            raise NodeOverlayError(
                f"settings store overlay {OVERLAY_ID} is invalid (ValidationError): fields {fields}"
            ) from None
        settings.update(
            stored.model_dump(exclude={"schema_version"}, exclude_none=True)
        )
    try:
        return ModelTicketHandEditSettings.model_validate(settings)
    except ValidationError as exc:
        fields = sorted(
            {".".join(str(part) for part in err["loc"]) for err in exc.errors()}
        )
        raise NodeOverlayError(
            f"{OVERLAY_ID}: the settings are invalid (ValidationError): fields {fields}"
        ) from None


def contract_defaults() -> dict[str, object]:
    """The ``settings_defaults`` block of this node's packaged contract."""
    raw = yaml.safe_load((_CONTRACT).read_text(encoding="utf-8"))
    return dict(raw["settings_defaults"])


__all__ = ["NODE_NAME", "OVERLAY_ID", "contract_defaults", "env_store", "load_settings"]
