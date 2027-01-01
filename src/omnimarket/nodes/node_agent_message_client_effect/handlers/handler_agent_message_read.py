# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Check a read request, ask the agent message node for the messages, and fold retracts and upvotes into the answer."""

from __future__ import annotations

from datetime import UTC, datetime
from importlib import resources
from pathlib import Path

import yaml

from omnimarket.enums.enum_agent_message_kind import TARGETED_KINDS
from omnimarket.handlers.operating_limits import LimitsUnreadError, read_limits
from omnimarket.models.model_operating_limits import ModelCommandTimeout
from omnimarket.nodes.node_agent_message_client_effect.handlers.handler_agent_message_send import (
    READ_WINDOW,
    check_recipient,
    kind_names,
)
from omnimarket.nodes.node_agent_message_client_effect.models.model_agent_message import (
    EnumAgentMessageKind,
    ModelAgentMessage,
    ModelAgentMessageQuery,
)
from omnimarket.nodes.node_agent_message_client_effect.models.model_agent_message_request import (
    ModelAgentMessageReadRequest,
    ModelAgentMessageReadResult,
)
from omnimarket.nodes.node_agent_message_client_effect.models.refusal import (
    AgentMessageRefusalError,
    EnumAgentMessageRefusal,
)
from omnimarket.nodes.node_agent_message_client_effect.ports.protocol_agent_message_node import (
    ProtocolAgentMessageNode,
)

_MAX_LIMIT = 1000


def parse_since(raw: str) -> datetime:
    """Parse an ISO-8601 timestamp; a value with no zone is read as UTC."""
    try:
        parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        raise AgentMessageRefusalError(
            EnumAgentMessageRefusal.BAD_SINCE,
            f"{raw!r} is not an ISO-8601 timestamp such as 2026-11-23T13:00:00Z",
        ) from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def fold_references(
    messages: tuple[ModelAgentMessage, ...],
) -> tuple[frozenset[str], dict[str, int]]:
    """The ids of retracted messages and the vote count per message id.

    A retract counts only when its sender is the sender of the message it names, so a forged retract on the topic
    changes nothing. An upvote counts once per sender per message; a retract or upvote naming a message not in
    ``messages`` is ignored.
    """
    originals = {m.message_id: m for m in messages if m.kind not in TARGETED_KINDS}
    retracted = {
        m.target_message_id
        for m in messages
        if m.kind is EnumAgentMessageKind.RETRACT
        and m.target_message_id in originals
        and originals[m.target_message_id].sender == m.sender
    }
    voters: dict[str, set[str]] = {}
    for m in messages:
        if m.kind is EnumAgentMessageKind.UPVOTE and m.target_message_id in originals:
            voters.setdefault(m.target_message_id, set()).add(m.sender)
    return frozenset(t for t in retracted if t), {
        target: len(senders) for target, senders in voters.items()
    }


class HandlerAgentMessageRead:
    """Read the messages addressed to one recipient, oldest first, with vote counts and retracted ones hidden."""

    def __init__(self, node: ProtocolAgentMessageNode) -> None:
        self._node = node

    def handle(
        self, request: ModelAgentMessageReadRequest
    ) -> ModelAgentMessageReadResult:
        to = check_recipient(request.to)
        if not 1 <= request.limit <= _MAX_LIMIT:
            raise AgentMessageRefusalError(
                EnumAgentMessageRefusal.BAD_LIMIT,
                f"--limit is between 1 and {_MAX_LIMIT}; got {request.limit}",
            )
        kind: EnumAgentMessageKind | None = None
        raw_kind = (request.kind or "").strip()
        if raw_kind:
            try:
                kind = EnumAgentMessageKind(raw_kind)
            except ValueError:
                raise AgentMessageRefusalError(
                    EnumAgentMessageRefusal.UNKNOWN_KIND,
                    f"{request.kind!r} is not a kind; one of {kind_names()}",
                ) from None
        thread = (request.thread or "").strip() or None
        since = parse_since(request.since) if request.since else None
        # The node's answer is cut by count, so ask for its whole window: a vote or retract past the cut would be lost.
        report = self._node.read(
            ModelAgentMessageQuery(to=to, thread=thread, since=since, limit=READ_WINDOW)
        )
        ordered = tuple(sorted(report.messages, key=lambda m: m.sent_at))
        retracted, votes = fold_references(ordered)
        shown = tuple(
            m
            for m in ordered
            if (m.kind is kind if kind is not None else m.kind not in TARGETED_KINDS)
            and m.message_id not in retracted
        )
        kept = shown[-request.limit :]
        return ModelAgentMessageReadResult(
            messages=kept,
            votes={
                m.message_id: votes[m.message_id] for m in kept if m.message_id in votes
            },
            retracted=len(retracted),
            unverified=report.unverified,
            rejections=report.rejections,
        )


def client_settings(
    block: str,
    overlay: Path | None,
    record: str,
    timeout_key: str,
    refusal: type[ValueError],
) -> dict[str, object]:
    """Read a client configuration. An overlay cannot replace a measured timeout."""

    def mapping(text: str, source: str) -> dict[str, object]:
        try:
            document = yaml.safe_load(text)
        except yaml.YAMLError:
            raise refusal(f"{source} is not YAML") from None
        if not isinstance(document, dict):
            raise refusal(f"{source} is not a mapping")
        return document

    contract = resources.files(
        "omnimarket.nodes.node_agent_message_client_effect"
    ).joinpath("contract.yaml")
    declared = mapping(contract.read_text(encoding="utf-8"), "contract.yaml").get(block)
    if not isinstance(declared, dict):
        raise refusal(f"contract.yaml declares no {block} block")
    merged: dict[str, object] = dict(declared)
    if overlay is not None:
        try:
            text = overlay.read_text(encoding="utf-8")
        except OSError as exc:
            raise refusal(
                f"cannot read the settings file {overlay}: {exc.strerror}"
            ) from None
        merged.update(mapping(text, str(overlay)))
    try:
        merged[timeout_key] = read_limits(record, ModelCommandTimeout).timeout_s
    except LimitsUnreadError as exc:
        raise refusal(str(exc)) from exc
    return merged
