# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run one agent turn for a socket-activated unit (OMN-28238).

``python -m omnimarket.nodes.node_agent_message_client_effect.runtime_agent_turn_command --timeout 590 --
<command> ... {prompt} ...`` reads a prompt on standard input and writes one JSON line: ``{"ok":true,"text":...}``
or ``{"ok":false,"error":...}``. With ``--chat-url <url> --chat-model <name>`` in place of a command, the prompt
is one user message to the agent's own chat endpoint on this host. The command or endpoint is fixed by the unit;
the caller chooses only the prompt. The turn itself is ``HandlerAgentTurn``.
"""

from __future__ import annotations

import argparse
import contextlib
import sys

from pydantic import ValidationError

from omnimarket.nodes.node_agent_message_client_effect.handlers.handler_agent_turn import (
    MAX_PROMPT_BYTES,
    HandlerAgentTurn,
)
from omnimarket.nodes.node_agent_message_client_effect.models.model_agent_turn import (
    ModelAgentTurnRequest,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_llm_delegation_call import (
    HandlerLlmDelegationCall,
)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="runtime_agent_turn_command")
    parser.add_argument("--timeout", type=float, required=True)
    parser.add_argument("--chat-url", default="")
    parser.add_argument("--chat-model", default="")
    parser.add_argument("command", nargs="*")
    args = parser.parse_args(argv)
    raw = sys.stdin.buffer.read(MAX_PROMPT_BYTES + 1)
    try:
        request = ModelAgentTurnRequest(
            prompt=raw.decode("utf-8", errors="replace"),
            command=tuple(args.command),
            chat_url=args.chat_url,
            chat_model=args.chat_model,
            timeout_seconds=args.timeout,
        )
    except ValidationError:
        parser.error("name a command, or --chat-url with --chat-model, and a timeout")
    chat_call = HandlerLlmDelegationCall()
    handler = HandlerAgentTurn()
    # Standard output is the caller's socket: only the reply line may reach it.
    with contextlib.redirect_stdout(sys.stderr):
        reply = handler.handle(request, chat_call=chat_call)
    sys.stdout.write(reply.model_dump_json(exclude_defaults=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
