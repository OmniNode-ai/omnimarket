# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
# unimported-handler-allow: HandlerSecretFileOperation is resolved at boot from handler_routing in contract.yaml, by module path, not by a Python import
"""Write one stored secret to a declared file under the unit's home, mode 0600.

The env-file operation writes `NAME=value` lines; a private key, a known-hosts
file or any other multi-line file cannot be carried that way. A binding of the
contract's `secret_files` section names the store folder and key, whether the
stored text is the file itself (`raw`) or its base64 form (`base64`, because the
seed path is a dotenv file and carries one line), and the path under HOME. The
request names only the binding, so a caller chooses none of them.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol

from omnimarket.models.secret_store.model_secret_store_request import (
    EnumSecretStoreOperation,
    ModelSecretStoreRequest,
)
from omnimarket.models.secret_store.model_secret_store_result import (
    EnumSecretStoreOutcome,
    ModelSecretStoreResult,
)
from omnimarket.nodes.node_secret_store_effect.models.model_secret_env_file import (
    ModelSecretEnvFileReading,
)
from omnimarket.nodes.node_secret_store_effect.models.model_secret_file import (
    ModelSecretFileBinding,
    ModelSecretFileRequest,
    ModelSecretFileResult,
)
from omnimarket.nodes.node_secret_store_effect.private_file import (
    destination,
    replace_file,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer


class ProtocolSecretResolver(Protocol):
    """The one store call the writer makes: resolve a secret by folder and key."""

    async def handle(
        self, request: ModelSecretStoreRequest, *, report_detail: bool = True
    ) -> ModelSecretStoreResult: ...


def _destination_of(
    request: ModelSecretFileRequest,
    bindings: Mapping[str, ModelSecretFileBinding],
    home: Path,
) -> tuple[ModelSecretFileBinding, Path]:
    binding = bindings[request.binding]
    if binding.home_relative_path.startswith("/"):
        raise ValueError("path must be relative to the unit home")
    return binding, destination(str(home / binding.home_relative_path), home)


def _content(binding: ModelSecretFileBinding, stored: str) -> bytes:
    if binding.encoding == "raw":
        data = stored.encode()
    else:
        data = base64.b64decode(stored, validate=True)
    if not data:
        raise ValueError("the stored value is empty")
    return data


class HandlerSecretFile:
    """Write only a locally declared binding, with no value in the receipt."""

    def __init__(
        self,
        *,
        store_handler: ProtocolSecretResolver,
        home: Path,
        bindings: Mapping[str, ModelSecretFileBinding],
    ) -> None:
        self._home = home
        self._bindings = bindings
        self._store_handler = store_handler

    async def handle(self, request: ModelSecretFileRequest) -> ModelSecretFileResult:
        reading: ModelSecretEnvFileReading | None = None

        def result(
            status: Literal["written", "refused", "missing", "failed"],
        ) -> ModelSecretFileResult:
            return ModelSecretFileResult(
                status=status, secret=reading, correlation_id=request.correlation_id
            )

        try:
            binding, path = _destination_of(request, self._bindings, self._home)
        except (OSError, ValueError, TypeError, KeyError):
            return result("refused")

        try:
            resolved = await self._store_handler.handle(
                ModelSecretStoreRequest(
                    operation=EnumSecretStoreOperation.RESOLVE,
                    folder=binding.folder,
                    key=binding.key,
                    correlation_id=request.correlation_id,
                ),
                report_detail=False,
            )
        except Exception:
            # A store exception may embed request or response data.
            return result("failed")
        if resolved.outcome == EnumSecretStoreOutcome.NOT_FOUND:
            reading = ModelSecretEnvFileReading(
                name=binding.key, present=False, sha256=None
            )
            return result("missing")
        if not resolved.ok or resolved.value is None:
            return result("failed")
        try:
            data = _content(binding, resolved.value.get_secret_value())
        except (ValueError, binascii.Error):
            return result("refused")
        reading = ModelSecretEnvFileReading(
            name=binding.key, present=True, sha256=hashlib.sha256(data).hexdigest()
        )

        try:
            replace_file(path, self._home, [data])
        except (PermissionError, NotADirectoryError):
            return result("refused")
        except OSError:
            return result("failed")
        return result("written")


class HandlerSecretFileOperation:
    """The runtime's entry for write_secret_file: take the writer from the container.

    The writer's ports (store, home, bindings) are the host's to register, so the
    runtime wires this class with the container alone and resolves the writer when
    the operation runs.
    """

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    async def handle(self, request: ModelSecretFileRequest) -> ModelSecretFileResult:
        writer = self._container.get_service(HandlerSecretFile)
        return await writer.handle(request)
