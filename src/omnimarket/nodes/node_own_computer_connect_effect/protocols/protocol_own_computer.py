# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the handlers of this node get from the container (OMN-28703)."""

from __future__ import annotations

from contextlib import AbstractContextManager
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from omnibase_core.models.delegation.wire import (
    ModelInferenceIntent,
    ModelInferenceResponseData,
)
from pydantic import SecretStr

from omnimarket.models.model_own_computer import (
    EnumOwnComputerReason,
    ModelOwnComputerRecord,
    ModelOwnServer,
    ModelOwnTask,
)

if TYPE_CHECKING:  # it brings the inference package, which would slow the start of onex
    from omnimarket.models.model_endpoint_models import (
        ModelEndpointModelsRequest,
        ModelEndpointModelsResult,
    )


@runtime_checkable
class ProtocolOwnComputerRecord(Protocol):
    """The state of this computer's connection, and the lock that proves it."""

    @property
    def delivery_store(self) -> Path: ...

    def read(self) -> ModelOwnComputerRecord: ...

    def write(self, record: ModelOwnComputerRecord) -> None: ...

    def words(self, record: ModelOwnComputerRecord) -> str: ...

    def only_one(self, wait_seconds: float) -> AbstractContextManager[bool]: ...

    def asked_to_stop(self, run_id: str) -> bool: ...


@runtime_checkable
class ProtocolOwnModelServers(Protocol):
    """The person's own model servers. Only this one uses their addresses and keys."""

    def saved(self) -> tuple[ModelOwnServer, ...]: ...

    def check_models_file(self) -> None:
        """Raises when the file with the local models is there but cannot be read."""

    def fingerprint(self, server: ModelOwnServer, salt: str) -> str: ...

    async def key(self, server: ModelOwnServer) -> SecretStr | None: ...

    def why_not_ready(
        self,
        server: ModelOwnServer,
        model: str,
        key: SecretStr | None,
        timeout_seconds: float,
    ) -> EnumOwnComputerReason | None: ...

    def handle(self, request: ModelOwnTask) -> ModelInferenceResponseData: ...


class ProtocolSignedIn(Protocol):
    """What the connection needs from a person's sign-in to one environment."""

    @property
    def subject(self) -> str: ...

    @property
    def access_token(self) -> SecretStr: ...


@runtime_checkable
class ProtocolSignIns(Protocol):
    """The person's sign-in, renewed when it is due or when the cloud ``refused`` it."""

    def session(
        self, environment: str, refused: str | None
    ) -> ProtocolSignedIn | None: ...

    def gateway(self, environment: str) -> str: ...


@runtime_checkable
class ProtocolModelAnswer(Protocol):
    """Asks one model server for one answer."""

    def answer(self, intent: ModelInferenceIntent) -> ModelInferenceResponseData: ...


@runtime_checkable
class ProtocolModelList(Protocol):
    """Asks one model server which models it lists."""

    def handle(
        self, request: ModelEndpointModelsRequest
    ) -> ModelEndpointModelsResult: ...


@runtime_checkable
class ProtocolLocalModelsFile(Protocol):
    """Names the file that holds the local models a person added."""

    def overrides_path(self) -> Path: ...
