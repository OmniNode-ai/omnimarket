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

Outside the lane's runtime, a handler built with a ``signing_key_reader`` (OMN-24611) resolves the signing key from
the store the overlay's ``signing_key_store`` names when the variable ``hmac_secret_env`` names is unset; a store
that does not return it is a typed refusal and nothing is published. When the variable is set anyway and the block's
``verify_env_key`` is true, the store is asked for the dev key and the variable's value is used only when its
one-way check value equals the store key's check value — a stale key left in the environment (a shared key the
deploy agent no longer holds) is a typed refusal naming both check values, never a key; the store is read once. A block with ``verify_env_key`` false, a handler
built with no reader or no block behaves exactly as before: the variable wins and the store is never asked.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from collections.abc import Mapping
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
from omnimarket.nodes.node_branch_deploy_command_effect.adapters.adapter_prepr_slot_script import (
    HandlerPreprSlotScript,
)
from omnimarket.nodes.node_branch_deploy_command_effect.models.model_branch_deploy_command import (
    ModelBranchDeployCommandRequest,
    ModelBranchDeployCommandResult,
)
from omnimarket.nodes.node_branch_deploy_command_effect.overlay import (
    DEFAULT_HMAC_SECRET_FOLDER,
    NODE_NAME,
    ModelBranchDeployCommandOverlay,
    load_overlay,
)
from omnimarket.nodes.node_branch_deploy_command_effect.protocols.protocol_agent_key_check import (
    ProtocolAgentKeyCheck,
)
from omnimarket.nodes.node_branch_deploy_command_effect.protocols.protocol_prepr_slot import (
    ProtocolPreprSlot,
)
from omnimarket.nodes.node_branch_deploy_command_effect.protocols.protocol_signing_key import (
    ProtocolSigningKey,
)
from omnimarket.nodes.node_deploy_agent_key_check_effect.handlers.handler_deploy_agent_key_check import (
    HandlerDeployAgentKeyCheck,
)

_CONTRACT = Path(__file__).resolve().parent.parent / "contract.yaml"

# The one repository whose commit the deploy agent's ``git_ref`` names: the agent holds that clone only (the
# siblings stage from their own dev heads, or from a dev tag in ``sibling_tags``), and rejects any other ref as
# ``not_a_merged_ref`` on the rejection topic, after the command has waited for the lane's load gate (OMN-26781).
BUILD_REPOSITORY = "omnibase_infra"

# The one sibling whose pr-form head runs on a pre-PR slot instead of being refused (OMN-26637): the slot script
# composes its head over the slot's runtime image, while the dev lane's merged-ref fence stays as it is.
SLOT_REPOSITORY = "omnimarket"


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
        signing_key_reader: ProtocolSigningKey | None = None,
        settings_store: ProtocolSettingStore | None = None,
        overlay_store: ProtocolOverlayStore | None = None,
        prepr_slot: ProtocolPreprSlot | None = None,
    ) -> None:
        self._configured_prepr_slot = prepr_slot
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

    def _prepr_slot(self) -> ProtocolPreprSlot | None:
        """The injected slot port, else the one the overlay's ``prepr_slot`` block names, else None."""
        if self._configured_prepr_slot is None and self._overlay.prepr_slot is not None:
            self._configured_prepr_slot = HandlerPreprSlotScript(
                self._overlay.prepr_slot
            )
        return self._configured_prepr_slot

    async def _slot_result(
        self, request: ModelBranchDeployCommandRequest, slot: ProtocolPreprSlot
    ) -> ModelBranchDeployCommandResult:
        """Bring the omnimarket pull request head up on a pre-PR slot; nothing is published and no tag is minted."""
        assert request.pr_number is not None
        reading = await slot.bring_up(
            pr_number=request.pr_number,
            head=request.git_ref,
            reason=request.rollback_reason,
        )
        if reading.status == "refused":
            return self._refuse(
                request,
                f"the pre-PR slot for {request.repo}#{request.pr_number} did not come up ({reading.detail}); "
                "nothing was published",
            )
        return ModelBranchDeployCommandResult(
            correlation_id=request.correlation_id,
            mode=request.mode,
            status="slotted",
            detail=f"{request.repo}#{request.pr_number}@{request.git_ref[:12]} runs on a pre-PR slot; the dev lane was not touched",
            slot_descriptor=reading.slot_descriptor,
        )

    def _key_check_enabled(self) -> bool:
        """True when the overlay asks for the key check or a reader was injected."""
        return (
            self._overlay.check_agent_key is True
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
        detail: str,
        signer_key_check: str = "",
        agent_key_check: str = "",
        store_key_check: str = "",
    ) -> ModelBranchDeployCommandResult:
        return ModelBranchDeployCommandResult(
            correlation_id=request.correlation_id,
            mode=request.mode,
            status="refused",
            detail=detail[: self._overlay.detail_max_chars],
            signer_key_check=signer_key_check,
            agent_key_check=agent_key_check,
            store_key_check=store_key_check,
        )

    async def _key_check_refusal(
        self, request: ModelBranchDeployCommandRequest, secret: str
    ) -> ModelBranchDeployCommandResult | None:
        """A refusal when the signing key is not shown to be the deploy agent's key, else None."""
        if not self._key_check_enabled():
            return None
        reading = await self._key_check_reader().read()
        if reading.status == "refused":
            return self._refuse(
                request,
                f"the deploy agent's key check value was not served ({reading.detail}), so the signing key was not "
                "checked; nothing was published",
            )
        mine = key_check_value(secret)
        if reading.key_check != mine:
            return self._refuse(
                request,
                f"the signing key does not match the deploy agent's key (signer check {mine}, agent check "
                f"{reading.key_check}); nothing was published",
                signer_key_check=mine,
                agent_key_check=reading.key_check,
            )
        return None

    def _build_envelope(
        self, request: ModelBranchDeployCommandRequest
    ) -> dict[str, Any]:
        overlay = self._overlay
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
        if request.member:
            envelope["member"] = request.member
        # A tag-departure command carries the sibling repos' dev tags instead of a pull request number; the key
        # stays out of every command that has no sibling_tags, so existing commands publish byte-identically.
        if request.sibling_tags:
            envelope["sibling_tags"] = dict(request.sibling_tags)
        if request.form == "pr" and request.mode == "deploy":
            envelope["open_pr"] = (
                f"{request.repo}#{request.pr_number}@{request.git_ref}"
            )
        return envelope

    def _unbuildable_ref_refusal(
        self, request: ModelBranchDeployCommandRequest
    ) -> ModelBranchDeployCommandResult | None:
        """A refusal when the agent would reject the command's ``git_ref``, else None (OMN-26781).

        Only a pr-form deploy built from a clone carries a commit of its repository in ``git_ref``; an image-pinned
        command and a tag departure are not built from that ref, so neither is judged here.
        """
        if (
            request.form != "pr"
            or request.mode != "deploy"
            or request.image_ref
            or request.repo == BUILD_REPOSITORY
        ):
            return None
        return self._refuse(
            request,
            f"git_ref {request.git_ref[:12]} is a {request.repo} commit, and the deploy agent builds from its "
            f"{BUILD_REPOSITORY} clone only, so it would reject the command as not_a_merged_ref on "
            "a rebuild-rejected event after the lane's load gate opens; nothing was published",
        )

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

    async def _resolve_secret(self, name: str) -> str:
        """The signing key: the environment first, then the injected secret store's folder (OMN-19998)."""
        value = self._environ.get(name, "").strip()
        if value or self._settings_store is None:
            return value
        stored = await self._settings_store.read(
            self._overlay.hmac_secret_folder or DEFAULT_HMAC_SECRET_FOLDER,
            self._overlay.hmac_secret_key or name,
        )
        return stored.get_secret_value().strip() if stored is not None else ""

    def _store(self) -> ProtocolOverlayStore | None:
        """The injected store, else the one the declared settings source names, built once (the auto-wired path)."""
        if self._overlay_store is None and not self._declared_store_resolved:
            self._overlay_store = resolve_declared_overlay_store(self._environ)
            self._declared_store_resolved = True
        return self._overlay_store

    async def _refresh_overlay_from_store(
        self, request: ModelBranchDeployCommandRequest
    ) -> ModelBranchDeployCommandResult | None:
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
            return None
        try:
            document = await StoreOverlayReader(store).read_document(NODE_NAME)
        except OverlayAbsentFromStoreError:
            return None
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
            self._configured_overlay = ModelBranchDeployCommandOverlay.model_validate(
                document
            )
        except ValidationError:
            return ModelBranchDeployCommandResult(
                correlation_id=request.correlation_id,
                mode=request.mode,
                status="refused",
                detail="the settings store holds an overlay document this node refuses; nothing was published",
            )
        return None

    async def handle(
        self, request: ModelBranchDeployCommandRequest
    ) -> ModelBranchDeployCommandResult:
        store_refusal = await self._refresh_overlay_from_store(request)
        if store_refusal is not None:
            return store_refusal
        overlay = self._overlay
        if (
            request.form == "pr"
            and request.mode == "deploy"
            and not request.image_ref
            and request.repo == SLOT_REPOSITORY
        ):
            slot = self._prepr_slot()
            if slot is not None:
                return await self._slot_result(request, slot)
        if overlay.hmac_secret_env is None:
            return ModelBranchDeployCommandResult(
                correlation_id=request.correlation_id,
                mode=request.mode,
                status="refused",
                detail="the overlay names no signing key variable (hmac_secret_env is absent)",
            )
        secret = self._environ.get(overlay.hmac_secret_env, "").strip()
        if (
            secret
            and self._configured_signing_key_reader is not None
            and overlay.signing_key_store is not None
            and overlay.signing_key_store.verify_env_key
        ):
            reading = await self._configured_signing_key_reader.read()
            if reading.status == "refused":
                return self._refuse(
                    request,
                    f"the signing key variable is set but the secret store did not return the dev key to check "
                    f"it against ({reading.detail}); nothing was published",
                )
            mine = key_check_value(secret)
            theirs = key_check_value(reading.key.get_secret_value().strip())
            if mine != theirs:
                return self._refuse(
                    request,
                    f"the signing key in the environment is not the dev signing key of the store (signer check "
                    f"{mine}, store check {theirs}); nothing was published",
                    signer_key_check=mine,
                    store_key_check=theirs,
                )
        if not secret and self._configured_signing_key_reader is not None:
            reading = await self._configured_signing_key_reader.read()
            if reading.status == "refused":
                return self._refuse(
                    request,
                    f"the signing key variable is not set and the secret store did not return it "
                    f"({reading.detail}); nothing was published",
                )
            secret = reading.key.get_secret_value()
        if not secret:
            secret = await self._resolve_secret(overlay.hmac_secret_env)
        if not secret:
            return ModelBranchDeployCommandResult(
                correlation_id=request.correlation_id,
                mode=request.mode,
                status="refused",
                detail="the deploy agent rejects unsigned commands and the signing key named by the overlay is not set",
            )
        unbuildable = self._unbuildable_ref_refusal(request)
        if unbuildable is not None:
            return unbuildable
        refusal = await self._key_check_refusal(request, secret)
        if refusal is not None:
            return refusal
        envelope = self._build_envelope(request)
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
        if not self._key_check_enabled():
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
