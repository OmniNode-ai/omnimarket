# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Timer-driven capture evaluation, canonical typed def-B (OMN-21340)."""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
import socket
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

from omnibase_core.protocols.runtime.protocol_local_runtime_bus import (
    ProtocolLocalRuntimeBus,
)

from omnimarket.handlers.operating_limits import LimitsUnreadError, read_limits
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.inference.secret_store_resolver import resolve_api_key_loop_safe
from omnimarket.models.overlay_documents.model_capture_expected_hosts_overlay import (
    ModelCaptureExpectedHostsOverlay,
)
from omnimarket.nodes.contract_topics import (
    contract_publish_topics,
    contract_secret_ref,
    contract_section,
)
from omnimarket.nodes.node_capture_silence_watch_effect.handlers import (
    capture_watch_reader,
)
from omnimarket.nodes.node_capture_silence_watch_effect.handlers.build_heartbeat import (
    build_heartbeat,
)
from omnimarket.nodes.node_capture_silence_watch_effect.handlers.build_slack_command import (
    build_slack_command,
)
from omnimarket.nodes.node_capture_silence_watch_effect.handlers.capture_watch_reader import (
    resolve_reads_source_dsn,
    validate_identifier,
)
from omnimarket.nodes.node_capture_silence_watch_effect.handlers.classify_capture_silence import (
    classify_capture_silence,
)
from omnimarket.nodes.node_capture_silence_watch_effect.handlers.load_capture_watch_config import (
    load_capture_watch_config,
)
from omnimarket.nodes.node_capture_silence_watch_effect.handlers.protocol_capture_watch_reader import (
    ProtocolCaptureWatchReader,
)
from omnimarket.nodes.node_capture_silence_watch_effect.models import (
    CaptureWatchPolicyError,
    EnumCaptureWatchState,
    ModelActorNewest,
    ModelCaptureNamedObservation,
    ModelCaptureObservation,
    ModelCaptureSource,
    ModelCaptureWatchDelivery,
    ModelCaptureWatchEvaluation,
    ModelCaptureWatchPolicy,
    ModelCaptureWatchSlackCommand,
    ModelCaptureWatchTrigger,
    ModelCaptureWatchVerdict,
    ModelExpectedHost,
    ModelHostFinding,
)

logger = logging.getLogger(__name__)
_CONTRACT_PATH = Path(__file__).parent.parent / "contract.yaml"
_CHANNEL_SECRET = "SLACK_CHANNEL_ID"
_SECONDS_PER_MINUTE = 60


def load_expected_hosts(source: ModelCaptureSource) -> ModelCaptureExpectedHostsOverlay:
    """Raise when no store is declared, it does not answer, holds no record or holds a refused one.

    The store is the one the process declares, else the lane's snapshot, and it is read anew on every tick. The contract
    names the record; the list itself lives only in the store (OMN-28247). A refusal never carries an exception text.
    """
    try:
        return read_limits(
            source.expected_hosts_record,
            ModelCaptureExpectedHostsOverlay,
            own_reader=True,
        )
    except LimitsUnreadError as exc:
        raise NodeOverlayError(str(exc)) from None


def names_to_look_up(
    expected: tuple[ModelExpectedHost, ...], first_read: tuple[ModelActorNewest, ...]
) -> tuple[str, ...]:
    """Return all names of hosts with no name present as an actor in first_read."""
    seen = {row.actor for row in first_read}
    result: list[str] = []
    for host in expected:
        names = (host.name, *host.aliases)
        if not any(name in seen for name in names):
            result.extend(names)
    return tuple(result)


def rows_of_answered_hosts(
    expected: tuple[ModelExpectedHost, ...], named: ModelCaptureNamedObservation
) -> tuple[ModelActorNewest, ...]:
    """Return rows whose actor belongs to a host with every name answered."""
    answered = set(named.answered)
    qualified: set[str] = set()
    for host in expected:
        names = (host.name, *host.aliases)
        if all(name in answered for name in names):
            qualified.update(names)
    return tuple(row for row in named.rows if row.actor in qualified)


def judge_expected_hosts(
    expected: tuple[ModelExpectedHost, ...],
    observed: tuple[ModelActorNewest, ...],
    active_since: datetime,
    now: datetime,
    silence_seconds: int,
) -> tuple[ModelHostFinding, ...]:
    latest: dict[str, datetime] = {}
    for row in observed:
        current = latest.get(row.actor)
        if current is None or row.newest_at > current:
            latest[row.actor] = row.newest_at

    def make_finding(
        host: str, newest_at: datetime | None, expected_flag: bool
    ) -> ModelHostFinding:
        if newest_at is None:
            return ModelHostFinding(
                host=host,
                state=EnumCaptureWatchState.NO_EVENT,
                newest_at=None,
                age_seconds=None,
                expected=expected_flag,
            )
        age = (now - newest_at).total_seconds()
        if age < 0.0:
            age = 0.0
        age = float(age)
        state = (
            EnumCaptureWatchState.FRESH
            if age <= silence_seconds
            else EnumCaptureWatchState.SILENT
        )
        return ModelHostFinding(
            host=host,
            state=state,
            newest_at=newest_at,
            age_seconds=age,
            expected=expected_flag,
        )

    findings: list[ModelHostFinding] = []
    known: set[str] = set()
    for host in expected:
        names = (host.name, *host.aliases)
        known.update(names)
        newest_at: datetime | None = None
        for name in names:
            candidate = latest.get(name)
            if candidate is not None and (newest_at is None or candidate > newest_at):
                newest_at = candidate
        findings.append(make_finding(host.name, newest_at, True))
    for name, newest_at in latest.items():
        if name in known:
            continue
        if newest_at <= active_since:
            continue
        findings.append(make_finding(name, newest_at, False))
    findings.sort(key=lambda finding: finding.host)
    return tuple(findings)


class PostgresCaptureWatchReader(capture_watch_reader.PostgresCaptureWatchReader):
    """The reader of the two aggregates, plus the read of the listed names at any age."""

    def read_named(
        self, source: ModelCaptureSource, *, names: tuple[str, ...]
    ) -> ModelCaptureNamedObservation:
        """One row per asked name, taken from the name list, so a name without an event still answers.

        The newest row is taken per name, newest first, so an index on the name and time columns can serve it.
        """
        relation = validate_identifier(source.relation)
        timestamp = validate_identifier(source.timestamp_column)
        actor = validate_identifier(source.actor_column)
        try:
            connection = self._connect()
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT asked.name, newest.seen_at "
                    "FROM unnest(%s::text[]) AS asked(name) "
                    f"LEFT JOIN LATERAL (SELECT seen.{timestamp} AS seen_at "
                    f"FROM {relation} AS seen "
                    f"WHERE seen.{actor} = asked.name AND seen.{timestamp} IS NOT NULL "
                    f"ORDER BY seen.{timestamp} DESC LIMIT 1) AS newest ON TRUE",
                    (list(names),),
                )
                rows = cursor.fetchall()
            return ModelCaptureNamedObservation(
                answered=tuple(row[0] for row in rows),
                rows=tuple(
                    ModelActorNewest(actor=row[0], newest_at=row[1])
                    for row in rows
                    if row[1] is not None
                ),
            )
        except Exception:
            self.close()
            raise


def capture_exit_code(evaluation: ModelCaptureWatchEvaluation) -> int:
    """3 when something could not be judged or sent, 2 when alarms went out, else 0."""
    if (
        any(
            verdict.state is EnumCaptureWatchState.UNKNOWN or verdict.error
            for verdict in evaluation.verdicts
        )
        or any(not delivery.published for delivery in evaluation.deliveries)
        or not evaluation.heartbeat_published
    ):
        return 3
    if evaluation.deliveries:
        return 2
    return 0


def name_expected_host(
    command: ModelCaptureWatchSlackCommand,
    source: ModelCaptureSource,
    policy: ModelCaptureWatchPolicy,
    verdict: ModelCaptureWatchVerdict,
) -> ModelCaptureWatchSlackCommand:
    """A listed host without any event, or silent beyond the window, is said in its own words."""
    if verdict.scope == "source":
        return command
    if verdict.newest_at is None:
        text = (
            f":warning: *CAPTURE SILENT* — expected host `{verdict.actor}` has no event "
            f"in `{source.source_id}`"
        )
    elif (verdict.age_seconds or 0.0) > policy.active_window_seconds:
        text = (
            f":warning: *CAPTURE SILENT* — expected host `{verdict.actor}` last wrote "
            f"`{source.source_id}` at {verdict.newest_at.isoformat()} "
            f"({(verdict.age_seconds or 0.0) / _SECONDS_PER_MINUTE:.1f} min old, "
            f"limit {verdict.bound_seconds / _SECONDS_PER_MINUTE:g} min)"
        )
    else:
        return command
    return command.model_copy(
        update={"text": f"{text}\ncorrelation_id={command.correlation_id}"}
    )


class HandlerCaptureSilenceWatch:
    """Self-assemble policy and read targets, then publish silence findings."""

    def __init__(
        self,
        *,
        event_publisher: Callable[[str, bytes], Awaitable[None] | None] | None = None,
        event_bus: ProtocolLocalRuntimeBus | None = None,
        reader: ProtocolCaptureWatchReader | None = None,
        clock: Callable[[], float] | None = None,
        contract_path: Path | None = None,
        host: str | None = None,
        pid: int | None = None,
    ) -> None:
        self._contract_path = contract_path or _CONTRACT_PATH
        self._policy, self._binding, self._sources = load_capture_watch_config(
            self._contract_path
        )
        try:
            topics = contract_publish_topics(self._contract_path)
            terminal = contract_section(self._contract_path, "terminal_event")
            if not isinstance(terminal, str) or not terminal:
                raise CaptureWatchPolicyError("contract must declare a terminal_event")
            self._slack_topic = self._topic(topics, "slack-publish")
            self._heartbeat_topic = self._topic(topics, "automation-heartbeat")
            self._terminal_topic = self._topic(topics, terminal)
        except ValueError as exc:
            raise CaptureWatchPolicyError(str(exc)) from exc
        self._publisher = event_publisher
        self._event_bus = event_bus
        self._reader = reader
        self._clock = clock or time.time
        self._host = host or socket.gethostname()
        self._pid = pid if pid is not None else os.getpid()

    @staticmethod
    def _topic(topics: tuple[str, ...], fragment: str) -> str:
        matches = [topic for topic in topics if fragment in topic]
        if len(matches) != 1:
            raise CaptureWatchPolicyError(f"contract must declare one {fragment} topic")
        return matches[0]

    async def handle(
        self, request: ModelCaptureWatchTrigger
    ) -> ModelCaptureWatchEvaluation:
        """Return every finding and delivery attempt; emit progress on every tick."""
        epoch = self._clock()
        now = datetime.fromtimestamp(epoch, tz=UTC)
        active_since = now - timedelta(seconds=self._policy.active_window_seconds)
        correlation_id = request.correlation_id or uuid4()
        verdicts: list[ModelCaptureWatchVerdict] = []
        deliveries: list[ModelCaptureWatchDelivery] = []
        for source in self._sources:
            error: str | None = None
            list_error: str | None = None
            expected: tuple[ModelExpectedHost, ...] = ()
            look_beyond_window = False
            observation: ModelCaptureObservation | None = None
            named = ModelCaptureNamedObservation(answered=(), rows=())
            named_error: str | None = None
            lists_hosts = bool(source.expected_hosts_record)
            if lists_hosts:
                try:
                    listed = await asyncio.to_thread(load_expected_hosts, source)
                    expected = listed.hosts
                    look_beyond_window = listed.look_beyond_window
                except Exception as exc:
                    list_error = (
                        f"expected host list not read: {type(exc).__name__}: {exc}"
                    )
            try:
                if self._reader is None:
                    # Resolve at evaluation so a missing DSN becomes UNKNOWN,
                    # and a later tick can recover once the binding is available.
                    # A password reference is read through the secret store on its own
                    # event loop, so the resolution runs off this one (OMN-24325).
                    self._reader = PostgresCaptureWatchReader(
                        dsn=await asyncio.to_thread(
                            resolve_reads_source_dsn, self._binding
                        )
                    )
                observation = ModelCaptureObservation.model_validate(
                    await asyncio.to_thread(
                        self._reader.read, source, active_since=active_since
                    )
                )
                if expected:
                    named, named_error = await self._read_listed(
                        source, expected, observation.actors, look_beyond_window
                    )
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
            findings = classify_capture_silence(
                source=source, observation=observation, now=now, error=error
            )
            if lists_hosts:
                findings = self._listed_findings(
                    source,
                    findings,
                    list_error,
                    named_error,
                    expected,
                    observation.actors if observation else (),
                    named,
                    active_since,
                    now,
                )
            verdicts.extend(findings)
            source_verdict = findings[0]
            if source_verdict.state is EnumCaptureWatchState.UNKNOWN:
                logger.error(
                    "Capture UNKNOWN: source_id=%s error=%s",
                    source.source_id,
                    source_verdict.error,
                )
            if source_verdict.state is EnumCaptureWatchState.STALE:
                deliveries.append(
                    await self._publish_alarm(
                        source, source_verdict, epoch, correlation_id
                    )
                )
            else:
                for verdict in findings[1:]:
                    if verdict.state in (
                        EnumCaptureWatchState.SILENT,
                        EnumCaptureWatchState.NO_EVENT,
                    ):
                        deliveries.append(
                            await self._publish_alarm(
                                source, verdict, epoch, correlation_id
                            )
                        )
        heartbeat = build_heartbeat(
            process_id=self._policy.heartbeat_process_id,
            host=self._host,
            pid=self._pid,
            process_started_at=now,
            now=now,
            progress_counter=int(epoch) // _SECONDS_PER_MINUTE,
            demand_count=sum(verdict.scope == "actor" for verdict in verdicts),
        )
        heartbeat_error = await self._publish_json(
            self._heartbeat_topic,
            heartbeat.model_dump_json(exclude_none=True).encode("utf-8"),
        )
        evaluation = ModelCaptureWatchEvaluation(
            evaluated_at=now,
            verdicts=tuple(verdicts),
            deliveries=tuple(deliveries),
            heartbeat_published=heartbeat_error is None,
            heartbeat_error=heartbeat_error,
        )
        await self._publish_json(
            self._terminal_topic, evaluation.model_dump_json().encode("utf-8")
        )
        return evaluation

    async def _read_listed(
        self,
        source: ModelCaptureSource,
        expected: tuple[ModelExpectedHost, ...],
        first_read: tuple[ModelActorNewest, ...],
        look_beyond_window: bool,
    ) -> tuple[ModelCaptureNamedObservation, str | None]:
        """The look beyond the window for the hosts the first read did not see, and what stayed unanswered.

        It never fails the source: the first read's findings stand without it. Switched off, it makes no database
        call and the unseen hosts count as not answered.
        """
        assert self._reader is not None
        named = ModelCaptureNamedObservation(answered=(), rows=())
        names = names_to_look_up(expected, first_read)
        if not names:
            return named, None
        if not look_beyond_window:
            return named, (
                "the look beyond the window is switched off; "
                f"not judged: {sorted(names)}"
            )
        cause = ""
        try:
            named = ModelCaptureNamedObservation.model_validate(
                await asyncio.to_thread(self._reader.read_named, source, names=names)
            )
        except Exception as exc:
            cause = f": {type(exc).__name__}: {exc}"
        missing = sorted(set(names) - set(named.answered))
        if not missing:
            return named, None
        return named, f"read of the listed names did not answer for {missing}{cause}"

    def _listed_findings(
        self,
        source: ModelCaptureSource,
        today: tuple[ModelCaptureWatchVerdict, ...],
        list_error: str | None,
        named_error: str | None,
        expected: tuple[ModelExpectedHost, ...],
        first_read: tuple[ModelActorNewest, ...],
        named: ModelCaptureNamedObservation,
        active_since: datetime,
        now: datetime,
    ) -> tuple[ModelCaptureWatchVerdict, ...]:
        """The source verdict, then the decision's findings in its order.

        Without the list every host is judged by today's rule, as ``today`` holds it, and the run ends failed.
        Without the whole second read a listed host is judged only when the first read saw one of its names
        or every one of its names was answered, and the run ends failed.
        """
        source_verdict = today[0]
        if source_verdict.state is EnumCaptureWatchState.UNKNOWN:
            return (source_verdict,)
        gap = list_error or named_error
        if gap is not None:
            update: dict[str, object] = {"error": gap}
            if source_verdict.state is not EnumCaptureWatchState.STALE:
                update["state"] = EnumCaptureWatchState.UNKNOWN
            logger.error("Capture list: source_id=%s %s", source.source_id, gap)
            source_verdict = source_verdict.model_copy(update=update)
        if list_error is not None:
            return (source_verdict, *today[1:])
        seen = {row.actor for row in first_read}
        answered = set(named.answered)
        judged = tuple(
            host
            for host in expected
            if seen.intersection((host.name, *host.aliases))
            or answered.issuperset((host.name, *host.aliases))
        )
        return (
            source_verdict,
            *(
                ModelCaptureWatchVerdict(
                    source_id=source.source_id,
                    scope="actor",
                    actor=found.host,
                    state=found.state,
                    newest_at=found.newest_at,
                    age_seconds=found.age_seconds,
                    bound_seconds=source.actor_silence_seconds,
                    expected=found.expected,
                )
                for found in judge_expected_hosts(
                    judged,
                    first_read + rows_of_answered_hosts(expected, named),
                    active_since,
                    now,
                    source.actor_silence_seconds,
                )
            ),
        )

    async def _publish_json(self, topic: str, payload: bytes) -> str | None:
        try:
            if self._publisher is not None:
                pending = self._publisher(topic, payload)
                if inspect.isawaitable(pending):
                    await pending
            elif self._event_bus is not None:
                await self._event_bus.publish(topic, None, payload)
            else:
                raise RuntimeError(
                    "no event_publisher or event_bus was injected; event was not published"
                )
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            logger.error("Capture event NOT published: topic=%s error=%s", topic, error)
            return error
        return None

    async def _publish_alarm(
        self,
        source: ModelCaptureSource,
        verdict: ModelCaptureWatchVerdict,
        epoch: float,
        correlation_id: UUID,
    ) -> ModelCaptureWatchDelivery:
        actor = verdict.actor if verdict.scope == "actor" else "*"
        newest = (
            str(int(verdict.newest_at.timestamp()))
            if verdict.newest_at is not None
            else "none"
        )
        key = (
            f"capture-silence-watch|{source.source_id}|{actor}|{verdict.state}|{newest}"
        )
        if verdict.newest_at is None:
            key += f"|{int(epoch) // self._policy.renotify_after_seconds}"
        error: str | None = None
        try:
            ref = contract_secret_ref(self._contract_path, _CHANNEL_SECRET)
            secret = resolve_api_key_loop_safe(ref, env_var_fallback=ref)
            if secret is None:
                raise RuntimeError(f"secret ref {ref!r} resolved to None")
            command = name_expected_host(
                build_slack_command(
                    source=source,
                    policy=self._policy,
                    verdict=verdict,
                    channel=secret.get_secret_value(),
                    idempotency_key=key,
                    correlation_id=correlation_id,
                ),
                source,
                self._policy,
                verdict,
            )
            error = await self._publish_json(
                self._slack_topic, command.model_dump_json().encode("utf-8")
            )
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
        if error is not None:
            logger.error(
                "Capture alarm NOT published: source_id=%s actor=%s error=%s",
                source.source_id,
                verdict.actor,
                error,
            )
        return ModelCaptureWatchDelivery(
            source_id=source.source_id,
            actor=verdict.actor,
            command_topic=self._slack_topic,
            idempotency_key=key,
            published=error is None,
            error=error,
        )
