# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host file of the agent wake install (OMN-28238): which units each agent host runs.

It is host data, kept outside this repository and named by ``--agent-hosts-file``.
"""

from __future__ import annotations

from typing import Annotated, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    model_validator,
)

# A value written into a unit file or the apply script: one line, nothing else.
_Line = Annotated[str, StringConstraints(pattern=r"^[^\r\n]+$")]
_Path = Annotated[str, StringConstraints(pattern=r"^/[A-Za-z0-9_./-]+$")]
AgentName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,30}$")]


class ModelAgentTurnUnit(BaseModel):
    """The turn socket and service of one agent."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    user: AgentName
    home: _Path
    listen: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_./:-]+$")]
    # Who may connect: socket owner lines for a path, address lines for a port. At least one.
    access: list[
        Annotated[
            str,
            StringConstraints(
                pattern=r"^(SocketUser|SocketGroup|SocketMode|IPAddressAllow|IPAddressDeny|FreeBind)=[^\r\n]+$"
            ),
        ]
    ] = Field(min_length=1)
    # The turn command's arguments: `-- <command> {prompt}` or `--chat-url <url> --chat-model <name>`.
    turn: _Line


class ModelAgentWakeHost(BaseModel):
    """One agent host: how it is reached and the wakers and turns it runs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ssh: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.@-]*$")]
    # The uv binary on that host, which builds the virtual environment.
    uv: _Path
    # The interpreter that environment is built on.
    python: _Path
    # Account name to the overlay of the waker's `agent_wake` contract block, written as its settings file.
    wakers: dict[AgentName, dict[str, object]] = Field(default_factory=dict)
    turns: dict[AgentName, ModelAgentTurnUnit] = Field(default_factory=dict)
    isolate_waker: StrictBool = False

    @model_validator(mode="after")
    def _check_isolated(self) -> Self:
        if self.isolate_waker:
            if len(self.wakers) != 1 or self.turns:
                raise ValueError("an isolated install requires one waker and no turns")
            name, settings = next(iter(self.wakers.items()))
            if settings.get("agent_name") != name:
                raise ValueError("the waker name must match agent_name")
        return self


class ModelAgentWakeHosts(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    hosts: dict[str, ModelAgentWakeHost]
