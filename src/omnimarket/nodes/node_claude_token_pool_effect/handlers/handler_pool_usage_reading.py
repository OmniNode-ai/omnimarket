# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the logins no lane reports for, then publish the usage verdict command (OMN-27099).

A label a lane runs on has its usage recorded from that lane's stream. A label no lane uses is read
here: the pool's own credential probe under the label's token, asked for a ``stream-json`` answer,
stored by the pool's ``record_usage``. The usage verdict compute's command then goes out over the
pool's rows.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from uuid import uuid4

from pydantic import SecretStr

from omnimarket.models.delegation.model_claude_credential_probe import (
    ModelClaudeCredentialProbeReceipt,
    ModelClaudeCredentialProbeRequest,
    ModelClaudeUsageReport,
)
from omnimarket.models.model_pool_label_reading import ModelPoolLabelReading
from omnimarket.models.model_pool_usage_request import ModelPoolUsageRequest
from omnimarket.nodes.node_claude_token_pool_effect.models.model_claude_pool_usage_reading import (
    ModelPoolUsageReadingOperationRequest,
    ModelPoolUsageReadingRequest,
    ModelPoolUsageReadingResult,
)
from omnimarket.nodes.node_claude_token_pool_effect.models.model_claude_token_pool import (
    ModelClaudeTokenPoolRequest,
)
from omnimarket.nodes.node_claude_token_pool_effect.protocols.protocol_pool_usage_reading import (
    PoolUsageProbeFactory,
    PoolUsageProbeRunner,
    ProtocolPoolUsagePublisher,
    ProtocolPoolUsageReader,
    ProtocolPoolUsageRows,
)


class HandlerPoolLabelCall:
    """The call per label: the limit probe, run through a runner that asks for usage and keeps the answer."""

    def __init__(
        self,
        *,
        secret: Callable[[str], SecretStr | None],
        probe_with: PoolUsageProbeFactory,
        run: PoolUsageProbeRunner,
    ) -> None:
        self._secret = secret
        self._probe_with = probe_with
        self._run = run

    def read_usage(
        self, labels: Sequence[str]
    ) -> dict[str, tuple[ModelClaudeUsageReport, ...]]:
        """What one ``stream-json`` call under each label's token reported; nothing where it could not be read.

        Tokens are drawn one at a time; the calls then run side by side, inside the tick unit's run limit.
        """
        tokens: dict[str, SecretStr | None] = {}
        for label in labels:
            try:
                tokens[label] = self._secret(label)
            except Exception:  # a store that refuses one label never stops the others
                tokens[label] = None
        with ThreadPoolExecutor(max_workers=max(len(tokens), 1)) as calls:
            answers = calls.map(lambda label: self._read(label, tokens[label]), tokens)
        return dict(zip(tokens, answers, strict=True))

    def _read(
        self, label: str, token: SecretStr | None
    ) -> tuple[ModelClaudeUsageReport, ...]:
        printed: list[str] = []

        def ask(
            argv: Sequence[str], stdin: str, env: dict[str, str]
        ) -> tuple[int, str]:
            request = ModelClaudeCredentialProbeRequest.model_validate_json(stdin)
            asked = request.model_copy(update={"read_usage": True})
            code, out = self._run(argv, asked.model_dump_json() + "\n", env)
            # the probe module prints its receipt as one JSON line
            printed.extend(x for x in out.splitlines() if x.startswith("{"))
            return code, out

        try:
            self._probe_with(lambda _: token, ask).probe(label)
            receipt = ModelClaudeCredentialProbeReceipt.model_validate_json(printed[-1])
        except Exception:  # one label that cannot be read never stops the others
            return ()
        return receipt.usage


class HandlerPoolUsageReading:
    """One pass: read each label that holds no fresh reading, then publish over every row."""

    def __init__(
        self,
        *,
        pool: ProtocolPoolUsageRows,
        reader: ProtocolPoolUsageReader,
        publisher: ProtocolPoolUsagePublisher | None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._pool = pool
        self._reader = reader
        self._publisher = publisher
        self._now = now

    def handle(
        self, request: ModelPoolUsageReadingRequest
    ) -> ModelPoolUsageReadingResult:
        now = self._now()
        max_age = request.policy.max_reading_age_seconds
        due = [
            row.label
            for row in self._rows()
            # a revoked login answers no call; a reading the verdict still trusts is not read again
            if not row.revoked
            and (row.read_at is None or (now - row.read_at).total_seconds() > max_age)
        ]
        answers = self._reader.read_usage(due)
        read: list[str] = []
        unread: list[str] = []
        for label in due:
            reports = answers.get(label, ())
            for report in reports:
                self._record(label, report)
            (read if reports else unread).append(label)
        command = ModelPoolUsageRequest(
            now=self._now(),
            policy=request.policy,
            readings=self._rows(),
            correlation_id=uuid4(),
        )
        return ModelPoolUsageReadingResult(
            correlation_id=command.correlation_id,
            labels_read=tuple(read),
            labels_unread=tuple(unread),
            command_state=self._publish(request.command_topic, command),
        )

    def _rows(self) -> tuple[ModelPoolLabelReading, ...]:
        return self._pool.handle(
            ModelClaudeTokenPoolRequest(operation="status")
        ).readings

    def _record(self, label: str, report: ModelClaudeUsageReport) -> None:
        resets_at = (
            None
            if report.resets_at is None
            else datetime.fromtimestamp(report.resets_at, UTC)
        )
        self._pool.handle(
            ModelClaudeTokenPoolRequest(
                operation="record_usage",
                label=label,
                window=report.window,
                utilization=report.utilization,
                resets_at=resets_at,
            )
        )

    def _publish(self, topic: str, command: ModelPoolUsageRequest) -> str:
        if self._publisher is None:
            return "no_bus"
        try:
            self._publisher.publish(topic, command)
        except Exception as exc:
            return f"publish_failed:{type(exc).__name__}"
        return "published"


class HandlerPoolUsageReadingOperation:
    """Envelope-shaped handler for the ``usage_reading`` operation.

    The reading pass takes ports (pool, call, publisher), so this wrapper takes none and assembles the
    production ports per request, through the same path the tick uses.
    """

    def handle(
        self, request: ModelPoolUsageReadingOperationRequest
    ) -> ModelPoolUsageReadingResult:
        from omnimarket.nodes.node_claude_token_pool_effect.runtime_claude_token_pool import (
            run_usage_reading,
        )

        return run_usage_reading(request.host, registry_root=request.registry_root)


__all__ = [
    "HandlerPoolLabelCall",
    "HandlerPoolUsageReading",
    "HandlerPoolUsageReadingOperation",
]
