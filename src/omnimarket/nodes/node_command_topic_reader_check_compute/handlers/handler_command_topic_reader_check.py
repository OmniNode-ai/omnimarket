# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pure, deterministic command topic reader check handler."""

from __future__ import annotations

from omnimarket.models.command_topic_reader_check import (
    ModelCommandTopicReaderCheckRequest,
    ModelCommandTopicReaderCheckResult,
    ModelCommandTopicWithoutReader,
)


class HandlerCommandTopicReaderCheck:
    """Pure, deterministic command topic reader check handler."""

    def handle(
        self, request: ModelCommandTopicReaderCheckRequest
    ) -> ModelCommandTopicReaderCheckResult:
        findings: list[ModelCommandTopicWithoutReader] = []

        for topic_fact in sorted(request.topics, key=lambda fact: fact.topic):
            if not topic_fact.topic.startswith("onex.cmd."):
                continue
            if topic_fact.read_by:
                continue
            if not topic_fact.sent_by and not topic_fact.marked_read_elsewhere_by:
                continue
            findings.append(
                ModelCommandTopicWithoutReader(
                    topic=topic_fact.topic,
                    senders=tuple(sorted(set(topic_fact.sent_by))),
                    reply_declared_by=tuple(sorted(set(topic_fact.reply_declared_by))),
                )
            )

        return ModelCommandTopicReaderCheckResult(findings=tuple(findings))
