# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Count a bus's consumer groups by state and fail over the contract's Empty-group threshold.

Every Empty group is replayed from ``__consumer_offsets`` when the broker starts and
scanned by its transaction-abort loop. The dev redpanda segfaulted three times on
2026-10-31 holding 19,154 of them, and the CI bus crash-looped 681 times holding
about 15,400 (OMN-21764, OMN-21818). The threshold is declared in this node's
``contract.yaml`` (``consumer_group_guard.empty_group_max``) and read from there at
every call; no module constant carries it.

With a state directory the same run also reads every listed group's committed and end offsets
(admin reads only) and asks the projection lag alarm's rule, whose contract declares the bounds,
whether the group stands still with records waiting (OMN-24939). Alarms go out through the lab
alarm delivery; one that cannot be delivered fails the run. A recovery is said once per run, and only
for groups this run read as moving again or with nothing waiting.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from importlib import resources
from pathlib import Path
from typing import Any, Protocol

import yaml

from omnimarket.models.consumer_group_guard import (
    ModelConsumerGroupCensus,
    ModelConsumerGroupGuardRequest,
)
from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
    ModelLabAlarmDeliveryResult,
)
from omnimarket.models.projection_lag.model_projection_lag_alarm import (
    ModelProjectionLagAlarmRequest,
    ModelProjectionLagAlarmResult,
    ModelProjectionLagReading,
)
from omnimarket.nodes.node_automation_run_observer_effect.sources.source_consumer_group import (
    ModelConsumerGroupSnapshot,
    ModelPartitionOffsets,
)
from omnimarket.nodes.node_runtime_coverage_effect.handlers.handler_runtime_coverage import (
    resolve_broker,
)

_TIMEOUT = 20.0
_NODE = "node_consumer_group_guard_effect"
_RULE_NODE = "node_projection_lag_alarm_compute"
_PROGRESS_FILE = "progress.json"
_CONDITION = "consumer_no_progress"
_NAMED_PARTITIONS = 3

OffsetReader = Callable[
    [Mapping[str, str], list[str]], dict[str, ModelConsumerGroupSnapshot | None]
]


class ProtocolLagRule(Protocol):
    """The projection lag alarm rule, as this handler asks it."""

    def handle(
        self, request: ModelProjectionLagAlarmRequest
    ) -> ModelProjectionLagAlarmResult: ...


class ProtocolAlarmDelivery(Protocol):
    """The alert publish path: one typed request, one typed result."""

    def handle(
        self, request: ModelLabAlarmDeliveryRequest
    ) -> ModelLabAlarmDeliveryResult: ...


def read_group_offsets(
    client_config: Mapping[str, str], groups: list[str]
) -> dict[str, ModelConsumerGroupSnapshot | None]:
    """Committed and end offset of every partition of every group; never joins or commits.

    The admin-only reads of the automation run observer's consumer group source, batched
    over one client with this handler's login. A group that could not be read is None.
    """
    from confluent_kafka import ConsumerGroupTopicPartitions, TopicPartition
    from confluent_kafka.admin import AdminClient
    from confluent_kafka.admin._listoffsets import OffsetSpec

    admin = AdminClient(dict(client_config))
    futures = {}
    for group in groups:
        futures.update(
            admin.list_consumer_group_offsets(
                [ConsumerGroupTopicPartitions(group)], request_timeout=_TIMEOUT
            )
        )
    committed: dict[str, list[TopicPartition] | None] = {}
    for group, future in futures.items():
        try:
            found = future.result(timeout=_TIMEOUT).topic_partitions
        except Exception:
            committed[group] = None
            continue
        # A partition answered in error was not read; leaving it out would read as gone.
        committed[group] = (
            None
            if any(tp.error for tp in found)
            else [tp for tp in found if tp.offset >= 0]
        )
    keys = {(tp.topic, tp.partition) for tps in committed.values() for tp in tps or ()}
    ends: dict[tuple[str, int], int] = {}
    if keys:
        latest_spec: Callable[[], OffsetSpec] = OffsetSpec.latest
        latest = latest_spec()
        offsets = admin.list_offsets(
            {TopicPartition(topic, p): latest for topic, p in sorted(keys)},
            request_timeout=_TIMEOUT,
        )
        for tp, end in offsets.items():
            try:
                ends[(tp.topic, tp.partition)] = int(
                    end.result(timeout=_TIMEOUT).offset
                )
            except Exception:
                continue
    return {
        group: None
        if tps is None or any((tp.topic, tp.partition) not in ends for tp in tps)
        else ModelConsumerGroupSnapshot(
            partitions=tuple(
                ModelPartitionOffsets(
                    topic=tp.topic,
                    partition=tp.partition,
                    end_offset=ends[(tp.topic, tp.partition)],
                    committed_offset=tp.offset,
                )
                for tp in tps
            )
        )
        for group, tps in committed.items()
    }


def alarm_policy() -> dict[str, Any]:
    """``alarm_policy`` of the lag alarm rule's contract: the bounds are declared there."""
    contract = yaml.safe_load(
        resources.files(f"omnimarket.nodes.{_RULE_NODE}")
        .joinpath("contract.yaml")
        .read_text()
    )
    policy: dict[str, Any] = contract["alarm_policy"]
    return policy


def _topic_gone(
    snapshots: Mapping[str, ModelConsumerGroupSnapshot | None], group: str, topic: str
) -> bool:
    """The group is not listed, or a successful read of it holds nothing of the topic."""
    if group not in snapshots:
        return True
    snapshot = snapshots[group]
    return snapshot is not None and all(p.topic != topic for p in snapshot.partitions)


def judge_progress(
    snapshots: Mapping[str, ModelConsumerGroupSnapshot | None],
    state: Mapping[str, Any],
    now: datetime,
    policy: Mapping[str, Any],
    rule: ProtocolLagRule,
) -> tuple[dict[str, str], dict[str, Any], dict[str, dict[str, int]]]:
    """Alarm subject to detail, and the state the next run needs.

    Per partition the state holds one anchor reading (when the committed offset last passed its
    high value) rather than the history. An anchor not refreshed within the reading age is
    dropped: the group was not watched, so nothing says it stood still.
    """
    max_age = timedelta(minutes=policy["max_reading_age_minutes"])
    stall_after = policy["no_progress"]["stall_after_seconds"]
    anchors: dict[str, Any] = {}
    histories: dict[str, list[list[Any]]] = {}
    still: dict[str, list[str]] = {}
    alarms: dict[str, str] = {}
    stood: dict[str, dict[str, int]] = {}
    for group, snapshot in snapshots.items():
        if snapshot is None:
            continue
        for part in snapshot.partitions:
            if part.committed_offset is None:
                continue
            key = json.dumps([group, part.topic, part.partition])
            lag = max(part.end_offset - part.committed_offset, 0)
            readings = [
                ModelProjectionLagReading(
                    observed_at=now,
                    lag_events=lag,
                    committed_offset=part.committed_offset,
                )
            ]
            previous = state.get("anchors", {}).get(key)
            high = part.committed_offset
            if previous is not None:
                at, seen, waiting, previous_high = previous
                # An end offset under the high value is a recreated topic.
                if (
                    now - datetime.fromisoformat(seen) <= max_age
                    and previous_high <= part.end_offset
                ):
                    high = max(high, previous_high)
                    readings.insert(
                        0,
                        ModelProjectionLagReading(
                            observed_at=datetime.fromisoformat(at),
                            lag_events=waiting,
                            committed_offset=previous_high,
                        ),
                    )
            answer = rule.handle(
                ModelProjectionLagAlarmRequest(
                    consumer_group=group,
                    topic=part.topic,
                    readings=tuple(readings),
                    checked_at=now,
                    lag_bound_events=0,
                    stall_after_seconds=stall_after,
                )
            )
            since = answer.above_bound_since
            anchors[key] = [
                (since or now).isoformat(),
                now.isoformat(),
                lag if since else 0,
                high,
            ]
            if answer.fire:
                still.setdefault(group, []).append(
                    f"{part.topic}[{part.partition}] {answer.cause}"
                )
                stood.setdefault(group, {})[key] = high
    for group, causes in still.items():
        more = len(causes) - _NAMED_PARTITIONS
        alarms[group] = "; ".join(causes[:_NAMED_PARTITIONS]) + (
            f"; and {more} more partitions" if more > 0 else ""
        )
    sustained = timedelta(minutes=policy["sustained_minutes"])
    for watched in policy["watched"]:
        group, topic = watched["consumer_group"], watched["topic"]
        subject = f"lag:{group}:{topic}"
        history = [list(r) for r in state.get("histories", {}).get(subject, [])]
        # Nothing was seen across a gap, so the window starts over.
        if history and now - datetime.fromisoformat(history[-1][0]) > max_age:
            history = []
        snapshot = snapshots.get(group)
        parts = [p for p in snapshot.partitions if p.topic == topic] if snapshot else []
        # Nothing of this topic is left to lag, so the window does not carry over.
        if _topic_gone(snapshots, group, topic):
            history = []
        if parts:
            total = sum(
                max(p.end_offset - p.committed_offset, 0)
                for p in parts
                if p.committed_offset is not None
            )
            history.append([now.isoformat(), total])
        older = [
            i
            for i, r in enumerate(history)
            if datetime.fromisoformat(r[0]) <= now - sustained
        ]
        history = history[older[-1] :] if older else history
        histories[subject] = history
        answer = rule.handle(
            ModelProjectionLagAlarmRequest(
                consumer_group=group,
                topic=topic,
                readings=tuple(
                    ModelProjectionLagReading(
                        observed_at=datetime.fromisoformat(at), lag_events=lag
                    )
                    for at, lag in history
                ),
                checked_at=now,
                lag_bound_events=watched["lag_bound_events"],
                sustained_minutes=policy["sustained_minutes"],
                max_reading_age_minutes=policy["max_reading_age_minutes"],
            )
        )
        if answer.fire:
            alarms[subject] = answer.cause
    return alarms, {"anchors": anchors, "histories": histories}, stood


def settle_open_alarms(
    opened: Mapping[str, Mapping[str, int]],
    stood: Mapping[str, Mapping[str, int]],
    alarms: Mapping[str, str],
    snapshots: Mapping[str, ModelConsumerGroupSnapshot | None],
    policy: Mapping[str, Any],
) -> tuple[dict[str, dict[str, int]], tuple[str, ...], tuple[str, ...]]:
    """The alarms still open, those read as moving again and those with nothing left to judge.

    ``opened`` and the first result map an alarm subject to the value each partition that stood
    still stood at. A group is read as moving only from this run's offsets: each of those
    partitions has nothing waiting or has passed that value, and a watched lag is back within its
    bound. A group that was not read stays open, so a gap or a failed read is never a recovery.
    A group no longer listed, or a successful read that no longer holds any partition the alarm
    stands on, ends without one. A partition missing from a successful read leaves its alarm.
    """
    watched: dict[str, tuple[str, str, int]] = {
        f"lag:{e['consumer_group']}:{e['topic']}": (
            e["consumer_group"],
            e["topic"],
            e["lag_bound_events"],
        )
        for e in policy["watched"]
    }
    still_open: dict[str, dict[str, int]] = {}
    moved: list[str] = []
    gone: list[str] = []
    for subject in sorted(set(opened) | set(alarms)):
        if subject in watched:
            group, topic, bound = watched[subject]
            snapshot = snapshots.get(group)
            parts = (
                [p for p in snapshot.partitions if p.topic == topic] if snapshot else []
            )
            waiting = sum(
                max(p.end_offset - (p.committed_offset or 0), 0) for p in parts
            )
            if _topic_gone(snapshots, group, topic):
                gone.append(subject)
            elif parts and waiting <= bound:
                moved.append(subject)
            else:
                still_open[subject] = {}
            continue
        if subject not in snapshots:
            gone.append(subject)
            continue
        snapshot = snapshots[subject]
        if snapshot is None:
            still_open[subject] = dict(opened.get(subject, {}))
            continue
        read = {
            json.dumps([subject, p.topic, p.partition]): (
                p.end_offset,
                p.committed_offset,
            )
            for p in snapshot.partitions
            if p.committed_offset is not None
        }
        remaining: dict[str, int] = {}
        for key, at in opened.get(subject, {}).items():
            if key not in read:
                continue
            end, committed = read[key]
            if end == committed:
                continue
            if end < at:
                # A recreated topic: judged from where it stands now.
                remaining[key] = committed
            elif committed <= at:
                remaining[key] = at
        remaining.update(stood.get(subject, {}))
        if remaining:
            still_open[subject] = remaining
        elif read.keys() & opened.get(subject, {}).keys():
            moved.append(subject)
        else:
            gone.append(subject)
    return still_open, tuple(moved), tuple(gone)


def _load_progress(state_dir: Path) -> dict[str, Any]:
    try:
        raw = json.loads((state_dir / _PROGRESS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _save_progress(state_dir: Path, state: Mapping[str, Any]) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    tmp = state_dir / f".{_PROGRESS_FILE}.tmp"
    tmp.write_text(json.dumps(state), encoding="utf-8")
    tmp.replace(state_dir / _PROGRESS_FILE)


def contract_threshold() -> int:
    """``consumer_group_guard.empty_group_max`` from this node's contract."""
    contract = yaml.safe_load(
        resources.files(f"omnimarket.nodes.{_NODE}")
        .joinpath("contract.yaml")
        .read_text()
    )
    value = contract["consumer_group_guard"]["empty_group_max"]
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError("consumer_group_guard.empty_group_max must be a count")
    return value


def list_group_states(client_config: Mapping[str, str]) -> dict[str, str]:
    """Admin-only listing of group name to UPPER-CASE state; never joins, commits or writes."""
    from confluent_kafka.admin import AdminClient

    admin = AdminClient(dict(client_config))
    listing = admin.list_consumer_groups(request_timeout=_TIMEOUT).result(
        timeout=_TIMEOUT
    )
    if listing.errors:
        # A partial listing under-counts, so it is not a census.
        raise RuntimeError("broker group listing incomplete")
    return {
        g.group_id: str(getattr(g.state, "name", g.state)).rsplit(".", 1)[-1].upper()
        for g in listing.valid
    }


def read_group_states(client_config: Mapping[str, str]) -> dict[str, int]:
    """Admin-only listing: counts by upper-case state; never joins, commits or writes."""
    states = list_group_states(client_config)
    counts: dict[str, int] = {}
    for state in states.values():
        counts[state] = counts.get(state, 0) + 1
    return counts


def _write(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def record(census: ModelConsumerGroupCensus, state_dir: Path) -> None:
    """Write the census, and the heartbeat only when the bus is within the threshold."""
    state_dir.mkdir(parents=True, exist_ok=True)
    text = census.model_dump_json(indent=2) + "\n"
    _write(state_dir / "census.json", text)
    if census.status == "OK":
        _write(state_dir / "last-run.json", text)


def _deliver(
    delivery: ProtocolAlarmDelivery,
    alarms: Mapping[str, str],
    cleared: tuple[str, ...],
    moved: tuple[str, ...],
    held: set[str],
    bus_lane: str,
    now: datetime,
) -> str:
    """ "" when the delivery took what there was to say, else why it did not."""
    evidence = f"{len(alarms)} alarms on the {bus_lane} bus"
    if alarms:
        outcome = EnumDeliveryCondition.ALARM
    elif held:
        outcome = EnumDeliveryCondition.INDETERMINATE
    else:
        outcome = EnumDeliveryCondition.OK
    try:
        result = delivery.handle(
            ModelLabAlarmDeliveryRequest(
                correlation_id=f"{_CONDITION}-{bus_lane}-{now.isoformat()}",
                condition=_CONDITION,
                outcome=outcome,
                alarms=tuple(
                    ModelLabAlarm(condition=_CONDITION, subject=subject, detail=detail)
                    for subject, detail in sorted(alarms.items())
                ),
                cleared_subjects=() if outcome is EnumDeliveryCondition.OK else cleared,
                recovery_detail=f"consumer groups moving again: {', '.join(moved)}"
                if outcome is EnumDeliveryCondition.OK and moved
                else "",
                evidence=evidence,
            )
        )
    except Exception as exc:
        return type(exc).__name__
    if result.outcome in (
        EnumDeliveryOutcome.FAILED,
        EnumDeliveryOutcome.SKIPPED,
    ):
        return result.failure[:300] or result.outcome.value
    return ""


class HandlerConsumerGroupGuardEffect:
    def __init__(
        self,
        state_reader: Callable[[Mapping[str, str]], dict[str, int]] | None = None,
        broker_resolver: Callable[[str], tuple[str, str, dict[str, str]]] | None = None,
        threshold_reader: Callable[[], int] | None = None,
        group_lister: Callable[[Mapping[str, str]], dict[str, str]] | None = None,
        offset_reader: OffsetReader | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._read = state_reader or read_group_states
        self._resolve = broker_resolver or resolve_broker
        self._threshold = threshold_reader or contract_threshold
        self._list = group_lister or list_group_states
        self._offsets = offset_reader or read_group_offsets
        self._clock = clock

    async def handle(
        self, request: ModelConsumerGroupGuardRequest
    ) -> ModelConsumerGroupCensus:
        limit = self._threshold()
        broker = ""
        try:
            broker, _environment, config = self._resolve(request.bus_lane)
            counts = await asyncio.to_thread(self._read, config)
        except Exception as exc:
            # Error text from a client may carry connection credentials: keep the class only.
            return ModelConsumerGroupCensus(
                bus_lane=request.bus_lane,
                broker=broker,
                observed_at=datetime.now(UTC),
                status="FAIL",
                empty_group_max=limit,
                detail="group census unreadable, so the count is unknown",
                error=f"group census unreadable: {type(exc).__name__}",
            )
        total = sum(counts.values())
        empty = counts.get("EMPTY", 0)
        over = empty > limit
        return ModelConsumerGroupCensus(
            bus_lane=request.bus_lane,
            broker=broker,
            observed_at=datetime.now(UTC),
            status="FAIL" if over else "OK",
            groups_total=total,
            groups_empty=empty,
            groups_other=total - empty,
            empty_group_max=limit,
            detail=(
                f"{empty} Empty consumer groups of {total}, "
                f"{'over' if over else 'within'} the contract's {limit}"
            ),
        )

    def watch_progress(
        self,
        census: ModelConsumerGroupCensus,
        state_dir: Path,
        lag_rule: ProtocolLagRule,
        alarm_delivery: ProtocolAlarmDelivery,
    ) -> ModelConsumerGroupCensus:
        """Judge every group of a readable census and fail it when an alarm did not get out."""
        if census.error:
            return census
        stalled, failure = self._judge(
            state_dir, census.bus_lane, lag_rule, alarm_delivery
        )
        detail = f"{census.detail}; {stalled} no-progress or lag alarms"
        return census.model_copy(
            update={
                "status": "FAIL" if failure else census.status,
                "detail": f"{detail}; {failure}" if failure else detail,
                "groups_stalled": stalled,
            }
        )

    def _judge(
        self,
        state_dir: Path,
        bus_lane: str,
        lag_rule: ProtocolLagRule,
        alarm_delivery: ProtocolAlarmDelivery,
    ) -> tuple[int, str]:
        """Return (alarms standing, why the run failed or ""). Never raises."""
        try:
            _broker, _environment, config = self._resolve(bus_lane)
            now = self._clock()
            judged = sorted(self._list(config))
            snapshots = self._offsets(config, judged) if judged else {}
            state = _load_progress(state_dir)
            opened: dict[str, dict[str, int]] = state.get("alarming", {})
            policy = alarm_policy()
            alarms, kept, stood = judge_progress(
                snapshots, state, now, policy, lag_rule
            )
            still_open, moved, gone = settle_open_alarms(
                opened, stood, alarms, snapshots, policy
            )
            unread = sorted(g for g in judged if snapshots.get(g) is None)
            # An unread group keeps its anchors and its open alarm.
            for key, anchor in state.get("anchors", {}).items():
                if json.loads(key)[0] in unread:
                    kept["anchors"][key] = anchor
        except Exception as exc:
            # Client error text may carry connection credentials: keep the class only.
            return 0, f"group progress unreadable: {type(exc).__name__}"
        held = set(still_open) - set(alarms)
        failures = [f"{len(unread)} groups unreadable"] if unread else []
        cleared = tuple(sorted({*moved, *gone}))
        unsent: dict[str, dict[str, int]] = {}
        if alarms or cleared:
            failure = _deliver(
                alarm_delivery, alarms, cleared, moved, held, bus_lane, now
            )
            if failure:
                failures.append(f"alarm undelivered: {failure}")
                unsent = {s: opened.get(s, {}) for s in cleared}
        kept["alarming"] = {**still_open, **unsent}
        try:
            _save_progress(state_dir, kept)
        except OSError as exc:
            failures.append(f"progress state not kept: {type(exc).__name__}")
        return len(alarms), "; ".join(failures)
