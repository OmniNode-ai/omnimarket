"""HandlerProjectionLiveEvents — project platform bus events into live_events table.

Consumes the operator-relevant platform, delegation, and node-generation
topics declared by contract.yaml. The contract is the topic authority; this
handler normalises every declared envelope into one queryable row shape.

UPSERTs into live_events table keyed on event_id.
Projection-API serves /projection/onex.snapshot.projection.live-events.v1.

Target table schema:
  id UUID PRIMARY KEY DEFAULT gen_random_uuid()
  event_id TEXT UNIQUE NOT NULL
  type TEXT NOT NULL
  timestamp TIMESTAMPTZ NOT NULL
  source TEXT NOT NULL
  topic TEXT NOT NULL
  summary TEXT NOT NULL DEFAULT ''
  payload TEXT NOT NULL DEFAULT ''
  correlation_id TEXT
  created_at TIMESTAMPTZ DEFAULT NOW()
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from omnimarket.projection.protocol_database import DatabaseAdapter

TABLE = "live_events"
CONFLICT_KEY = "event_id"
MAX_ROWS = 1000


def _classify_topic(topic: str) -> tuple[str, str]:
    """Derive (event_type, source) from the topic naming convention.

    Topics follow ``onex.evt.<service>.<action>.v<N>`` — all subscribe_topics
    for this node are declared in contract.yaml; no literal topic strings are
    needed here. Classification is derived from the action segment. Ordered
    lifecycle checks keep inference, evaluation, delegation, and routing truth
    distinct instead of collapsing the whole delegation chain into ROUTING.
    """
    parts = topic.split(".")
    # Extract service segment: onex.evt.<service>.*
    service = parts[2] if len(parts) > 2 else "platform"

    topic_lower = topic.lower()
    action = parts[-2].lower() if len(parts) > 1 else ""
    if "failed" in topic_lower or "error" in topic_lower:
        return "ERROR", service
    if ".cmd." in topic_lower:
        return "COMMAND", service
    if action == "routing-decision":
        return "ROUTING", service
    if action == "inference-response":
        return "INFERENCE", service
    if action in {"quality-gate-result", "delegation-judge-verdict"}:
        return "EVALUATION", service
    if (
        "delegation" in action
        or action.startswith("delegate-skill-")
        or action == "task-delegated"
    ):
        return "DELEGATION", service
    if "state-change" in topic_lower or "transformation" in topic_lower:
        return "TRANSFORMATION", service
    return "ACTION", service


def _resolve_event_id(raw: dict[str, Any]) -> str:
    """Return event_id from the raw payload, generating one if absent."""
    for key in ("event_id", "eventId", "id", "entry_id"):
        candidate = raw.get(key)
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return str(uuid4())


# OMN-27474 AC41: fields that carry what was asked, what was answered, or model text quoting the answer. The table is
# platform-wide with no tenant column, so none of them is ever stored, at any depth. The set is the egress scrub's
# never-retained set (omnibase_infra OMN-19439, MD-42) plus the system prompt, chat messages and the task text, and
# (review of omnimarket#8512) every other field on the subscribed delegation topics that carries the user's words or
# model text: the packed context, acceptance criteria, failure reasons, rule details, repair prompt, validated output
# and the response contract.
_NEVER_STORED_TEXT_FIELDS = frozenset(
    {
        "prompt_text",
        "prompt",
        "system_prompt",
        "user_prompt",
        "messages",
        "task_description",
        "response",
        "response_text",
        "content",
        "answer",
        "completion",
        "output_text",
        "error_message",
        "reasoning_preamble",
        "acceptance_detail",
        "response_contract_evidence",
        "budget_evidence",
        "quality_gates_failed",
        "failed_acceptance_criteria",
        "secret_ref",
        "context_pack",
        "acceptance_criteria",
        "failure_reason",
        "failure_reasons",
        "terminal_failure_reason",
        "contract_failure_reasons",
        "abort_reason",
        "detail",
        "repair_prompt",
        "validated_output",
        "response_contract",
        "response_contract_instruction",
        "response_format",
        "output",
        "text",
        "instructions",
    }
)

# A field no list names yet is still dropped when its name says it holds prompt, answer or failure text. A number or
# a flag under such a name (prompt_tokens, has_prompt) is a count, never text, and is kept.
_TEXT_FIELD_NAME = re.compile(
    r"prompt|_text$|_content$|_output$|failure_reason|_instructions?$|criteria",
    re.IGNORECASE,
)


def _is_text_field(key: str, value: Any) -> bool:
    if key in _NEVER_STORED_TEXT_FIELDS:
        return True
    if value is None or isinstance(value, (bool, int, float)):
        return False
    return bool(_TEXT_FIELD_NAME.search(key))


def _without_text(value: Any) -> Any:
    """``value`` with every never-stored text field removed, at any depth (OMN-27474 AC41)."""
    if isinstance(value, dict):
        return {
            key: _without_text(item)
            for key, item in value.items()
            if not _is_text_field(str(key), item)
        }
    if isinstance(value, (list, tuple)):
        return [_without_text(item) for item in value]
    return value


def _resolve_summary(raw: dict[str, Any], topic: str) -> str:
    """Return a human-readable summary line from the raw payload."""
    for key in (
        "summary",
        "message",
        "description",
        "reason",
        "detail",
        "task_type",
        "status",
    ):
        candidate = raw.get(key)
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()[:512]
    return topic


def _resolve_timestamp(raw: dict[str, Any]) -> str:
    """Return ISO 8601 timestamp from payload or generate now()."""
    for key in ("timestamp", "emitted_at", "created_at", "occurred_at"):
        candidate = raw.get(key)
        if isinstance(candidate, str) and candidate:
            return candidate
    return datetime.now(tz=UTC).isoformat()


def _resolve_correlation_id(raw: dict[str, Any]) -> str | None:
    """Return correlation_id from the raw payload if present."""
    for key in ("correlation_id", "correlationId", "corr_id"):
        candidate = raw.get(key)
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return None


def _resolve_source(raw: dict[str, Any], fallback: str) -> str:
    """Return the originating component as a string.

    Producers disagree on the shape of ``source``: the delegate-skill command
    carries a list of client names (``["claude-code"]``). A non-string value
    used to fail ``ModelLiveEvent`` validation and wedge the consumer on that
    offset, so a list of strings is joined and any other non-string value falls
    through to the next candidate and finally the topic-derived service.
    """
    for key in ("source", "service_name", "node_name"):
        candidate = raw.get(key)
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
        if isinstance(candidate, list | tuple):
            parts = [
                item.strip()
                for item in candidate
                if isinstance(item, str) and item.strip()
            ]
            if parts:
                return ",".join(parts)
    return fallback


class ModelLiveEvent(BaseModel):
    """Normalised live event — the canonical projection input model.

    All fields are derived from the raw platform event payloads so the handler
    can accept any subscribe_topic with a uniform interface.
    """

    model_config = ConfigDict(frozen=True, extra="ignore", populate_by_name=True)

    event_id: str = Field(
        default_factory=lambda: str(uuid4()),
        description="Dedup key. Sourced from id/entry_id/event_id in the raw event.",
    )
    type: str = Field(
        default="ACTION",
        description=(
            "Topic-derived event class: COMMAND, ROUTING, INFERENCE, EVALUATION, "
            "DELEGATION, ACTION, TRANSFORMATION, or ERROR."
        ),
    )
    timestamp: str = Field(
        default_factory=lambda: datetime.now(tz=UTC).isoformat(),
        description="ISO 8601 timestamp of the source event.",
    )
    source: str = Field(
        default="platform",
        description="Originating service or component.",
    )
    topic: str = Field(..., description="Kafka topic the event was consumed from.")
    summary: str = Field(
        default="",
        description="Human-readable one-line summary of the event.",
    )
    payload: str = Field(
        default="{}",
        description="JSON-serialised raw event payload (stored as text).",
    )
    correlation_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("correlation_id", "correlationId"),
        description="Optional correlation ID for cross-event tracing.",
    )

    @classmethod
    def from_raw(
        cls,
        raw: dict[str, Any],
        topic: str,
        *,
        envelope_id: UUID | None = None,
    ) -> ModelLiveEvent:
        """Construct from a raw event dict and the source topic string.

        Applies topic-derived defaults for fields not present in the payload
        so every consumer topic maps cleanly to the canonical model.
        """
        topic_type, topic_source = _classify_topic(topic)
        # OMN-27474 AC41: the stored payload and summary never carry prompt or answer text.
        stored = _without_text(raw)
        return cls(
            event_id=str(envelope_id)
            if envelope_id is not None
            else _resolve_event_id(raw),
            # The contract-declared source topic owns lifecycle classification.
            # Payload fields named type/event_type are domain data and must not
            # relabel an inference response as routing (or any other class).
            type=topic_type,
            timestamp=_resolve_timestamp(raw),
            source=_resolve_source(raw, topic_source),
            topic=topic,
            summary=_resolve_summary(stored, topic),
            payload=json.dumps(stored, default=str),
            correlation_id=_resolve_correlation_id(raw),
        )


class ModelProjectionResult(BaseModel):
    """Result of a single live-event projection operation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rows_upserted: int = Field(default=0, ge=0)
    table: str = Field(default=TABLE)
    event_id: str = Field(default="")


class HandlerProjectionLiveEvents:
    """Project platform bus events into the live_events table.

    All projection methods are pure with respect to I/O — the DatabaseAdapter
    is injected. No network calls, no Kafka I/O in this class.
    """

    def handle(self, input_data: dict[str, object]) -> dict[str, object]:
        """RuntimeLocal handler protocol shim.

        Expects input_data to contain:
          - ``_db``: DatabaseAdapter instance
          - ``_topic``: source Kafka topic string
          - All other keys: raw event payload fields
        """
        db_raw = input_data.pop("_db", None)
        if not isinstance(db_raw, DatabaseAdapter):
            raise TypeError("handle() requires a DatabaseAdapter in input_data['_db']")

        topic = input_data.pop("_topic", "")
        if not isinstance(topic, str) or not topic.strip():
            raise ValueError(
                "handle() requires input_data['_topic'] as a non-empty string"
            )

        envelope_id = input_data.pop("_envelope_id", None)
        if envelope_id is not None and not isinstance(envelope_id, UUID):
            raise TypeError("input_data['_envelope_id'] must be a UUID when present")

        raw: dict[str, Any] = dict(input_data)
        event = ModelLiveEvent.from_raw(raw, topic, envelope_id=envelope_id)
        result = self.project(event, db_raw)
        return result.model_dump(mode="json")

    def project(
        self,
        event: ModelLiveEvent,
        db: DatabaseAdapter,
    ) -> ModelProjectionResult:
        """UPSERT a live event row into the live_events table.

        OMN-15705: the contract declares ``access: write`` (no read) for
        ``live_events`` -- deliberately, per least-privilege. ``created_at``
        is intentionally omitted from the row dict rather than read back and
        re-supplied: the table declares ``created_at TIMESTAMPTZ NOT NULL
        DEFAULT NOW()`` (``migrations/0000_create_live_events.sql``), and the
        upsert's ``ON CONFLICT ... DO UPDATE SET`` only touches columns
        present in the row dict (``DatabaseAdapter`` implementations agree on
        this no-clobber-merge shape, OMN-15598) -- so a first-seen event_id
        gets ``NOW()`` from the column default and a repeat event_id leaves
        the stored ``created_at`` untouched, with zero reads.
        """
        row: dict[str, object] = {
            "event_id": event.event_id,
            "type": event.type,
            "timestamp": event.timestamp,
            "source": event.source,
            "topic": event.topic,
            "summary": event.summary,
            "payload": event.payload,
            "correlation_id": event.correlation_id,
        }
        ok = db.upsert(TABLE, CONFLICT_KEY, row)
        return ModelProjectionResult(
            rows_upserted=1 if ok else 0,
            event_id=event.event_id,
        )


__all__: list[str] = [
    "CONFLICT_KEY",
    "MAX_ROWS",
    "TABLE",
    "HandlerProjectionLiveEvents",
    "ModelLiveEvent",
    "ModelProjectionResult",
]
