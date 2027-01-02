# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Check a send request, stamp it, and hand it to the agent message node."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime

from omnimarket.enums.enum_agent_message_kind import TARGETED_KINDS
from omnimarket.nodes.node_agent_message_client_effect.models.model_agent_message import (
    EnumAgentMessageKind,
    EnumAgentMessagePlatform,
    ModelAgentMessage,
    ModelAgentMessageQuery,
)
from omnimarket.nodes.node_agent_message_client_effect.models.model_agent_message_request import (
    ModelAgentMessageSendRequest,
    ModelAgentMessageSendResult,
)
from omnimarket.nodes.node_agent_message_client_effect.models.refusal import (
    AgentMessageRefusalError,
    EnumAgentMessageRefusal,
)
from omnimarket.nodes.node_agent_message_client_effect.ports.protocol_agent_message_node import (
    ProtocolAgentMessageNode,
)

_PLATFORM_PREFIX_SEPARATOR = ":"
#: How many messages a lookup of a target, or a read, takes from the node (the node caps it at its own maximum).
READ_WINDOW = 1000


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _new_message_id() -> str:
    return str(uuid.uuid4())


def check_recipient(to: str) -> str:
    """Return the recipient, or refuse a blank one or a ``platform:name`` with an unknown platform."""
    recipient = to.strip()
    if not recipient:
        raise AgentMessageRefusalError(
            EnumAgentMessageRefusal.MISSING_RECIPIENT,
            "--to names a lane or platform:name; none was given",
        )
    prefix, separator, name = recipient.partition(_PLATFORM_PREFIX_SEPARATOR)
    if separator:
        if not name:
            raise AgentMessageRefusalError(
                EnumAgentMessageRefusal.MISSING_RECIPIENT,
                f"{recipient!r} has no name after the platform",
            )
        if prefix not in {p.value for p in EnumAgentMessagePlatform}:
            raise AgentMessageRefusalError(
                EnumAgentMessageRefusal.UNKNOWN_PLATFORM,
                f"{prefix!r} is not a platform; one of {platform_names()}",
            )
    return recipient


def platform_names() -> str:
    return ", ".join(p.value for p in EnumAgentMessagePlatform)


def kind_names() -> str:
    return ", ".join(k.value for k in EnumAgentMessageKind)


def targeted_kind_names() -> str:
    return ", ".join(sorted(k.value for k in TARGETED_KINDS))


class HandlerAgentMessageSend:
    """Send one message; every refusal is raised before the node is called."""

    def __init__(
        self,
        node: ProtocolAgentMessageNode | None = None,
        *,
        clock: Callable[[], datetime] = _utc_now,
        new_message_id: Callable[[], str] = _new_message_id,
    ) -> None:
        self._node_or_none = node
        self._clock = clock
        self._new_message_id = new_message_id

    @property
    def _node(self) -> ProtocolAgentMessageNode:
        if self._node_or_none is None:
            raise RuntimeError(
                "HandlerAgentMessageSend was built without an agent message node"
            )
        return self._node_or_none

    def _check_target(
        self,
        kind: EnumAgentMessageKind,
        sender: str,
        to: str,
        thread: str,
        target: str,
    ) -> ModelAgentMessage | None:
        """Refuse an unknown target, or a retract by anyone but the target's sender.

        Returns the earlier message of the same sender when this retract or upvote was already made, so the
        caller sends nothing a second time.
        """
        report = self._node.read(
            ModelAgentMessageQuery(to=to, thread=thread, limit=READ_WINDOW)
        )
        found = next(
            (
                m
                for m in report.messages
                if m.message_id == target and m.kind not in TARGETED_KINDS
            ),
            None,
        )
        if found is None:
            raise AgentMessageRefusalError(
                EnumAgentMessageRefusal.UNKNOWN_TARGET,
                f"no message {target!r} to {to!r} on thread {thread!r}; "
                "--to and --thread are the target's, as `read` shows them",
            )
        if kind is EnumAgentMessageKind.RETRACT and found.sender != sender:
            raise AgentMessageRefusalError(
                EnumAgentMessageRefusal.NOT_ORIGINAL_SENDER,
                f"{sender!r} did not send {target!r}; only its sender {found.sender!r} may remove it",
            )
        return next(
            (
                m
                for m in report.messages
                if m.kind is kind
                and m.sender == sender
                and m.target_message_id == target
            ),
            None,
        )

    def handle(
        self, request: ModelAgentMessageSendRequest
    ) -> ModelAgentMessageSendResult:
        to = check_recipient(request.to)
        thread = request.thread.strip()
        if not thread:
            raise AgentMessageRefusalError(
                EnumAgentMessageRefusal.MISSING_THREAD,
                "--thread names the conversation; none was given",
            )
        try:
            kind = EnumAgentMessageKind(request.kind.strip())
        except ValueError:
            raise AgentMessageRefusalError(
                EnumAgentMessageRefusal.UNKNOWN_KIND,
                f"{request.kind!r} is not a kind; one of {kind_names()}",
            ) from None
        try:
            platform = EnumAgentMessagePlatform(request.platform.strip())
        except ValueError:
            raise AgentMessageRefusalError(
                EnumAgentMessageRefusal.UNKNOWN_PLATFORM,
                f"{request.platform!r} is not a platform; one of {platform_names()}",
            ) from None
        target = request.target_message_id.strip()
        if kind in TARGETED_KINDS:
            if not target:
                raise AgentMessageRefusalError(
                    EnumAgentMessageRefusal.MISSING_TARGET,
                    f"a {kind.value} names the message it acts on; --id was empty",
                )
        elif target:
            raise AgentMessageRefusalError(
                EnumAgentMessageRefusal.UNEXPECTED_TARGET,
                f"a {kind.value} message takes no target id; only {targeted_kind_names()} do",
            )
        text = request.text
        if kind in TARGETED_KINDS and not text.strip():
            text = kind.value
        if not text.strip():
            raise AgentMessageRefusalError(
                EnumAgentMessageRefusal.EMPTY_TEXT, "the message text is empty"
            )
        sender = (request.sender or "").strip() or (
            f"{platform.value}{_PLATFORM_PREFIX_SEPARATOR}{platform.value}"
        )
        if kind in TARGETED_KINDS:
            existing = self._check_target(kind, sender, to, thread, target)
            if existing is not None:
                return ModelAgentMessageSendResult(message=existing, duplicate=True)
        message = ModelAgentMessage(
            message_id=self._new_message_id(),
            sender=sender,
            to=to,
            thread=thread,
            kind=kind,
            platform=platform,
            text=text,
            target_message_id=target or None,
            stable_id=request.stable_id.strip() or None,
            require_signed_reply=request.require_signed_reply,
            sent_at=self._clock().astimezone(UTC),
        )
        event_id = self._node.send(message)
        if event_id:
            message = message.model_copy(update={"message_id": event_id})
        return ModelAgentMessageSendResult(message=message)
