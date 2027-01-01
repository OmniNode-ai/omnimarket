# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The person's own model servers: which are saved, whether one answers, and one task's answer (OMN-28703).

The server's address and key are used here and nowhere else. What leaves this file is a model name,
an answer, or a fixed sentence: a server's own error text can quote its address or its key.
"""

from __future__ import annotations

import hashlib
import socket
import uuid
from typing import Any
from urllib.parse import urlsplit

import yaml
from omnibase_core.container import ModelONEXContainer
from omnibase_core.enums.enum_core_error_code import EnumCoreErrorCode
from omnibase_core.errors.model_onex_error import ModelOnexError
from omnibase_core.models.delegation.wire import ModelInferenceResponseData
from pydantic import SecretStr, ValidationError

from omnimarket.handlers.cli_failure import shown_path
from omnimarket.handlers.openai_compatible_endpoint import stored_base_url
from omnimarket.handlers.routing.hand_written_models import settings_file_rows
from omnimarket.handlers.routing.local_byok_route import is_local_url_backend
from omnimarket.inference.local_byok_credential_adapter import (
    LOCAL_CREDENTIAL_TABLE,
    LOCAL_INSTALL_FIRST_ORDER,
    LocalByokCredentialStore,
    declared_store_refs,
)
from omnimarket.models.model_endpoint_models import ModelEndpointModelsRequest
from omnimarket.models.model_own_computer import (
    EnumOwnComputerReason,
    ModelOwnServer,
    ModelOwnTask,
)
from omnimarket.nodes.node_model_setup_effect.connection_storage import (
    read_named_connections,
)
from omnimarket.nodes.node_model_setup_effect.credential_read_adapter import (
    credential_models,
    legacy_scope,
    read_credentials,
)
from omnimarket.nodes.node_own_computer_connect_effect.protocols.protocol_own_computer import (
    ProtocolLocalModelsFile,
    ProtocolModelAnswer,
    ProtocolModelList,
)

_GENERIC = "openai_compatible"
# What the container is asked for.
_INFERENCE: type[Any] = ProtocolModelAnswer
_MODEL_LIST: type[Any] = ProtocolModelList
_LOCAL_MODELS: type[Any] = ProtocolLocalModelsFile
_WHY = {
    "rejected": EnumOwnComputerReason.SERVER_REFUSED_KEY,
    "unsupported": EnumOwnComputerReason.SERVER_NO_LIST,
    "invalid": EnumOwnComputerReason.SERVER_NO_LIST,
    "unavailable": EnumOwnComputerReason.SERVER_AWAY,
}


def _unnamed_key_ref() -> str | None:
    """The key of a server saved before servers had names. ``resolve_local_byok_credential_ref``
    finds the same one, but writes to the file, and the onex TUI looks here every second."""
    declared = declared_store_refs()
    if declared is not None:
        return declared.get(_GENERIC)
    conn = read_credentials(LocalByokCredentialStore().db_path)
    try:
        row = conn.execute(
            f"SELECT secret_ref FROM {LOCAL_CREDENTIAL_TABLE} "
            f"WHERE provider = ? AND {legacy_scope(conn)} "
            f"ORDER BY {LOCAL_INSTALL_FIRST_ORDER} LIMIT 1",
            (_GENERIC,),
        ).fetchone()
    finally:
        conn.close()
    return None if row is None else str(row["secret_ref"])


class HandlerOwnModelServer:
    """Asks the person's own server, with its own address and key."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._inference: ProtocolModelAnswer = container.get_service(_INFERENCE)
        self._model_list: ProtocolModelList = container.get_service(_MODEL_LIST)
        self._local_models: ProtocolLocalModelsFile = container.get_service(
            _LOCAL_MODELS
        )

    def handle(self, request: ModelOwnTask) -> ModelInferenceResponseData:
        """The server's answer to one cloud task, or the fixed sentence when it gave none.

        The address, key and headers a task carries are never used: only this computer's own are.
        """
        answer = self._inference.answer(
            request.intent.model_copy(
                update={
                    "base_url": f"{request.server.url}/v1/chat/completions",
                    "model": request.model,
                    "api_key_ref": request.server.secret_ref,
                    "expected_credential_source": None,
                    "extra_headers": None,
                    "timeout_seconds": request.seconds,
                }
            )
        )
        # A server can write its own address or a file path into the model name and the id it gives.
        told: dict[str, object] = {
            "model_used": request.model,
            "llm_call_id": str(uuid.uuid4()),
            # The cloud does not read it, and an unknown word goes on as the server wrote it.
            "finish_reason": None,
        }
        evidence = answer.response_contract_evidence
        if evidence is not None and evidence.raw_response is not None:
            # Only what describes the answer itself. The record can also name the model and the id as
            # the server gives them, once omnibase_core has fields for that (OMN-28794).
            raw = evidence.raw_response
            told["response_contract_evidence"] = evidence.model_copy(
                update={
                    "raw_response": type(raw)(
                        source_field=raw.source_field,
                        sha256=raw.sha256,
                        utf8_bytes=raw.utf8_bytes,
                        text=raw.text,
                    )
                }
            )
        if answer.error_message:
            told |= {"error_message": request.failed_answer, "content": ""}
        return answer.model_copy(update=told)

    def check_models_file(self) -> None:
        """Raises when the file with the local models is there but cannot be read: ``saved`` then
        finds none in it, as if they had been removed."""
        path = self._local_models.overrides_path()
        try:
            yaml.safe_load(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except Exception as exc:  # a value of an odd kind raises almost any error
            raise ModelOnexError(
                f"onex could not read your local models in {shown_path(path)}. Check its "
                "permissions and those of its folder, and correct it or move it aside. Nothing was sent.",
                error_code=EnumCoreErrorCode.CONFIGURATION_PARSE_ERROR,
            ) from exc

    def saved(self) -> tuple[ModelOwnServer, ...]:
        """Every Local Provider and OpenAI-Compatible server saved in onex, each under one name."""
        found: list[ModelOwnServer] = [
            ModelOwnServer(
                kind="local" if row["provider"] == "local" else _GENERIC,
                name=str(row["connection_id"]),
                url=str(row["url"]),
                secret_ref=str(row["secret_ref"]) if row["secret_ref"] else None,
                models=tuple(row["models"]) if isinstance(row["models"], tuple) else (),
            )
            for row in read_named_connections()
            if row["provider"] in ("local", _GENERIC)
        ]
        by_address: dict[str, list[str]] = {}
        for entry in settings_file_rows(self._local_models.overrides_path()):
            if (
                is_local_url_backend(entry.get("backend_id"))
                and entry.get("endpoint_url")
                and entry.get("model_name")
            ):
                address = _base(str(entry["endpoint_url"]))
                by_address.setdefault(address, []).append(str(entry["model_name"]))
        for url, models in by_address.items():
            found.append(
                ModelOwnServer(
                    kind="local",
                    name=_free_name("local", found),
                    url=url,
                    models=tuple(models),
                )
            )
        generic_url = stored_base_url(_GENERIC)
        if generic_url:
            found.append(
                ModelOwnServer(
                    kind=_GENERIC,
                    name=_free_name(_GENERIC, found),
                    url=_base(generic_url),
                    secret_ref=_unnamed_key_ref(),
                    models=credential_models(_GENERIC),
                )
            )
        return tuple(found)

    def fingerprint(self, server: ModelOwnServer, salt: str) -> str:
        """Tells a changed address without keeping the address."""
        words = f"{salt}|{server.kind}|{server.url}"
        return hashlib.sha256(words.encode()).hexdigest()

    async def key(self, server: ModelOwnServer) -> SecretStr | None:
        if server.secret_ref is None:
            return None
        value = await LocalByokCredentialStore().get_secret(server.secret_ref)
        return SecretStr(value) if value else None

    def why_not_ready(
        self,
        server: ModelOwnServer,
        model: str,
        key: SecretStr | None,
        timeout_seconds: float,
    ) -> EnumOwnComputerReason | None:
        """None when the server lists ``model`` now, asked with its own key."""
        try:
            listed = self._model_list.handle(
                ModelEndpointModelsRequest(
                    url=server.url, key=key, timeout_seconds=timeout_seconds
                )
            )
        except ValidationError:
            return EnumOwnComputerReason.SERVER_AWAY
        if listed.status == "unavailable" and _listens(server.url, timeout_seconds):
            return EnumOwnComputerReason.SERVER_SILENT
        if listed.status == "rejected" and key is None:
            return EnumOwnComputerReason.SERVER_WANTS_KEY
        if listed.status != "ready":
            return _WHY[listed.status]
        if model not in listed.models:
            return EnumOwnComputerReason.NOT_SERVED
        return None


def _base(url: str) -> str:
    """The server's own address: onex saves it, and calls it, with and without the route."""
    return url.removesuffix("/chat/completions").rstrip("/").removesuffix("/v1")


def _listens(url: str, timeout_seconds: float) -> bool:
    """Whether something still takes calls there: a busy server does, a stopped one refuses them."""
    parts = urlsplit(url)
    try:
        port = parts.port or socket.getservbyname(parts.scheme)
        with socket.create_connection((parts.hostname, port), timeout_seconds):
            return True
    except (OSError, ValueError):
        return False


def _free_name(name: str, found: list[ModelOwnServer]) -> str:
    taken = {server.name for server in found}
    count = 1
    spelled = name
    while spelled in taken:
        count += 1
        spelled = f"{name}-{count}"
    return spelled


__all__ = ["HandlerOwnModelServer"]
