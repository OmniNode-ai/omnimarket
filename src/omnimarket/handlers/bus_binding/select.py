# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Choose the bus binding through the lane overlay, with an ordered fallback (OMN-20275).

The lane declaration (``config/lab/ci_bus_lanes.yaml`` in the workspace config owner) carries, per lane:

``binding_fallback``
    Bindings tried after the durable bus, in order. Today ``[inmemory]``.
``secret_resolver``
    A typed secret resolver config. It is injected on every binding, so a handler hosted in process
    resolves the secrets the durable runtime resolves.

A client command opens the durable bus under a bounded health read. When the read fails the binding
degrades to the in-memory bus (state DEGRADED in the binding FSM), an orchestrator exception goes to the
exception queue once per episode as the alarm, and a tick line names the binding. The next command that
finds the durable bus healthy moves RECOVERING then HEALTHY on its own and the caller replays its outbox.
Serve processes never come here: they stay on the durable bus or fail.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import socket
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

import yaml
from omnibase_infra.errors import InfraConnectionError
from omnibase_infra.runtime.models.model_secret_resolver_config import (
    ModelSecretResolverConfig,
)
from pydantic import ValidationError

from omnimarket.delegated_test_loop.lab_run_bus import ProtocolLabRunBus
from omnimarket.delegated_test_loop.lane_bus import (
    BusKind,
    LabRunBusError,
    open_lab_run_bus,
)
from omnimarket.handlers.bus_binding import exception_actor, outbox, recovery
from omnimarket.handlers.bus_binding.guard_port_types import GuardPorts
from omnimarket.handlers.bus_binding.recovery import ALARM_CLASS, raise_alarm
from omnimarket.handlers.bus_binding.reducer import (
    reduce_binding_state,
    topic_degraded_reason,
)
from omnimarket.inference.secret_store_resolver import (
    injected_secret_store,
    secret_store_from_resolver_config,
)
from omnimarket.models.bus_binding import (
    EnumBusBinding,
    EnumBusBindingState,
    ModelBusBindingDecision,
    ModelBusBindingOrder,
    ModelBusBindingRecoveryEvent,
)
from omnimarket.models.work_ledger_append import (
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)

logger = logging.getLogger(__name__)

HEALTH_READ_TIMEOUT_S: Final[float] = 8.0
_FAILURES: Final = (LabRunBusError, InfraConnectionError, TimeoutError, OSError)

TopicProbe = Callable[[ProtocolLabRunBus], Awaitable[tuple[str, ...]]]
Alarm = Callable[[Path, ModelBusBindingDecision], str]
Settle = Callable[[Path, ModelBusBindingDecision], object]

OpenBus = Callable[
    [str, str | None, str | None, Path | None],
    AbstractAsyncContextManager[ProtocolLabRunBus],
]


def positional_opener(
    opener: Callable[..., AbstractAsyncContextManager[ProtocolLabRunBus]],
) -> OpenBus:
    """Call ``opener`` with (bus, lane, kafka_bootstrap, workspace root) bound by its declared parameter names."""
    declared = inspect.signature(opener).parameters
    keyword_only = any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in declared.values()
    )
    # An opener taking **kwargs is called by the real opener's parameter names.
    names = (
        tuple(inspect.signature(open_lab_run_bus).parameters)
        if keyword_only
        else tuple(declared)
    )

    def call(
        bus: str, lane: str | None, bootstrap: str | None, root: Path | None
    ) -> AbstractAsyncContextManager[ProtocolLabRunBus]:
        return opener(**dict(zip(names, (bus, lane, bootstrap, root), strict=True)))

    return call


@dataclass(frozen=True)
class BoundBus:
    """The opened bus and the decision that chose it."""

    bus: ProtocolLabRunBus
    decision: ModelBusBindingDecision


async def backoff_sleep(seconds: float) -> None:
    await asyncio.sleep(seconds)


def _announce_stderr(text: str) -> None:
    sys.stderr.write(text + "\n")


def default_state_dir() -> Path:
    import os

    configured = os.environ.get("ONEX_STATE_DIR", "").strip()
    return Path(configured) if configured else Path.home() / ".onex" / "state"


def _lane_declaration(
    workspace_root: Path | None, lane: str
) -> dict[str, object] | None:
    """The lane's mapping from the overlay, or None when the overlay or the lane is not there."""
    from omnibase_infra.cli.delegate_lane import (
        DelegateLaneSelectionError,
        resolve_lane_declaration_path,
    )

    try:
        path = resolve_lane_declaration_path(workspace_root)
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (DelegateLaneSelectionError, OSError, yaml.YAMLError):
        return None
    lanes = raw.get("lanes") if isinstance(raw, dict) else None
    declared = lanes.get(lane) if isinstance(lanes, dict) else None
    return declared if isinstance(declared, dict) else None


def load_binding_order(
    declaration: dict[str, object] | None, lane: str
) -> ModelBusBindingOrder | None:
    """The lane's declared fallback order, or None when it declares none."""
    if declaration is None:
        return None
    raw = declaration.get("binding_fallback")
    if raw is None:
        return None
    if not isinstance(raw, list) or not raw:
        raise LabRunBusError(f"lane {lane!r} binding_fallback must be a non-empty list")
    try:
        return ModelBusBindingOrder(lane=lane, fallback=tuple(raw))
    except ValidationError as exc:
        raise LabRunBusError(f"lane {lane!r} binding_fallback: {exc}") from exc


def lane_secret_config(
    declaration: dict[str, object] | None, lane: str
) -> ModelSecretResolverConfig | None:
    """The typed secret resolver config the lane declares, or None when it declares none."""
    raw = declaration.get("secret_resolver") if declaration else None
    if raw is None:
        return None
    try:
        return ModelSecretResolverConfig.model_validate(raw)
    except ValidationError as exc:
        raise LabRunBusError(
            f"lane {lane!r} secret_resolver is invalid: {[e.get('loc') for e in exc.errors()]}"
        ) from exc


def _state_path(state_dir: Path, lane: str) -> Path:
    return state_dir / "bus-binding" / f"{lane}.json"


def read_state(state_dir: Path, lane: str) -> EnumBusBindingState:
    try:
        raw = json.loads(_state_path(state_dir, lane).read_text(encoding="utf-8"))
        return EnumBusBindingState(raw["state"])
    except (OSError, ValueError, KeyError):
        return EnumBusBindingState.HEALTHY


async def replay_outbox(
    bound: BoundBus,
    state_dir: Path,
    send: outbox.Sender,
    *,
    limit: int = 50,
    guard: GuardPorts | None = None,
    publish: Callable[[], Awaitable[None]] | None = None,
) -> outbox.DrainResult:
    """Replay under a healthy binding and close its episode only on complete recovery.

    ``guard`` binds the ledger-guard refusal actor (OMN-21959): a refusal whose cause is gone is settled in
    code instead of reported, and the open cases of that class whose cause has gone since are resolved.

    ``publish`` sends the calling command's own row. It runs after the queued rows, which keep their order, and
    before any refusal is settled or any ledger row is read (OMN-21959).
    """
    if bound.decision.binding is not EnumBusBinding.DURABLE or bound.decision.degraded:
        raise LabRunBusError("outbox replay requires a healthy durable binding")
    result = await outbox.drain(state_dir, send, limit=limit)

    def settle() -> None:
        # OMN-20275: a refusal is reported to its writer by the replay that found it, whether or not an
        # outage episode is open; record_replay only closes the episode.
        recovery.report_refused_to_writers(
            state_dir, bound.decision.observed_at, guard=guard
        )
        recovery.record_replay(state_dir, bound.decision, result)

    if publish is None:
        settle()
        return result
    try:
        await publish()
    except TimeoutError:
        _settle_or_log(settle)
        raise
    _settle_or_log(settle)
    return result


def _settle_or_log(settle: Callable[[], None]) -> None:
    """Once the command's row is sent, a failing settlement must not change its answer: a caller told it
    failed would send the row again. An unreported refusal stays in refused/ for the next replay."""
    try:
        settle()
    except Exception:
        logger.exception(
            "bus-binding settlement failed after the send; the next replay settles it"
        )


async def append_then_settle(
    bound: BoundBus,
    state_dir: Path,
    request: ModelWorkLedgerAppendRequest,
    append: Callable[..., Awaitable[ModelWorkLedgerAppendReceipt]],
    timeout_s: float,
    *,
    guard: GuardPorts,
    answer: Callable[[ModelWorkLedgerAppendReceipt], None],
    note: Callable[[str], None],
) -> ModelWorkLedgerAppendReceipt:
    """Send one append command's row, hand its receipt to ``answer``, then settle what the replay found.

    The receipt is given out before the settlement starts, so a command cut off while settling has already
    said what happened to its row.
    """
    receipts: list[ModelWorkLedgerAppendReceipt] = []

    async def publish() -> None:
        receipts.append(await outbox.send_once(state_dir, request, append, timeout_s))
        answer(receipts[0])

    if bound.decision.binding is not EnumBusBinding.DURABLE:
        await publish()
        return receipts[0]
    replay = await replay_outbox(
        bound,
        state_dir,
        lambda queued: append(queued, timeout_s=timeout_s),
        guard=guard,
        publish=publish,
    )
    if replay.replayed or replay.duplicates or replay.refused:
        note(
            f"bus-binding outbox replayed={replay.replayed} duplicates={replay.duplicates} "
            f"refused={replay.refused} remaining={replay.remaining}"
        )
    return receipts[0]


async def _health_read(
    stack: AsyncExitStack,
    open_bus: AbstractAsyncContextManager[ProtocolLabRunBus],
    timeout_s: float,
) -> tuple[ProtocolLabRunBus | None, str]:
    try:
        bus = await asyncio.wait_for(stack.enter_async_context(open_bus), timeout_s)
    except _FAILURES as exc:
        detail = str(exc).replace("\n", " ")[:160]
        return None, f"{type(exc).__name__}: {detail}"
    return bus, ""


async def _health_read_bounded(
    stack: AsyncExitStack,
    opener: OpenBus,
    args: tuple[str, str | None, str | None, Path | None],
    timeout_s: float,
    sleep: Callable[[float], Awaitable[None]],
) -> tuple[ProtocolLabRunBus | None, str, int]:
    """The health read, retried with doubling backoff inside the contract's bound (OMN-27122).

    A machine with no lane identity is not retried: waiting cannot issue one. Returns the bus or None, the last
    failure and how many reads it took.
    """
    policy = recovery.health_read_policy()
    delay = policy.backoff_seconds
    reason = ""
    for attempt in range(1, policy.attempts + 1):
        durable, reason = await _health_read(stack, opener(*args), timeout_s)
        if durable is not None:
            return durable, "", attempt
        if recovery.NO_IDENTITY in reason or attempt == policy.attempts:
            return None, reason, attempt
        await sleep(delay)
        delay *= 2
    return None, reason, policy.attempts


async def _topic_probe(
    durable: ProtocolLabRunBus,
    probe: TopicProbe,
    timeout_s: float,
    sleep: Callable[[float], Awaitable[None]],
) -> tuple[tuple[str, ...], str]:
    """The required topics the broker does not know, or the reason the probe itself failed.

    A probe that fails is retried with the health read's bound and backoff before it counts as failed (OMN-27122).
    """
    policy = recovery.health_read_policy()
    delay = policy.backoff_seconds
    reason = ""
    for attempt in range(1, policy.attempts + 1):
        try:
            return tuple(await asyncio.wait_for(probe(durable), timeout_s)), ""
        except _FAILURES as exc:
            detail = str(exc).replace("\n", " ")[:160]
            reason = f"{type(exc).__name__}: {detail}"
        if attempt < policy.attempts:
            await sleep(delay)
            delay *= 2
    return (), reason


@asynccontextmanager
async def open_bound_bus(
    *,
    bus: BusKind,
    lane: str | None,
    kafka_bootstrap: str | None,
    workspace_root: Path | None,
    state_dir: Path | None = None,
    timeout_s: float = HEALTH_READ_TIMEOUT_S,
    open_bus: OpenBus | None = None,
    pending_outbox: Callable[[], int] = lambda: 0,
    missing_topics: TopicProbe | None = None,
    announce: Callable[[str], None] | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    alarm: Alarm | None = None,
    settle: Settle | None = None,
    machine: Callable[[], str] = socket.gethostname,
    replay_send: outbox.Sender | None = None,
    sleep: Callable[[float], Awaitable[None]] | None = None,
) -> AsyncIterator[BoundBus]:
    """Open the lane's bus under its declared fallback order.

    A kafka selection on a lane that declares ``binding_fallback`` is health-read; every other
    selection opens exactly as ``open_lab_run_bus`` does. The lane's declared secret resolver is
    injected for the whole context on whichever binding is chosen.

    ``missing_topics`` is given the opened durable bus and returns the required topics the broker does not
    know. A durable bus that passes its health read is still reported degraded, naming those topics, while
    appends wait in the outbox (OMN-21959): the replay could not be answered.

    ``machine`` names this machine in the missing-identity health item (OMN-27122); ``replay_send``, when bound,
    replays the local outbox on the first successful durable read, before the command's own work.

    ``alarm`` and ``settle`` are the exception steps node_bus_binding_reducer/contract.yaml declares under
    ``exception_settlement`` (OMN-21959); left unbound they are the episode alarm and the exception actor.
    """
    say = announce or _announce_stderr
    opener = open_bus if open_bus is not None else positional_opener(open_lab_run_bus)
    declaration = (
        _lane_declaration(workspace_root, lane) if lane and bus == "kafka" else None
    )
    order = load_binding_order(declaration, lane or "")
    secret_config = lane_secret_config(declaration, lane or "")
    store = secret_store_from_resolver_config(secret_config) if secret_config else None
    stamp = now()
    with injected_secret_store(store):
        if order is None or lane is None:
            async with opener(bus, lane, kafka_bootstrap, workspace_root) as plain:
                kind = (
                    EnumBusBinding.INMEMORY
                    if bus == "inmemory"
                    else EnumBusBinding.DURABLE
                )
                yield BoundBus(
                    plain,
                    ModelBusBindingDecision(
                        lane=lane or "-",
                        binding=kind,
                        state=EnumBusBindingState.HEALTHY,
                        prior_state=EnumBusBindingState.HEALTHY,
                        reason="",
                        observed_at=stamp,
                    ),
                )
            return

        directory = state_dir if state_dir is not None else default_state_dir()
        policy = recovery.settlement_policy()
        alarm_step: Alarm = alarm or (
            recovery.alarm_once_per_episode
            if policy.alarm_scope == "episode"
            else raise_alarm
        )
        settle_step: Settle = settle or exception_actor.settle_open_cases
        prior = read_state(directory, lane)
        async with AsyncExitStack() as stack:
            durable, reason, reads = await _health_read_bounded(
                stack,
                opener,
                ("kafka", lane, kafka_bootstrap, workspace_root),
                timeout_s,
                sleep or backoff_sleep,
            )
            pending = pending_outbox()
            absent: tuple[str, ...] = ()
            if durable is not None and missing_topics is not None:
                absent, probe_failure = await _topic_probe(
                    durable, missing_topics, timeout_s, sleep or backoff_sleep
                )
                if probe_failure:
                    durable, reason = None, probe_failure
            state, binding = reduce_binding_state(
                prior,
                durable_healthy=durable is not None,
                pending_outbox=pending,
                missing_topics=absent,
            )
            if durable is not None and state is EnumBusBindingState.DEGRADED:
                reason = topic_degraded_reason(absent)
            decision = ModelBusBindingDecision(
                lane=lane,
                binding=binding,
                state=state,
                prior_state=prior,
                reason=reason,
                observed_at=stamp,
                pending_outbox=pending,
            )
            recovery.observe(directory, decision)
            say(decision.tick_line())
            if durable is not None and not decision.degraded:
                if prior is not EnumBusBindingState.HEALTHY:
                    say(
                        f"bus-binding lane={lane} RECOVERY {prior.value}->{state.value}"
                    )
                recovery.clear_missing_identity(directory, machine())
                bound = BoundBus(durable, decision)
                replay = outbox.DrainResult(0, 0, 0, pending, None)
                if replay_send is not None and pending:
                    replay = await replay_outbox(bound, directory, replay_send)
                if reads > 1 or prior is not EnumBusBindingState.HEALTHY:
                    recovery.record_recovery_event(
                        directory,
                        ModelBusBindingRecoveryEvent(
                            lane=lane,
                            observed_at=stamp,
                            attempts=reads,
                            replayed=replay.replayed,
                            duplicates=replay.duplicates,
                            refused=replay.refused,
                            remaining=replay.remaining,
                        ),
                    )
                yield bound
                recovery.resolve_if_recovered(directory, decision)
                settle_step(directory, decision)
                return
            if EnumBusBinding.INMEMORY not in order.fallback:
                raise LabRunBusError(
                    f"durable bus unavailable and no fallback: {reason}"
                )
            missing_identity = recovery.NO_IDENTITY in reason
            raised = (
                recovery.report_missing_identity(directory, decision, machine())
                if missing_identity
                else alarm_step(directory, decision)
            )
            if prior is not EnumBusBindingState.DEGRADED:
                say(f"bus-binding lane={lane} ALARM {raised}")
            if escalation := recovery.escalate_if_overdue(directory, decision):
                say(f"bus-binding lane={lane} ESCALATION {escalation}")
            memory = await stack.enter_async_context(
                opener("inmemory", None, None, None)
            )
            yield BoundBus(memory, decision)


def decision_json(decision: ModelBusBindingDecision) -> str:
    return json.dumps(
        {
            **decision.model_dump(mode="json"),
            "tick": decision.tick_line(),
            "status_cell": decision.status_cell(),
        },
        sort_keys=True,
    )


__all__ = [
    "ALARM_CLASS",
    "HEALTH_READ_TIMEOUT_S",
    "BoundBus",
    "TopicProbe",
    "append_then_settle",
    "decision_json",
    "default_state_dir",
    "load_binding_order",
    "open_bound_bus",
    "raise_alarm",
    "read_state",
    "replay_outbox",
]
