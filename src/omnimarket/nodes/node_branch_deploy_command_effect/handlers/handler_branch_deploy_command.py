# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Publish the deploy agent's signed rebuild command on the bus.

``HandlerBranchDeployCommand`` builds the wire envelope from a typed request and the overlay, signs it with the
secret the overlay names from the environment, and publishes it to the topic the contract declares for the deploy
agent's rebuild command. It never runs a trigger script, env file or ssh key: the runtime image holds none of
those. A missing signing key is a typed refusal; a publish error is a typed failure.

When the overlay sets ``check_agent_key``, the handler asks node_deploy_agent_key_check_effect for the deploy agent's key
check value before it publishes and compares it with the check value of its own signing key (OMN-24396, OMN-24413). The
deploy agent throws a command signed with another key away without a job and without a word to the sender (2026-11-14:
the dev recovery's first command was lost that way), so a key that differs, or a check value the node did not serve, is a
typed refusal and nothing is published; a mismatch names both check values in typed result fields (never a key). An
overlay that does not set it publishes as before and says so in the result detail.

The standalone entry can resolve the signing key from the effective overlay's signing_key_store block (OMN-24611).
It reads that store once if the signing variable is unset or verify_env_key requires a comparison with the
environment key. An explicit store refusal or a mismatch ends the command before publish. With no explicit reader
the handler keeps the environment-first lookup and the host store fallback where the caller supplies one.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import yaml
from omnibase_spi.protocols.storage import ProtocolOverlayStore
from pydantic import ValidationError

from omnimarket.handlers.delegation_scenario_settings import ProtocolSettingStore
from omnimarket.handlers.overlay_store.declared_source import (
    resolve_declared_overlay_store,
)
from omnimarket.handlers.overlay_store.reader_store import (
    OverlayAbsentFromStoreError,
    StoreOverlayReader,
)
from omnimarket.models.model_deploy_agent_key_check import (
    key_check_value,
)
from omnimarket.nodes.node_branch_deploy_command_effect.adapters.adapter_agent_key_check_node import (
    AgentKeyCheckNodeReader,
)
from omnimarket.nodes.node_branch_deploy_command_effect.models.model_branch_deploy_command import (
    ModelBranchDeployCommandRequest,
    ModelBranchDeployCommandResult,
)
from omnimarket.nodes.node_branch_deploy_command_effect.overlay import (
    DEFAULT_HMAC_SECRET_FOLDER,
    NODE_NAME,
    ModelBranchDeployCommandOverlay,
    ModelSigningKeyStoreOverlay,
    load_overlay,
)
from omnimarket.nodes.node_branch_deploy_command_effect.protocols.protocol_agent_key_check import (
    ProtocolAgentKeyCheck,
)
from omnimarket.nodes.node_branch_deploy_command_effect.protocols.protocol_signing_key import (
    ProtocolSigningKey,
)
from omnimarket.nodes.node_deploy_agent_key_check_effect.handlers.handler_deploy_agent_key_check import (
    HandlerDeployAgentKeyCheck,
)

_CONTRACT = Path(__file__).resolve().parent.parent / "contract.yaml"


def _load_contract() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(_CONTRACT.read_text())
    return loaded


def load_command_topic() -> str:
    """The one topic the contract declares for the deploy agent's rebuild command."""
    topics = _load_contract()["event_bus"]["publish_topics"]
    matching = [
        str(t) for t in topics if str(t).endswith("deploy.rebuild-requested.v1")
    ]
    (topic,) = matching
    return topic


def _sign_envelope(envelope: dict[str, Any], secret: str) -> dict[str, Any]:
    """Sign the envelope with the deploy agent's shared secret (sorted, compact JSON)."""
    body = {k: v for k, v in envelope.items() if k != "_signature"}
    raw = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    return {
        **body,
        "_signature": hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest(),
    }


class HandlerBranchDeployCommand:
    """Signs the rebuild command and publishes it to the deploy agent over the bus."""

    def __init__(
        self,
        event_bus: Any,
        overlay: ModelBranchDeployCommandOverlay | None = None,
        environ: Mapping[str, str] | None = None,
        key_check_reader: ProtocolAgentKeyCheck | None = None,
        settings_store: ProtocolSettingStore | None = None,
        overlay_store: ProtocolOverlayStore | None = None,
        signing_key_reader: ProtocolSigningKey | None = None,
        signing_key_reader_factory: Callable[
            [ModelSigningKeyStoreOverlay], ProtocolSigningKey
        ]
        | None = None,
    ) -> None:
        self._settings_store = settings_store
        # The central settings store (OMN-24052). When given, every command reads this node's overlay from it first; the
        # overlay file given above is what the node reads only while the store holds no record of the overlay.
        self._overlay_store = overlay_store
        # The runtime builds this handler from its contract with the bus alone, so with no store given it resolves the
        # one its declared settings source names on the first command (OMN-24052).
        self._declared_store_resolved = False
        self._bus: Any = event_bus
        self._configured_key_check_reader = key_check_reader
        self._configured_signing_key_reader = signing_key_reader
        self._signing_key_reader_factory = signing_key_reader_factory
        self._configured_overlay = overlay
        self._environ: Mapping[str, str] = (
            environ if environ is not None else os.environ
        )
        self._topic = load_command_topic()

    @property
    def _overlay(self) -> ModelBranchDeployCommandOverlay:
        if self._configured_overlay is None:
            self._configured_overlay = load_overlay()
        return self._configured_overlay

    def _key_check_enabled(self, overlay: ModelBranchDeployCommandOverlay) -> bool:
        """True when the overlay asks for the key check or a reader was injected."""
        return (
            overlay.check_agent_key is True
            or self._configured_key_check_reader is not None
        )

    def _key_check_reader(self) -> ProtocolAgentKeyCheck:
        """The injected reader, else the key check node's handler reading the same environment as this handler."""
        if self._configured_key_check_reader is None:
            self._configured_key_check_reader = AgentKeyCheckNodeReader(
                HandlerDeployAgentKeyCheck(environ=self._environ),
                "branch-deploy-command",
            )
        return self._configured_key_check_reader

    def _refuse(
        self,
        request: ModelBranchDeployCommandRequest,
        overlay: ModelBranchDeployCommandOverlay,
        detail: str,
        *,
        signer_key_check: str = "",
        agent_key_check: str = "",
        store_key_check: str = "",
    ) -> ModelBranchDeployCommandResult:
        return ModelBranchDeployCommandResult(
            correlation_id=request.correlation_id,
            mode=request.mode,
            status="refused",
            detail=detail[: overlay.detail_max_chars],
            signer_key_check=signer_key_check,
            agent_key_check=agent_key_check,
            store_key_check=store_key_check,
        )

    async def _key_check_refusal(
        self,
        request: ModelBranchDeployCommandRequest,
        overlay: ModelBranchDeployCommandOverlay,
        secret: str,
    ) -> ModelBranchDeployCommandResult | None:
        """A refusal when the signing key is not shown to be the deploy agent's key, else None."""
        if not self._key_check_enabled(overlay):
            return None
        reading = await self._key_check_reader().read()
        if reading.status == "refused":
            return self._refuse(
                request,
                overlay,
                f"the deploy agent's key check value was not served ({reading.detail}), so the signing key was not "
                "checked; nothing was published",
            )
        mine = key_check_value(secret)
        if reading.key_check != mine:
            return self._refuse(
                request,
                overlay,
                f"the signing key does not match the deploy agent's key (signer check {mine}, agent check "
                f"{reading.key_check}); nothing was published",
                signer_key_check=mine,
                agent_key_check=reading.key_check,
            )
        return None

    def _build_envelope(
        self,
        request: ModelBranchDeployCommandRequest,
        overlay: ModelBranchDeployCommandOverlay,
    ) -> dict[str, Any]:
        if request.form == "code_ref_pin":
            return self._build_pin_envelope(request)
        envelope: dict[str, Any] = {
            "correlation_id": str(request.correlation_id),
            "requested_by": request.requested_by,
            "scope": overlay.scope,
            "runtime_lane": request.runtime_lane,
            "build_source": overlay.build_source,
            "git_ref": request.git_ref,
            "rollback": {
                "actor": request.rollback_actor,
                "reason": request.rollback_reason,
            },
        }
        if request.image_ref:
            envelope["image_ref"] = request.image_ref
        if request.overlay_ref:
            envelope["overlay_ref"] = request.overlay_ref
        # A tag-departure command carries the sibling repos' dev tags instead of a pull request number; the key
        # stays out of every command that has no sibling_tags, so existing commands publish byte-identically.
        if request.sibling_tags:
            envelope["sibling_tags"] = dict(request.sibling_tags)
        if request.form == "pr" and request.mode == "deploy":
            envelope["open_pr"] = (
                f"{request.repo}#{request.pr_number}@{request.git_ref}"
            )
        return envelope

    @staticmethod
    def _build_pin_envelope(
        request: ModelBranchDeployCommandRequest,
    ) -> dict[str, Any]:
        """The deploy agent's code-ref pin command: it carries no scope, build source or rollback cells."""
        envelope: dict[str, Any] = {
            "command": "code_ref_pin",
            "action": request.action,
            "correlation_id": str(request.correlation_id),
            "requested_by": request.requested_by,
            "runtime_lane": request.runtime_lane,
        }
        if request.action == "set":
            envelope.update(
                branch=request.branch,
                head=request.head,
                pr=request.pr,
                ticket=request.ticket,
                ttl_minutes=request.ttl_minutes,
            )
        return envelope

    async def _read_host_signing_key(
        self, overlay: ModelBranchDeployCommandOverlay, name: str
    ) -> str:
        if self._settings_store is None:
            return ""
        stored = await self._settings_store.read(
            overlay.hmac_secret_folder or DEFAULT_HMAC_SECRET_FOLDER,
            overlay.hmac_secret_key or name,
        )
        return stored.get_secret_value().strip() if stored is not None else ""

    async def _resolve_signing_key(
        self,
        request: ModelBranchDeployCommandRequest,
        overlay: ModelBranchDeployCommandOverlay,
        name: str,
    ) -> str | ModelBranchDeployCommandResult:
        env_key = self._environ.get(name, "").strip()
        config = overlay.signing_key_store
        if env_key and (config is None or not config.verify_env_key):
            return env_key

        reader = self._configured_signing_key_reader
        if (
            reader is None
            and config is not None
            and self._signing_key_reader_factory is not None
        ):
            reader = self._signing_key_reader_factory(config)
        if reader is None:
            return env_key or await self._read_host_signing_key(overlay, name)

        reading = await reader.read()
        if reading.status == "refused":
            if env_key:
                detail = (
                    "the signing key variable is set but the secret store did not return the dev key to check "
                    f"it against ({reading.detail}); nothing was published"
                )
            else:
                detail = (
                    "the signing key variable is not set and the secret store did not return it "
                    f"({reading.detail}); nothing was published"
                )
            return self._refuse(request, overlay, detail)

        stored_key = reading.key.get_secret_value().strip()
        if not env_key:
            return stored_key
        signer_check = key_check_value(env_key)
        store_check = key_check_value(stored_key)
        if signer_check == store_check:
            return env_key
        return self._refuse(
            request,
            overlay,
            f"the signing key in the environment is not the dev signing key of the store (signer check "
            f"{signer_check}, store check {store_check}); nothing was published",
            signer_key_check=signer_check,
            store_key_check=store_check,
        )

    def _store(self) -> ProtocolOverlayStore | None:
        """The injected store, else the one the declared settings source names, built once (the auto-wired path)."""
        if self._overlay_store is None and not self._declared_store_resolved:
            self._overlay_store = resolve_declared_overlay_store(self._environ)
            self._declared_store_resolved = True
        return self._overlay_store

    async def _resolve_overlay(
        self, request: ModelBranchDeployCommandRequest
    ) -> ModelBranchDeployCommandOverlay | ModelBranchDeployCommandResult:
        """Take this command's overlay from the settings store, or return the refusal that says why it cannot be.

        A store that holds the overlay wins over the file on every command, so a value set in the store is the next
        command's value with no deploy and no merge. A store that holds no record leaves the file in force (bootstrap).
        A store that does not answer, or holds a document the overlay model refuses, ends the command with nothing
        published: it never falls back to the file behind a store that is there.
        """
        try:
            store = self._store()
        except Exception as exc:  # a declared source that cannot be built is one fact: no store to read
            return ModelBranchDeployCommandResult(
                correlation_id=request.correlation_id,
                mode=request.mode,
                status="refused",
                detail=f"the declared settings source could not be built ({type(exc).__name__}); nothing was published",
            )
        if store is None:
            return self._overlay
        try:
            document = await StoreOverlayReader(store).read_document(NODE_NAME)
        except OverlayAbsentFromStoreError:
            return self._overlay
        except (
            Exception
        ) as exc:  # any backend failure is one fact: the store did not answer
            return ModelBranchDeployCommandResult(
                correlation_id=request.correlation_id,
                mode=request.mode,
                status="refused",
                detail=f"the settings store did not answer ({type(exc).__name__}); nothing was published",
            )
        try:
            return ModelBranchDeployCommandOverlay.model_validate(document)
        except ValidationError:
            return ModelBranchDeployCommandResult(
                correlation_id=request.correlation_id,
                mode=request.mode,
                status="refused",
                detail="the settings store holds an overlay document this node refuses; nothing was published",
            )

    async def handle(
        self, request: ModelBranchDeployCommandRequest
    ) -> ModelBranchDeployCommandResult:
        overlay = await self._resolve_overlay(request)
        if isinstance(overlay, ModelBranchDeployCommandResult):
            return overlay
        if overlay.hmac_secret_env is None:
            return ModelBranchDeployCommandResult(
                correlation_id=request.correlation_id,
                mode=request.mode,
                status="refused",
                detail="the overlay names no signing key variable (hmac_secret_env is absent)",
            )
        secret = await self._resolve_signing_key(
            request, overlay, overlay.hmac_secret_env
        )
        if isinstance(secret, ModelBranchDeployCommandResult):
            return secret
        if not secret:
            return ModelBranchDeployCommandResult(
                correlation_id=request.correlation_id,
                mode=request.mode,
                status="refused",
                detail="the deploy agent rejects unsigned commands and the signing key named by the overlay is not set",
            )
        refusal = await self._key_check_refusal(request, overlay, secret)
        if refusal is not None:
            return refusal
        envelope = self._build_envelope(request, overlay)
        signed = _sign_envelope(envelope, secret)
        try:
            await self._bus.publish(
                self._topic,
                key=str(request.correlation_id).encode(),
                value=json.dumps(signed).encode(),
            )
        except Exception as exc:
            return ModelBranchDeployCommandResult(
                correlation_id=request.correlation_id,
                mode=request.mode,
                status="failed",
                detail=type(exc).__name__,
            )
        detail = f"published to {self._topic}"
        if not self._key_check_enabled(overlay):
            detail += (
                " (the signing key was not checked against the deploy agent's key: "
                "the overlay does not ask for the key check)"
            )
        detail = detail[: overlay.detail_max_chars]
        return ModelBranchDeployCommandResult(
            correlation_id=request.correlation_id,
            mode=request.mode,
            status="published",
            detail=detail,
        )
