# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
# unimported-handler-allow: HandlerLaneCredentialMapOperation is resolved at boot from handler_routing in contract.yaml, by module path, not by a Python import
"""Write one lane credential map: a YAML mapping of credential ref to bus login, mode 0600 (OMN-24239).

The bus forwarder reads every login it uses from one such file. A binding of the
contract's `lane_credential_maps` section names the setting that gives the two
stored names of each credential ref, the store folder and the path under HOME.
The request names only the binding. Every stored name is resolved before anything
is written: one absent name writes no file.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import yaml

from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.secret_store.model_secret_store_request import (
    EnumSecretStoreOperation,
    ModelSecretStoreRequest,
)
from omnimarket.models.secret_store.model_secret_store_result import (
    EnumSecretStoreOutcome,
)
from omnimarket.nodes.node_secret_store_effect.models.model_lane_credential_map import (
    ModelLaneCredentialMapBinding,
    ModelLaneCredentialMapRequest,
    ModelLaneCredentialMapResult,
    ModelLaneCredentialNamesSetting,
)
from omnimarket.nodes.node_secret_store_effect.models.model_secret_env_file import (
    ModelSecretEnvFileReading,
)
from omnimarket.nodes.node_secret_store_effect.private_file import (
    destination,
    replace_file,
)
from omnimarket.nodes.node_secret_store_effect.protocols.protocol_secret_resolver import (
    ProtocolSecretResolver,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

# The two fields the forwarder reads of each entry, in the order the setting names them.
_FIELDS = ("username", "password")

# Reads the setting a binding names: the stored names of every credential ref.
ReadLaneCredentialNames = Callable[[str], ModelLaneCredentialNamesSetting]


class HandlerLaneCredentialMap:
    """Write only a locally declared binding, with no value in the receipt."""

    def __init__(
        self,
        *,
        store_handler: ProtocolSecretResolver,
        home: Path,
        bindings: Mapping[str, ModelLaneCredentialMapBinding],
        read_names: ReadLaneCredentialNames,
    ) -> None:
        self._store_handler = store_handler
        self._home = home
        self._bindings = bindings
        self._read_names = read_names

    async def _read(
        self, request: ModelLaneCredentialMapRequest, folder: str, name: str
    ) -> str | None:
        """The stored value, or None when the store holds no such name; any other answer raises."""
        resolved = await self._store_handler.handle(
            ModelSecretStoreRequest(
                operation=EnumSecretStoreOperation.RESOLVE,
                folder=folder,
                key=name,
                correlation_id=request.correlation_id,
            ),
            report_detail=False,
        )
        if resolved.outcome == EnumSecretStoreOutcome.NOT_FOUND:
            return None
        value = resolved.value.get_secret_value() if resolved.value else ""
        if not resolved.ok or not value.strip():
            raise ValueError("the store gave no usable value")
        return value

    async def handle(
        self, request: ModelLaneCredentialMapRequest
    ) -> ModelLaneCredentialMapResult:
        values: dict[str, str | None] = {}
        refs: tuple[str, ...] = ()

        def result(
            status: Literal["written", "refused", "missing", "failed"],
        ) -> ModelLaneCredentialMapResult:
            return ModelLaneCredentialMapResult(
                status=status,
                credential_refs=refs,
                secrets=tuple(
                    ModelSecretEnvFileReading(
                        name=name,
                        present=value is not None,
                        sha256=(
                            None
                            if value is None
                            else hashlib.sha256(value.encode()).hexdigest()
                        ),
                    )
                    for name, value in values.items()
                ),
                correlation_id=request.correlation_id,
            )

        try:
            binding = self._bindings[request.binding]
            if binding.home_relative_path.startswith("/"):
                raise ValueError("path must be relative to the unit home")
            path = destination(str(self._home / binding.home_relative_path), self._home)
            logins = self._read_names(binding.setting).lane_credential_names
        except (NodeOverlayError, OSError, ValueError, TypeError, KeyError):
            return result("refused")
        refs = tuple(logins)

        for name in sorted({name for pair in logins.values() for name in pair}):
            try:
                values[name] = await self._read(request, binding.folder, name)
            except Exception:
                # A store exception may embed request or response data.
                return result("failed")
        if None in values.values():
            return result("missing")

        document = {
            ref: dict(zip(_FIELDS, (values[name] for name in pair), strict=True))
            for ref, pair in logins.items()
        }
        try:
            replace_file(
                path, self._home, [yaml.safe_dump(document, sort_keys=True).encode()]
            )
        except (PermissionError, NotADirectoryError):
            return result("refused")
        except OSError:
            return result("failed")
        return result("written")


class HandlerLaneCredentialMapOperation:
    """The runtime's entry for write_lane_credential_map: take the writer from the container."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    async def handle(
        self, request: ModelLaneCredentialMapRequest
    ) -> ModelLaneCredentialMapResult:
        writer = self._container.get_service(HandlerLaneCredentialMap)
        return await writer.handle(request)
