# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Map one record of the agent message topic to the row it writes.

Every record becomes a row. A readable message is an ``ok`` row; a record with nothing in it (dropped), bytes that are not
a JSON object (unreadable) or a message the shared agent message model refuses (refused) is a ``refused`` row that names
the reason, so no record disappears without a count. The sender proof is deployed (contract ``sender_proof.deployed``): ``read`` verifies each
record's sender against the registry, a spoofed or unknown sender is a refused row with a typed
verification reason, and a legacy message is an ok unverified row until the cutover.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Final

from pydantic import ValidationError

from omnimarket.enums.enum_agent_message_verification_reason import (
    EnumAgentMessageVerificationReason,
)
from omnimarket.handlers.agent_message.verifier import (
    AgentMessageVerificationError,
    AgentMessageVerifier,
    classify_validation_error,
    validation_detail,
)
from omnimarket.models.agent_message.model_agent_message import ModelAgentMessage
from omnimarket.nodes.node_projection_agent_message.models import (
    EnumAgentMessageRefusalReason,
    EnumAgentMessageRowStatus,
    ModelAgentMessageDelivery,
    ModelAgentMessageRow,
)
from omnimarket.protocols.protocol_agent_sender_registry import (
    ProtocolAgentSenderRegistry,
)

_WIRE_FIELDS: Final[tuple[str, ...]] = (
    "from",
    "to",
    "thread",
    "kind",
    "text",
    "sent_at",
    "platform",
)
MAX_EXCERPT_CHARS: Final[int] = 2000
# The kinds that act on another message. The shared message model's kind enum may not carry them yet, so they are read as a
# plain message and the kind is put back; the target is the message id the control's text names.
CONTROL_KINDS: Final[frozenset[str]] = frozenset({"retract", "upvote"})


def _now() -> datetime:
    return datetime.now(UTC)


def _message_id(inner: dict[str, object]) -> str | None:
    value = inner.get("message_id")
    return value.strip()[:200] or None if isinstance(value, str) else None


class AgentMessageProjector:
    """Validate one delivery and return its row."""

    def __init__(
        self,
        clock: Callable[[], datetime] = _now,
        dlq_topics: Sequence[str] = (),
    ) -> None:
        self._clock = clock
        self._dlq_topics = tuple(dlq_topics)

    def dlq_envelope(
        self, request: ModelAgentMessageDelivery, row: ModelAgentMessageRow
    ) -> tuple[str, bytes] | None:
        """The dead-letter copy of a refused row: the contract's dlq_topics entry and the record's place and reason; None for a readable message."""
        if row.status is EnumAgentMessageRowStatus.OK or not self._dlq_topics:
            return None
        record = {
            "topic": request.topic,
            "partition": request.partition,
            "offset": request.offset,
            "refusal_reason": row.refusal_reason.value if row.refusal_reason else None,
            "refusal_detail": row.refusal_detail,
            "excerpt": row.text,
            "verification_reason": row.verification_reason.value
            if row.verification_reason
            else None,
        }
        return self._dlq_topics[0], json.dumps(record, sort_keys=True).encode()

    def handle(self, request: ModelAgentMessageDelivery) -> ModelAgentMessageRow:
        decoded: object = request.payload
        if decoded is None and request.raw is not None:
            if not request.raw:
                return self._refused(request, EnumAgentMessageRefusalReason.DROPPED)
            try:
                decoded = json.loads(request.raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                excerpt = request.raw.decode("utf-8", errors="replace")[
                    :MAX_EXCERPT_CHARS
                ]
                return self._refused(
                    request,
                    EnumAgentMessageRefusalReason.UNREADABLE,
                    detail="the record is not JSON",
                    text=excerpt,
                )
        if decoded is None or decoded == {}:
            return self._refused(request, EnumAgentMessageRefusalReason.DROPPED)
        if not isinstance(decoded, dict):
            return self._refused(
                request,
                EnumAgentMessageRefusalReason.UNREADABLE,
                detail="the record is not a JSON object",
                text=str(decoded)[:MAX_EXCERPT_CHARS],
            )
        inner = decoded.get("payload", decoded)
        if not isinstance(inner, dict):
            return self._refused(
                request,
                EnumAgentMessageRefusalReason.UNREADABLE,
                detail="the payload is not a JSON object",
            )
        wire = {key: inner[key] for key in _WIRE_FIELDS if key in inner}
        control_kind = wire["kind"] if wire.get("kind") in CONTROL_KINDS else None
        if control_kind is not None:
            wire["kind"] = "message"
        try:
            message = ModelAgentMessage.model_validate(wire)
        except ValidationError as exc:
            detail = "; ".join(
                f"{'.'.join(str(p) for p in err['loc']) or 'message'}: {err['msg']}"
                for err in exc.errors()
            )
            return self._refused(
                request,
                EnumAgentMessageRefusalReason.REFUSED,
                detail=detail,
                verification_reason=classify_validation_error(exc),
            )
        return ModelAgentMessageRow(
            source_partition=request.partition,
            source_offset=request.offset,
            status=EnumAgentMessageRowStatus.OK,
            from_agent=message.sender,
            to_agent=message.to,
            thread=message.thread,
            kind=str(control_kind) if control_kind else message.kind.value,
            message_id=_message_id(inner),
            target_message_id=message.text if control_kind else None,
            platform=message.platform.value,
            text=message.text,
            sent_at=message.sent_at,
            broker_at=request.broker_time,
            sender_verified=False,
            projected_at=self._clock(),
        )

    async def read(
        self, request: ModelAgentMessageDelivery, registry: ProtocolAgentSenderRegistry
    ) -> ModelAgentMessageRow:
        """The row of ``handle``, with the record's sender verified against ``registry``."""
        row = self.handle(request)
        if row.status is not EnumAgentMessageRowStatus.OK:
            return row
        inner = self._inner(request)
        if inner is None:
            return row
        allowed = {
            key
            for name, field in ModelAgentMessage.model_fields.items()
            for key in (field.alias, name)
            if key is not None
        }
        payload = {key: value for key, value in inner.items() if key in allowed}
        try:
            message = ModelAgentMessage.model_validate(payload)
        except ValidationError as exc:
            if "sender_proof" in inner:
                reason = classify_validation_error(exc)
                return self._refused(
                    request,
                    EnumAgentMessageRefusalReason.REFUSED,
                    detail=f"{reason.value}: {validation_detail(exc)}",
                    verification_reason=reason,
                )
            if not await registry.accepts_legacy():
                return self._refused(
                    request,
                    EnumAgentMessageRefusalReason.REFUSED,
                    detail=f"{EnumAgentMessageVerificationReason.MISSING_PROOF.value}: {validation_detail(exc)}",
                    verification_reason=EnumAgentMessageVerificationReason.MISSING_PROOF,
                )
            return row
        try:
            verified = await AgentMessageVerifier(registry).verify(message)
        except AgentMessageVerificationError as exc:
            return self._refused(
                request,
                EnumAgentMessageRefusalReason.REFUSED,
                detail=f"{exc.reason.value}: {exc.detail}",
                verification_reason=exc.reason,
            )
        return row.model_copy(update={"sender_verified": bool(verified)})

    def _inner(self, request: ModelAgentMessageDelivery) -> dict[str, object] | None:
        decoded: object = request.payload
        if decoded is None and request.raw is not None:
            if not request.raw:
                return None
            try:
                decoded = json.loads(request.raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                return None
        if not isinstance(decoded, dict):
            return None
        inner = decoded.get("payload", decoded)
        return inner if isinstance(inner, dict) else None

    def _refused(
        self,
        request: ModelAgentMessageDelivery,
        reason: EnumAgentMessageRefusalReason,
        *,
        detail: str | None = None,
        text: str | None = None,
        verification_reason: EnumAgentMessageVerificationReason | None = None,
    ) -> ModelAgentMessageRow:
        return ModelAgentMessageRow(
            source_partition=request.partition,
            source_offset=request.offset,
            status=EnumAgentMessageRowStatus.REFUSED,
            refusal_reason=reason,
            refusal_detail=detail,
            verification_reason=verification_reason,
            text=text,
            broker_at=request.broker_time,
            projected_at=self._clock(),
        )


__all__ = ["CONTROL_KINDS", "MAX_EXCERPT_CHARS", "AgentMessageProjector"]
