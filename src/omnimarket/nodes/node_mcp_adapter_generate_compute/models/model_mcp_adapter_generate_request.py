"""Request models: a sample MCP service description to generate an effect node from."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

EnumMcpAccessClass = Literal["read", "write", "destructive"]


class ModelMcpToolDescriptor(BaseModel):
    """One tool as an MCP server lists it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(
        ..., min_length=1, description="Tool name on the upstream server."
    )
    description: str = Field(default="", description="Tool description as listed.")
    input_schema: dict[str, Any] = Field(
        default_factory=dict, description="JSON Schema of the tool input."
    )


class ModelMcpAdapterGenerateRequest(BaseModel):
    """Service description plus the reviewed access class of each tool."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID = Field(..., description="Run correlation ID.")
    service_name: str = Field(
        ..., pattern=r"^[a-z][a-z0-9_]*$", description="Snake-case service name."
    )
    transport: str = Field(
        default="streamable_http",
        pattern=r"^[a-z][a-z0-9_]*$",
        description="Client transport the adapter is named after.",
    )
    command_topic_prefix: str = Field(
        ...,
        min_length=1,
        description="Prefix of the generated node's subscribed command topic.",
    )
    event_topic_prefix: str = Field(
        ...,
        min_length=1,
        description="Prefix of the generated node's published event topic.",
    )
    tools: tuple[ModelMcpToolDescriptor, ...] = Field(
        ..., min_length=1, description="Tools listed by the service."
    )
    access_classes: dict[str, EnumMcpAccessClass] = Field(
        default_factory=dict,
        description=(
            "Reviewed class per tool name. A tool with no entry is classed destructive."
        ),
    )


__all__: list[str] = [
    "EnumMcpAccessClass",
    "ModelMcpAdapterGenerateRequest",
    "ModelMcpToolDescriptor",
]
