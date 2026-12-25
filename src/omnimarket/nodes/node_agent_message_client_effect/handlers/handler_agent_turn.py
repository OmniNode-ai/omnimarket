# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One agent turn (OMN-28238): the unit's declared command, or the agent's own chat endpoint on this host.

The chat turn is a model call, so it goes through the delegation call effect, which checks that the endpoint
serves the named model and types each failure. Only a loopback address is accepted. Error output and provider
text are never returned.
"""

from __future__ import annotations

import hashlib
import ipaddress
import subprocess
import urllib.parse
import uuid
from importlib.resources import files

import yaml

from omnimarket.events.llm_delegation_call import ModelLlmDelegationCallRequest
from omnimarket.nodes.node_agent_message_client_effect.models.model_agent_turn import (
    ModelAgentTurnReply,
    ModelAgentTurnRequest,
)
from omnimarket.nodes.node_agent_message_client_effect.ports.protocol_agent_chat_call import (
    ProtocolAgentChatCall,
)

_BOUNDS = yaml.safe_load(
    (
        files("omnimarket.nodes.node_agent_message_client_effect") / "contract.yaml"
    ).read_text(encoding="utf-8")
)["agent_wake_bounds"]
MAX_PROMPT_BYTES: int = _BOUNDS["max_prompt_bytes"]
PLACEHOLDER = "{prompt}"


def _refused(cause: str) -> ModelAgentTurnReply:
    return ModelAgentTurnReply(ok=False, error=cause)


def _answer(text: str) -> ModelAgentTurnReply:
    stripped = text.strip()
    if not stripped:
        return _refused("empty_answer")
    return ModelAgentTurnReply(ok=True, text=stripped)


def _is_loopback(url: str) -> bool:
    try:
        host = ipaddress.ip_address(urllib.parse.urlsplit(url).hostname or "")
    except ValueError:
        return False
    return host.is_loopback


class HandlerAgentTurn:
    """Answer one prompt once; ``chat_call`` is the delegation call effect, which the entry point hands in."""

    def handle(
        self, request: ModelAgentTurnRequest, *, chat_call: ProtocolAgentChatCall
    ) -> ModelAgentTurnReply:
        if request.chat_url and not _is_loopback(request.chat_url):
            return _refused("chat_url_not_local")
        prompt = request.prompt
        if not prompt.strip() or len(prompt.encode("utf-8")) > MAX_PROMPT_BYTES:
            return _refused("prompt_empty_or_too_large")
        if request.chat_url:
            return self._chat(request, chat_call)
        return self._command(request)

    def _command(self, request: ModelAgentTurnRequest) -> ModelAgentTurnReply:
        if PLACEHOLDER not in request.command:
            return _refused("command_names_no_prompt")
        command = [
            request.prompt if part == PLACEHOLDER else part for part in request.command
        ]
        try:
            done = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=request.timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return _refused("command_timeout")
        except OSError:
            return _refused("command_not_started")
        if done.returncode != 0:
            return _refused(f"exit_{done.returncode}")
        return _answer(done.stdout.decode("utf-8", errors="replace"))

    def _chat(
        self, request: ModelAgentTurnRequest, chat_call: ProtocolAgentChatCall
    ) -> ModelAgentTurnReply:
        call_id = str(uuid.uuid4())
        result = chat_call.call_endpoint(
            ModelLlmDelegationCallRequest(
                request_id=call_id,
                correlation_id=call_id,
                causation_id=call_id,
                model_id=request.chat_model,
                endpoint_ref=request.chat_url,
                prompt=request.prompt,
                prompt_hash=hashlib.sha256(request.prompt.encode("utf-8")).hexdigest(),
                timeout_seconds=request.timeout_seconds,
            ),
            request.chat_url,
        )
        if not result.success:
            cause = result.failure_class.value if result.failure_class else "failed"
            return _refused(f"chat_{cause}")
        return _answer(result.content or "")
