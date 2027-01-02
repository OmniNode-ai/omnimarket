# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read routes and event sinks of the moved ledger reader: in-memory and real backend."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import subprocess
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from omnibase_infra.event_bus.models.config import ModelKafkaEventBusConfig

from omnimarket.nodes.node_work_ledger_reader_effect.models import (
    ModelBusSessionReadRoute,
    ModelCommandReadRoute,
    ModelInMemoryReadRoute,
    ModelPointAnswer,
    ModelPointQuery,
    ModelReaderEvent,
)
from omnimarket.nodes.node_work_ledger_reader_effect.protocols import (
    ProtocolLedgerPointRead,
)


class ReaderRouteError(RuntimeError):
    """The overlay names a route this host cannot build."""


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _when(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def open_claims_query() -> ModelPointQuery:
    """The point query that counts the open claims, so a caller never imports the model."""
    return ModelPointQuery(query="open-claims")


def _now() -> datetime:
    return datetime.now(UTC)


def _request(
    query: ModelPointQuery,
    correlation_id: str,
    *,
    deadline: datetime | None = None,
    sender: str | None = None,
) -> dict[str, object]:
    """The wire request; ``deadline`` is the instant this caller stops waiting (OMN-26609) and
    ``sender`` names the caller for the member's counting line (OMN-27953)."""
    request: dict[str, object] = {
        "correlation_id": correlation_id,
        "query": query.query,
    }
    if deadline is not None:
        request["deadline"] = _stamp(deadline)
    if sender is not None:
        request["sender"] = sender
    if query.lanes:
        request["lanes"] = list(query.lanes)
    if query.lane:
        request["lane"] = query.lane
    if query.ticket:
        request["ticket"] = query.ticket
    if query.row_ref:
        request["row_ref"] = query.row_ref
    if query.since is not None:
        request["since"] = _stamp(query.since)
    if query.until is not None:
        request["until"] = _stamp(query.until)
    if query.term:
        request["term"] = query.term
    if query.kinds:
        request["kinds"] = list(query.kinds)
    if query.limit is not None:
        request["limit"] = query.limit
    if query.page_size is not None:
        request["page_size"] = query.page_size
    if query.cursor is not None:
        request["cursor"] = query.cursor
    if query.lines_only:
        request["lines_only"] = True
    if query.claims_since is not None:
        request["claims_since"] = _stamp(query.claims_since)
    if query.repo:
        request["repo"] = query.repo
    return request


def answer_from_json(
    answer: Mapping[str, Any], correlation_id: str
) -> ModelPointAnswer:
    """The query node's typed answer, reduced to what a reader uses. Never raises."""
    if answer.get("correlation_id") != correlation_id:
        return ModelPointAnswer(error="answer-for-another-request")
    refusal = answer.get("refusal")
    if answer.get("status") == "refused" and isinstance(refusal, Mapping):
        # The node's typed refusal keeps its reason (OMN-18645), as the bus client's message does.
        return ModelPointAnswer(
            error=(
                "node-error:node refused the request: "
                f"{str(refusal.get('suggestion'))[:200]}"
            )
        )
    if answer.get("error") or answer.get("status", "ok") != "ok":
        return ModelPointAnswer(error=f"node-error:{str(answer.get('error'))[:200]}")
    lines = answer.get("lines") or ()
    if not isinstance(lines, list | tuple) or not all(
        isinstance(x, str) for x in lines
    ):
        return ModelPointAnswer(error="answer-lines-malformed")
    freshness = answer.get("freshness")
    projected = (
        _when(freshness.get("newest_projected_at"))
        if isinstance(freshness, Mapping)
        else None
    )
    parity = answer.get("parity")
    matched = answer.get("matched", 0)
    cursor = answer.get("next_cursor")
    try:
        watermark = _when(answer.get("watermark"))
    except ValueError:
        return ModelPointAnswer(error="answer-watermark-malformed")
    return ModelPointAnswer(
        lines=tuple(lines),
        matched=matched if isinstance(matched, int) else 0,
        # A rows answer has no point-query watermark; its freshness stands in for it.
        watermark=watermark or projected,
        newest_projected_at=projected,
        parity=str(parity.get("status"))
        if isinstance(parity, Mapping) and parity.get("status")
        else None,
        unreceipted_days=_unreceipted_days(parity),
        next_cursor=cursor if isinstance(cursor, str) and cursor else None,
    )


def _unreceipted_days(parity: object) -> tuple[str, ...]:
    """The days the parity answer lists with no receipt row behind them."""
    days = parity.get("days") if isinstance(parity, Mapping) else None
    if not isinstance(days, list):
        return ()
    return tuple(
        str(day.get("day"))
        for day in days
        if isinstance(day, Mapping) and not day.get("receipt_row_id")
    )


_REFUSAL_LINE = re.compile(r"^Error: .+$", re.MULTILINE)
_CAUSE_CHARS = 400


def _stderr_cause(stderr: str) -> str:
    """The cause a failed read command printed, as a ``:<line>`` suffix, or nothing when it printed none.

    The read command ends ``Error: Work-ledger read refused (<ExceptionClass>): <reason>`` on stderr and exits 1 for a refusal, a bus
    timeout and an answer over the node's byte bound alike. Keeping only the exit code hid which of the three it was: the pool snapshot
    read ``read-command-exit-1`` for hours with no cause (OMN-27528), and the friction rollup's smaller-page retry matches the bound
    text, which the exit code alone never carried (OMN-22987).
    """
    found = _REFUSAL_LINE.search(stderr)
    if found is None:
        return ""
    return ":" + found.group(0)[:_CAUSE_CHARS]


class CommandPointRead:
    """The real backend: one typed request on stdin of the bus read command, one JSON answer."""

    def __init__(
        self,
        argv: Sequence[str],
        timeout_seconds: int,
        new_id: Callable[[], str] = lambda: str(uuid.uuid4()),
        *,
        stamp_deadline: bool = False,
        clock: Callable[[], datetime] = _now,
        sender: str | None = None,
    ) -> None:
        self._argv = list(argv)
        self._timeout = timeout_seconds
        self._new_id = new_id
        self._stamp_deadline = stamp_deadline
        self._clock = clock
        self._sender = sender

    def read(self, query: ModelPointQuery) -> ModelPointAnswer:
        correlation_id = self._new_id()
        deadline = (
            self._clock() + timedelta(seconds=self._timeout)
            if self._stamp_deadline
            else None
        )
        try:
            done = subprocess.run(
                self._argv,
                input=json.dumps(
                    _request(
                        query, correlation_id, deadline=deadline, sender=self._sender
                    )
                ),
                capture_output=True,
                text=True,
                timeout=self._timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return ModelPointAnswer(error=f"read-command-failed:{type(exc).__name__}")
        if done.returncode != 0:
            return ModelPointAnswer(
                error=f"read-command-exit-{done.returncode}{_stderr_cause(done.stderr)}"
            )
        for line in reversed(done.stdout.splitlines()):
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                parsed = json.loads(line)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                return answer_from_json(parsed, correlation_id)
        return ModelPointAnswer(error="read-answer-not-json")


class InMemoryPointRead:
    """The in-memory default: a fixed answer per query kind, and a log of every request."""

    def __init__(self, answers: Mapping[str, ModelPointAnswer] | None = None) -> None:
        self._answers = dict(answers or {})
        self.requests: list[ModelPointQuery] = []

    def read(self, query: ModelPointQuery) -> ModelPointAnswer:
        self.requests.append(query)
        return self._answers.get(
            query.query, ModelPointAnswer(error=f"no-inmemory-answer-for-{query.query}")
        )


class InMemoryEventSink:
    def __init__(self) -> None:
        self.events: list[ModelReaderEvent] = []

    def emit(self, event: ModelReaderEvent) -> None:
        self.events.append(event)


class JournalEventSink:
    """Appends each event as one JSON line; the floor and a reading read the journal."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def emit(self, event: ModelReaderEvent) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8") as fh:
            fh.write(event.model_dump_json() + "\n")


_CONFIG_ROOT_ENV = "ONEX_WORKSPACE_CONFIG_ROOT"
_SASL_ENVIRONMENT = ("KAFKA_SASL_USERNAME", "KAFKA_SASL_PASSWORD")


@contextlib.contextmanager
def _config_root_declared(declared: str | None) -> Iterator[None]:
    """Name the overlay's mounted config root for the lane resolver; put the variable back after (OMN-24562).

    The dev runtime mounts the lane declaration but exports no ONEX_WORKSPACE_CONFIG_ROOT. A root the environment
    already names wins.
    """
    if declared is None or os.environ.get(_CONFIG_ROOT_ENV, "").strip():
        yield
        return
    os.environ[_CONFIG_ROOT_ENV] = declared
    try:
        yield
    finally:
        os.environ.pop(_CONFIG_ROOT_ENV, None)


@contextlib.contextmanager
def _identity_declared(environ: Mapping[str, str]) -> Iterator[None]:
    """Put the mapping's SASL identity in the process environment for the lane config build; restore each name after.

    The pinned infra reads the lane identity from the process environment, not from the mapping the caller holds, so a
    mapping that carries the identity is named to it for the call (OMN-26658). A mapping missing either name changes
    nothing.
    """
    identity = {name: environ.get(name, "").strip() for name in _SASL_ENVIRONMENT}
    if not all(identity.values()):
        yield
        return
    prior = {name: os.environ.get(name) for name in _SASL_ENVIRONMENT}
    os.environ.update(identity)
    try:
        yield
    finally:
        for name, value in prior.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def resolve_bus_session_config(
    route: ModelBusSessionReadRoute, environ: Mapping[str, str]
) -> ModelKafkaEventBusConfig:
    """Resolve the client config without opening a ledger session."""
    return _session_binding(route, environ)[0]


def _session_binding(
    route: ModelBusSessionReadRoute, environ: Mapping[str, str] | None
) -> tuple[ModelKafkaEventBusConfig, Path]:
    """The declared lane's broker config; the SASL identity from the environment when no client store holds one.

    A lab host or runtime container holds the lane's identity in KAFKA_SASL_USERNAME / KAFKA_SASL_PASSWORD and has no
    credential store, so the credential resolver steps aside (transport None) and the environment answers.
    """
    from omnibase_infra.cli.delegate_lane_credentials import resolve_lane_binding
    from omnibase_infra.handlers.lane_kafka_event_bus_config import (
        lane_event_bus_config,
    )

    if route.bus_lane != "dev":
        raise ValueError("Work-ledger queries are enabled for the dev lane only")
    with _config_root_declared(route.workspace_config_root):
        selection, transport = resolve_lane_binding(route.bus_lane, environ=environ)
    # Infra resolves the process default. Only overlay an explicitly supplied identity.
    identity = {} if environ is None else environ
    with _identity_declared(identity):
        config = lane_event_bus_config(selection, transport)
    if transport is None:
        username, password = (
            identity.get(name, "").strip() for name in _SASL_ENVIRONMENT
        )
        if username and password:
            config = config.model_copy(
                update={
                    "sasl_plain_username": username,
                    "sasl_plain_password": password,
                }
            )
    return config, selection.declared_in


def build_point_read(
    route: ModelCommandReadRoute | ModelInMemoryReadRoute | ModelBusSessionReadRoute,
    environ: Mapping[str, str] | None = None,
    *,
    sender: str | None = None,
) -> ProtocolLedgerPointRead:
    if isinstance(route, ModelInMemoryReadRoute):
        return InMemoryPointRead()
    if isinstance(route, ModelBusSessionReadRoute):
        from omnimarket.nodes.node_work_ledger_reader_effect.adapters.bus_session_point_read import (
            BusSessionPointRead,
            ProtocolBusQueryClient,
            open_reader_session,
        )

        def factory(config: ModelKafkaEventBusConfig) -> ProtocolBusQueryClient:
            # Imported here so a host that never uses this route imports nothing from infra.
            from omnibase_infra.handlers.handler_work_ledger_query import (
                HandlerWorkLedgerQuery,
            )

            return HandlerWorkLedgerQuery(config)

        return BusSessionPointRead(
            lambda: open_reader_session(
                *_session_binding(route, environ),
                route.bus_lane,
                route.timeout_seconds,
                client_factory=factory,
            ),
            route.timeout_seconds,
            stamp_deadline=route.stamp_deadline,
            sender=sender,
        )
    env = os.environ if environ is None else environ
    argv = shlex.split(env.get(route.command_env, ""))
    if not argv:
        raise ReaderRouteError(
            f"{route.command_env} is not set; the overlay names it as the bus read command"
        )
    return CommandPointRead(
        argv, route.timeout_seconds, stamp_deadline=route.stamp_deadline, sender=sender
    )


__all__ = [
    "CommandPointRead",
    "InMemoryEventSink",
    "InMemoryPointRead",
    "JournalEventSink",
    "ReaderRouteError",
    "answer_from_json",
    "build_point_read",
]
