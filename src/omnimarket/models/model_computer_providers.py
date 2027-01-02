# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The providers a signed-in computer reports to the cloud (OMN-28737 AC10).

Only names go up: provider ids, model ids, their order, the last test and a
computer name. No field is there for a key, an address or a fingerprint, and every
unknown field is refused. A name in a usual shape of a key, an address, a host or a
file path is refused too, by the rules of ``node_computer_names_compute``;
``handler_computer_names`` names what they cannot tell. A
refusal never repeats a refused value; it names the field.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from omnimarket.handlers.handler_computer_names import (
    only_a_computer_name,
    only_a_model_name,
)
from omnimarket.models.model_computer_model_name import LONGEST_MODEL_NAME
from omnimarket.models.model_provider_name import DECLARED_PROVIDERS

COMPUTER_ID_PATTERN = r"^[0-9a-f]{32}$"


ComputerName = Annotated[
    str, Field(max_length=60), AfterValidator(only_a_computer_name)
]
ModelName = Annotated[
    str, Field(max_length=LONGEST_MODEL_NAME), AfterValidator(only_a_model_name)
]
_STRICT = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)


class ModelComputerProviderTest(BaseModel):
    """The last test of a provider. Its reason stays on the computer."""

    model_config = _STRICT

    result: Literal["passed", "failed"]
    at: AwareDatetime


class ModelComputerProvider(BaseModel):
    """One provider set up on the computer, with its models in order."""

    model_config = _STRICT

    provider: str
    models: tuple[ModelName, ...] = Field(default=(), max_length=50)
    last_test: ModelComputerProviderTest | None = None

    @field_validator("provider")
    @classmethod
    def _declared(cls, value: str) -> str:
        if value not in DECLARED_PROVIDERS:
            raise ValueError("is not a provider onex offers")
        return value


class ModelComputerProvidersReport(BaseModel):
    """The full list of one computer, in the computer's order."""

    model_config = _STRICT

    computer_name: ComputerName
    providers: tuple[ModelComputerProvider, ...] = Field(
        default=(), max_length=len(DECLARED_PROVIDERS)
    )

    @model_validator(mode="after")
    def _each_provider_once(self) -> ModelComputerProvidersReport:
        if len({p.provider for p in self.providers}) != len(self.providers):
            raise ValueError("names a provider twice")
        return self


class ModelComputerProvidersReportedEvent(BaseModel):
    """What goes on the topic, for a list and a sign-out.

    The server sets the tenant and the time, never the computer.
    """

    model_config = _STRICT

    tenant_id: str = Field(min_length=1)
    computer_id: str = Field(pattern=COMPUTER_ID_PATTERN)
    reported_at: AwareDatetime
    signed_out: bool = False
    computer_name: ComputerName | None = None
    providers: tuple[ModelComputerProvider, ...] = Field(
        default=(), max_length=len(DECLARED_PROVIDERS)
    )

    @model_validator(mode="after")
    def _a_sign_out_names_nothing(self) -> ModelComputerProvidersReportedEvent:
        if self.signed_out and (self.computer_name or self.providers):
            raise ValueError("a sign-out names no computer name and no provider")
        if not self.signed_out and not self.computer_name:
            raise ValueError("a list names its computer")
        return self


class ModelComputerProvidersLimits(BaseModel):
    """The limits the node contract declares under ``computer_providers.limits``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    hidden_after_days: int = Field(gt=0)
    max_computers: int = Field(gt=0)
    max_report_bytes: int = Field(gt=0)
    reports_per_minute: int = Field(gt=0)
    account_requests_per_minute: int = Field(gt=0)
    emptied_after_days: int = Field(gt=0)


class ModelComputerProvidersPublishSettings(BaseModel):
    """What the publishing node reads from its contract."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str = Field(min_length=1)


class ModelComputerProvidersPublished(BaseModel):
    """The time the server gave a list or a sign-out that is on the topic."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reported_at: AwareDatetime
