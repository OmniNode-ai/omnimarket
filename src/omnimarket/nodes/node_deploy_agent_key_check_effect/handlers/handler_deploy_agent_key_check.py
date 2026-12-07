# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Answers the one-way check value of the signing key the deploy agent expects (OMN-24413).

The key is read from the environment variable the overlay names (the runtime fills it from the secret store), then from
the injected secret store's folder and key the overlay names (OMN-19998). Only its
check value is returned: the key is in no result, no detail and no log line. A variable that is not set is a typed
refusal, never a guess.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from omnimarket.handlers.delegation_scenario_settings import (
    ProtocolSettingStore,
    SecretStoreSettingsReader,
)
from omnimarket.models.model_deploy_agent_key_check import (
    ModelDeployAgentKeyCheckRequest,
    ModelDeployAgentKeyCheckResult,
    key_check_value,
)
from omnimarket.nodes.node_deploy_agent_key_check_effect.overlay import (
    DEFAULT_AGENT_KEY_FOLDER,
    ModelDeployAgentKeyCheckOverlay,
    load_overlay,
)


class HandlerDeployAgentKeyCheck:
    """Reads the deploy agent's expected key by reference and answers its check value."""

    def __init__(
        self,
        overlay: ModelDeployAgentKeyCheckOverlay | None = None,
        environ: Mapping[str, str] | None = None,
        settings_store: ProtocolSettingStore | None = None,
    ) -> None:
        self._settings_store = settings_store
        self._configured_overlay = overlay
        self._environ: Mapping[str, str] = (
            environ if environ is not None else os.environ
        )

    @property
    def _overlay(self) -> ModelDeployAgentKeyCheckOverlay:
        if self._configured_overlay is None:
            self._configured_overlay = load_overlay()
        return self._configured_overlay

    async def _resolve_secret(self, overlay: ModelDeployAgentKeyCheckOverlay) -> str:
        """The key: the environment first, then the injected secret store's folder and key the overlay names (OMN-19998)."""
        name = overlay.agent_key_secret_env
        value = self._environ.get(name, "")
        if value:
            return value
        store = self._settings_store
        if store is None and (
            overlay.agent_key_secret_folder or overlay.agent_key_secret_key
        ):
            # The runtime builds this handler with no store: an overlay that names a store location opts in to the real reader.
            store = SecretStoreSettingsReader()
        if store is None:
            return ""
        stored = await store.read(
            overlay.agent_key_secret_folder or DEFAULT_AGENT_KEY_FOLDER,
            overlay.agent_key_secret_key or name,
        )
        return stored.get_secret_value() if stored is not None else ""

    async def handle(
        self, request: ModelDeployAgentKeyCheckRequest
    ) -> ModelDeployAgentKeyCheckResult:
        overlay = self._overlay
        secret = await self._resolve_secret(overlay)
        if not secret:
            return ModelDeployAgentKeyCheckResult(
                correlation_id=request.correlation_id,
                status="refused",
                detail=(
                    "the secret named by the overlay is not set, so the deploy agent's key check value cannot be served"
                )[: overlay.detail_max_chars],
            )
        return ModelDeployAgentKeyCheckResult(
            correlation_id=request.correlation_id,
            status="served",
            key_check=key_check_value(secret),
            detail="key check value of the deploy agent's key"[
                : overlay.detail_max_chars
            ],
        )
