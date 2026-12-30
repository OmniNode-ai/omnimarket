# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The channel as a command: the instruction goes to its stdin as one JSON object, exit 0 is delivered.

The command is the value of the environment variable the overlay names; an unset variable refuses naming itself.
"""

from __future__ import annotations

import shlex
import subprocess
from collections.abc import Mapping

from omnimarket.nodes.node_collaborator_instruction_forward_effect.models.model_collaborator_forward_overlay import (
    ModelCollaboratorChannelRoute,
)
from omnimarket.nodes.node_collaborator_instruction_forward_effect.models.model_collaborator_instruction import (
    ModelCollaboratorInstruction,
)
from omnimarket.nodes.node_collaborator_instruction_forward_effect.protocols.protocol_collaborator_channel import (
    ChannelSendError,
)


class CommandCollaboratorChannel:
    def __init__(
        self,
        route: ModelCollaboratorChannelRoute,
        environ: Mapping[str, str],
    ) -> None:
        command = environ.get(route.command_env, "").strip()
        if not command:
            raise ChannelSendError(
                f"{route.command_env} is not set; the overlay names it as the collaborator channel"
            )
        self._argv = shlex.split(command)
        self._timeout = route.timeout_seconds

    def send(self, instruction: ModelCollaboratorInstruction) -> None:
        try:
            done = subprocess.run(
                self._argv,
                input=instruction.model_dump_json(),
                capture_output=True,
                text=True,
                timeout=self._timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ChannelSendError(
                f"channel command failed: {type(exc).__name__}"
            ) from exc
        if done.returncode != 0:
            raise ChannelSendError(f"channel command exit {done.returncode}")


__all__: list[str] = ["CommandCollaboratorChannel"]
