# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host file of the agent wake install (OMN-28238): which units each agent host runs.

It is host data, kept outside this repository and named by ``--agent-hosts-file``.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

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
    # The addresses a turn may connect to beyond the loopback the installer's contract declares, a model server for
    # one; every other address is denied. A host name, `any` and a /0 prefix are refused.
    network_allow: list[
        Annotated[
            str,
            StringConstraints(
                pattern=r"^([0-9]{1,3}(\.[0-9]{1,3}){3}(/([1-9]|[12][0-9]|3[0-2]))?|[0-9a-f]*:[0-9a-f:]+(/[1-9][0-9]{0,2})?)$"
            ),
        ]
    ] = Field(default_factory=list)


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


class ModelAgentWakeHosts(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    hosts: dict[str, ModelAgentWakeHost]
