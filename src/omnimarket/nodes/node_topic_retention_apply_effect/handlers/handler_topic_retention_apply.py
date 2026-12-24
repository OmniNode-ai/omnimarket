# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Compare, and only when asked apply, the topic retention the settings store holds (OMN-28249).

A plan changes nothing. Both runs are refused when the listed topics' caps, counted over partitions and
replicas, do not fit the data volume's free space. An apply sets only the settings that differ and reads them
back before it reports them applied.
"""

from __future__ import annotations

import json
from typing import Literal

from pydantic import ValidationError

from omnimarket.nodes.node_topic_retention_apply_effect.models.model_topic_retention import (
    EnumRetentionMode,
    ModelTopicRetentionCommand,
    ModelTopicRetentionDifference,
    ModelTopicRetentionResult,
    ModelVolumeReading,
)
from omnimarket.nodes.node_topic_retention_apply_effect.overlay import (
    ModelTopicRetentionOverlay,
)
from omnimarket.nodes.node_topic_retention_apply_effect.protocols import (
    ProtocolDataVolume,
    ProtocolTopicRetentionBroker,
    TopicRetentionReadError,
    TopicRetentionWriteError,
)


class HandlerTopicRetentionApply:
    """Read live broker settings, compare with the overlay, plan or apply."""

    def __init__(
        self,
        *,
        overlay: ModelTopicRetentionOverlay,
        broker: ProtocolTopicRetentionBroker,
        volume: ProtocolDataVolume,
    ) -> None:
        self._overlay = overlay
        self._broker = broker
        self._volume = volume

    def _refused(
        self,
        command: ModelTopicRetentionCommand,
        reasons: tuple[str, ...],
        *,
        differences: tuple[ModelTopicRetentionDifference, ...] = (),
        wanted_total_bytes: int | None = None,
        volume_reading: ModelVolumeReading | None = None,
        changed_topics: tuple[str, ...] = (),
    ) -> ModelTopicRetentionResult:
        return ModelTopicRetentionResult(
            correlation_id=command.correlation_id,
            mode=command.mode,
            status="refused",
            refusal_reasons=reasons,
            differences=differences,
            wanted_total_bytes=wanted_total_bytes,
            volume=volume_reading,
            changed_topics=changed_topics,
        )

    def _result(
        self,
        command: ModelTopicRetentionCommand,
        status: Literal["planned", "applied"],
        *,
        differences: tuple[ModelTopicRetentionDifference, ...] = (),
        wanted_total_bytes: int | None = None,
        volume_reading: ModelVolumeReading | None = None,
        changed_topics: tuple[str, ...] = (),
    ) -> ModelTopicRetentionResult:
        return ModelTopicRetentionResult(
            correlation_id=command.correlation_id,
            mode=command.mode,
            status=status,
            differences=differences,
            wanted_total_bytes=wanted_total_bytes,
            volume=volume_reading,
            changed_topics=changed_topics,
        )

    def handle(self, command: ModelTopicRetentionCommand) -> ModelTopicRetentionResult:
        overlay_topics = self._overlay.topics
        topic_names = [t.topic for t in overlay_topics]

        # 1. Read live broker settings.
        try:
            live_map = dict(self._broker.read(topic_names))
        except TopicRetentionReadError as exc:
            return self._refused(command, (f"topics_unreadable:{exc}",))

        # 2. Check every overlay topic is present.
        missing = [name for name in topic_names if name not in live_map]
        if missing:
            return self._refused(
                command,
                tuple(f"topic_missing:{name}" for name in missing),
            )

        # 3. Read the data volume.
        try:
            volume_reading = self._volume.read()
        except TopicRetentionReadError as exc:
            return self._refused(command, (f"volume_unreadable:{exc}",))

        # 4. Compute differences per topic (retention.bytes before retention.ms).
        differences: list[ModelTopicRetentionDifference] = []
        for entry in overlay_topics:
            live = live_map[entry.topic]
            if entry.retention_bytes != live.retention_bytes:
                differences.append(
                    ModelTopicRetentionDifference(
                        topic=entry.topic,
                        setting="retention.bytes",
                        live=live.retention_bytes,
                        wanted=entry.retention_bytes,
                    )
                )
            if entry.retention_ms != live.retention_ms:
                differences.append(
                    ModelTopicRetentionDifference(
                        topic=entry.topic,
                        setting="retention.ms",
                        live=live.retention_ms,
                        wanted=entry.retention_ms,
                    )
                )

        # 5. Compute wanted_total_bytes.
        wanted_total_bytes = sum(
            entry.retention_bytes
            * live_map[entry.topic].partitions
            * live_map[entry.topic].replicas
            for entry in overlay_topics
        )

        # 6. Check caps fit in free space.
        if wanted_total_bytes > volume_reading.free_bytes:
            return self._refused(
                command,
                (
                    f"caps_exceed_free_space:{wanted_total_bytes}>{volume_reading.free_bytes}",
                ),
                differences=tuple(differences),
                wanted_total_bytes=wanted_total_bytes,
                volume_reading=volume_reading,
            )

        # 7. PLAN mode returns planned with no writes.
        if command.mode is EnumRetentionMode.PLAN:
            return self._result(
                command,
                "planned",
                differences=tuple(differences),
                wanted_total_bytes=wanted_total_bytes,
                volume_reading=volume_reading,
            )

        # 8. APPLY mode: write only differing settings per topic.
        changed_topics: list[str] = []
        for entry in overlay_topics:
            topic_diffs = [d for d in differences if d.topic == entry.topic]
            if not topic_diffs:
                continue
            settings: dict[str, int] = {d.setting: d.wanted for d in topic_diffs}
            try:
                self._broker.alter(entry.topic, settings)
            except TopicRetentionWriteError as exc:
                return self._refused(
                    command,
                    (f"change_failed:{entry.topic}:{exc}",),
                    differences=tuple(differences),
                    wanted_total_bytes=wanted_total_bytes,
                    volume_reading=volume_reading,
                    changed_topics=tuple(changed_topics),
                )
            changed_topics.append(entry.topic)

        # 9. Re-read and verify.
        try:
            live_after = dict(self._broker.read(topic_names))
        except TopicRetentionReadError:
            return self._refused(
                command,
                ("not_held_after_change",),
                differences=tuple(differences),
                wanted_total_bytes=wanted_total_bytes,
                volume_reading=volume_reading,
                changed_topics=tuple(changed_topics),
            )

        if any(
            (held := live_after.get(entry.topic)) is None
            or held.retention_bytes != entry.retention_bytes
            or held.retention_ms != entry.retention_ms
            for entry in overlay_topics
        ):
            return self._refused(
                command,
                ("not_held_after_change",),
                differences=tuple(differences),
                wanted_total_bytes=wanted_total_bytes,
                volume_reading=volume_reading,
                changed_topics=tuple(changed_topics),
            )

        return self._result(
            command,
            "applied",
            differences=tuple(differences),
            wanted_total_bytes=wanted_total_bytes,
            volume_reading=volume_reading,
            changed_topics=tuple(changed_topics),
        )


def events_of(
    result: ModelTopicRetentionResult, topics: dict[str, str]
) -> list[tuple[str, dict[str, object]]]:
    """Build the event list for *result* using the *topics* mapping."""
    role = f"topic_retention_{result.status}"
    body = result.model_dump(mode="json")
    return [
        (topics[role], body),
        (
            topics["topic_retention_run_completed"],
            {
                "correlation_id": result.correlation_id,
                "failed": int(result.failed),
            },
        ),
    ]


def answer_command(
    payload: bytes,
    handler: HandlerTopicRetentionApply,
    topics: dict[str, str],
) -> list[tuple[str, bytes]]:
    """One command message in, the events it produces out, each as (topic, JSON bytes).

    A payload that is not a command is answered with a typed failure event, never dropped.
    """
    try:
        command = ModelTopicRetentionCommand.model_validate_json(payload)
    except ValidationError as exc:
        fields = sorted(
            {".".join(str(p) for p in e["loc"]) or "<document>" for e in exc.errors()}
        )
        failure = {"correlation_id": "unknown", "failure": f"bad-payload:{fields}"}
        return [(topics["topic_retention_run_failed"], json.dumps(failure).encode())]
    return [
        (topic, json.dumps(body, sort_keys=True).encode())
        for topic, body in events_of(handler.handle(command), topics)
    ]


__all__ = ["HandlerTopicRetentionApply", "answer_command", "events_of"]
