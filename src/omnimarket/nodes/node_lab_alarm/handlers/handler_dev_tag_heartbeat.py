# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The dev-tag-heartbeat condition: the dev lane follows the newest build, or the deploy agent's heartbeat is fresh.

The source is the overlay's choice (OMN-23937): the records the lab dev build and rollout write, which
read current or behind, or a deploy agent's heartbeat document. Both reach this handler as one
heartbeat document, so the streak, the alarm and the delivery rules below are the same for both.

The old lab alarm's dev-tag heartbeat, ported with its rule unchanged: a beat that is missing, stale or
alarmed is a breach. A repository alarms only after its streak of consecutive breaching runs reaches the
overlay's persistence bound; before that the run is OK with a waiting reason. An unreadable source, a
document with no heartbeat object, or a malformed beat is INDETERMINATE, never ALARM and never OK.
When the overlay also declares the agent's systemd USER unit (OMN-26316), the unit is read first: a
unit that is loaded but not active breaches under the subject ``unit:<name>`` on the same bound, in the
same streak store, so a stopped unit is seen at once and not only once the beat-age bound has aged out.
A unit that is not found in the user scope (a wrong name or host) and a state that cannot be read are
INDETERMINATE, never ALARM and never OK: ``is-active`` prints "inactive" for a unit that does not
exist too, so only a loaded unit's state can ever alarm.
"""

from __future__ import annotations

import http.client
import json
import ssl
import urllib.request
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from omnimarket.handlers.lab_rollout_decision import parse_build_tag
from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_dev_tag_heartbeat import (
    EnumDevTagHeartbeatFault,
    EnumDevTagHeartbeatOutcome,
    ModelDevTagHeartbeatCommand,
    ModelDevTagHeartbeatResult,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_old_build_watch import (
    ModelOldBuildWatch,
    ModelWatchedWorkload,
)
from omnimarket.nodes.node_lab_alarm.overlay import ModelDevTagHeartbeatSettings
from omnimarket.nodes.node_lab_alarm.protocols import (
    HeartbeatUnreadableError,
    ProtocolAlarmDelivery,
    ProtocolGrowthStreakStore,
    ProtocolHeartbeatSource,
    ProtocolUnitStateSource,
    UnitStateUnreadableError,
)

CONTRACT = Path(__file__).resolve().parents[1] / "contract.yaml"

CONDITION = "dev_tag_heartbeat"


def load_topics(path: Path = CONTRACT) -> dict[str, str]:
    """Topics by role from the node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return dict(contract["topics"])


def load_old_build_watch(path: Path = CONTRACT) -> ModelOldBuildWatch:
    """The old-build watch from the node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return ModelOldBuildWatch.model_validate(contract["old_build_watch"])


class HandlerDevTagHeartbeat:
    """Read the deploy agent's heartbeat, and its USER unit when declared; a breach alarms when its streak reaches the bound."""

    def __init__(
        self,
        *,
        settings: ModelDevTagHeartbeatSettings,
        source: ProtocolHeartbeatSource,
        streaks: ProtocolGrowthStreakStore,
        delivery: ProtocolAlarmDelivery | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        unit_source: ProtocolUnitStateSource | None = None,
    ) -> None:
        self._settings = settings
        self._source = source
        self._streaks = streaks
        self._delivery = delivery
        self._clock = clock
        self._unit_source = unit_source

    def handle(
        self, request: ModelDevTagHeartbeatCommand
    ) -> ModelDevTagHeartbeatResult:
        repositories = self._settings.repositories
        if request.fault is EnumDevTagHeartbeatFault.STALE_BEAT:
            first = repositories[0]
            detail = (
                f"the lane is behind {first}'s newest dev tag (injected: stale-beat): "
                f"running (injected), behind for (injected)s, past the agent's (injected)s bound"
            )
            return self._finish(
                request,
                EnumDevTagHeartbeatOutcome.ALARM,
                repositories,
                (),
                (f"dev-tag-heartbeat:{first}: {detail}",),
                ("injected: stale-beat",),
                detail,
            )
        unit = self._settings.unit
        unit_source = self._unit_source
        alarms: list[str] = []
        reasons: list[str] = []
        readings: list[str] = []
        breaching: dict[str, int] = {}
        stored = self._streaks.load()
        unit_keys: tuple[str, ...] = ()
        watched_cleared: list[str] = []
        watched_unreadable = False
        if unit is not None and unit_source is not None:
            # The unit is read first: a stopped unit breaches on its own streak instead of
            # waiting for the beat-age bound to age a stale beat out.
            try:
                load_state, active_state = unit_source.read()
            except UnitStateUnreadableError as exc:
                return self._finish(
                    request,
                    EnumDevTagHeartbeatOutcome.INDETERMINATE,
                    repositories,
                    (),
                    (),
                    ("unit-unreadable",),
                    f"the deploy agent's user unit {unit.name} could not be read: {exc}",
                )
            if load_state != "loaded":
                detail = (
                    f"no unit named {unit.name} is loaded in the user scope of the declared "
                    f"host (LoadState {load_state}); is-active would print inactive for it "
                    f"too, so the declared name or host is wrong"
                )
                return self._finish(
                    request,
                    EnumDevTagHeartbeatOutcome.INDETERMINATE,
                    repositories,
                    (),
                    (),
                    (f"unit-not-found:{unit.name} (user scope)",),
                    detail,
                )
            readings.append(f"unit {unit.name}: {active_state}")
            key = f"unit:{unit.name}"
            # Tracked on every read of a loaded unit, active or not: the save below drops the
            # key when this run does not breach, which is what clears the unit's streak.
            unit_keys = (key,)
            if active_state != "active":
                streak = stored.get(key, 0) + 1
                breaching[key] = streak
                self._classify(
                    key,
                    streak,
                    f"the deploy agent's user unit {unit.name} reads {active_state} "
                    "(user scope), not active",
                    alarms,
                    reasons,
                )
        record = self._settings.lab_record
        if record is not None and record.cluster_api is not None:
            watch = load_old_build_watch()
            watched_now = self._clock()
            for workload in watch.workloads:
                key = f"build:{workload.subject}"
                try:
                    tags = self._watched_tags(workload)
                except HeartbeatUnreadableError:
                    reasons.append(f"watched-unreadable:{workload.subject}")
                    readings.append(f"{workload.subject}: unread")
                    watched_unreadable = True
                    continue
                if not tags:
                    readings.append(f"{workload.subject}: zero replicas")
                    watched_cleared.append(key)
                    continue
                parsed: list[tuple[datetime, str]] = []
                unparseable = False
                for tag in tags:
                    entry = parse_build_tag(tag)
                    if entry is None:
                        unparseable = True
                        break
                    parsed.append((entry[0], tag))
                if unparseable:
                    reasons.append(f"watched-unreadable:{workload.subject}")
                    readings.append(f"{workload.subject}: unread")
                    watched_unreadable = True
                    continue
                oldest_time, oldest_tag = min(parsed, key=lambda entry: entry[0])
                age = (watched_now - oldest_time).total_seconds()
                if age > watch.max_age_seconds:
                    readings.append(f"{workload.subject}: old ({age:.0f}s)")
                    streak = stored.get(key, 0) + 1
                    breaching[key] = streak
                    self._classify(
                        key,
                        streak,
                        f"the watched workload {workload.subject} runs deployment "
                        f"{workload.deployment} in namespace {workload.namespace} on build "
                        f"{oldest_tag}, {age:.0f}s old, past the {watch.max_age_seconds:g}s bound",
                        alarms,
                        reasons,
                    )
                else:
                    readings.append(f"{workload.subject}: current build")
                    watched_cleared.append(key)
        try:
            document = self._source.read()
        except HeartbeatUnreadableError as exc:
            if breaching or watched_unreadable or watched_cleared:
                # A stopped unit stops the heartbeat too: the unit breach is judged on its own
                # streak, and the heartbeat's unreadability joins the reasons meanwhile.
                if request.write:
                    to_save = dict(stored)
                    for cleared_key in (*unit_keys, *watched_cleared):
                        to_save.pop(cleared_key, None)
                    to_save.update(breaching)
                    self._streaks.save(to_save)
                if (
                    max(breaching.values(), default=0)
                    >= self._settings.persistence.persist_runs
                ):
                    return self._finish(
                        request,
                        EnumDevTagHeartbeatOutcome.ALARM,
                        repositories,
                        tuple(readings),
                        tuple(alarms),
                        tuple(reasons),
                        "; ".join(readings),
                    )
                return self._finish(
                    request,
                    EnumDevTagHeartbeatOutcome.INDETERMINATE,
                    repositories,
                    tuple(readings),
                    (),
                    ("heartbeat-unreadable", *reasons),
                    "; ".join(readings),
                )
            return self._finish(
                request,
                EnumDevTagHeartbeatOutcome.INDETERMINATE,
                repositories,
                (),
                (),
                ("heartbeat-unreadable",),
                f"the dev-tag heartbeat source could not be read: {exc}",
            )
        heartbeat = document.get("heartbeat")
        if not isinstance(heartbeat, Mapping):
            return self._finish(
                request,
                EnumDevTagHeartbeatOutcome.INDETERMINATE,
                repositories,
                tuple(readings),
                (),
                ("no-heartbeat-object",),
                "the deploy agent's document has no heartbeat mapping",
            )
        now = self._clock()
        for repo in repositories:
            beat = heartbeat.get(repo)
            if not isinstance(beat, Mapping):
                detail = (
                    f"the deploy agent has no beat for {repo}, so nothing is checking "
                    f"the lane against its newest dev tag"
                )
                readings.append(f"{repo}: no beat")
                streak = stored.get(repo, 0) + 1
                breaching[repo] = streak
                self._classify(repo, streak, detail, alarms, reasons)
                continue
            observed_at = beat.get("observed_at")
            if not isinstance(observed_at, str):
                readings.append(f"{repo}: malformed observed_at")
                return self._finish(
                    request,
                    EnumDevTagHeartbeatOutcome.INDETERMINATE,
                    repositories,
                    tuple(readings),
                    (),
                    ("beat-malformed",),
                    f"the beat for {repo} has no parseable observed_at",
                )
            try:
                observed = datetime.fromisoformat(observed_at)
            except ValueError:
                readings.append(f"{repo}: malformed observed_at")
                return self._finish(
                    request,
                    EnumDevTagHeartbeatOutcome.INDETERMINATE,
                    repositories,
                    tuple(readings),
                    (),
                    ("beat-malformed",),
                    f"the beat for {repo} has no parseable observed_at",
                )
            if observed.tzinfo is None:
                observed = observed.replace(tzinfo=UTC)
            age = (now - observed).total_seconds()
            if age > self._settings.max_age_seconds:
                detail = (
                    f"the dev-tag heartbeat for {repo} is stale: last observed {observed_at}, "
                    f"{age:.0f}s ago, past the {self._settings.max_age_seconds:g}s bound"
                )
                readings.append(f"{repo}: stale ({age:.0f}s)")
                streak = stored.get(repo, 0) + 1
                breaching[repo] = streak
                self._classify(repo, streak, detail, alarms, reasons)
                continue
            # The lab record says current or behind; a deploy agent's beat carries no such word.
            reading = beat.get("reading")
            if beat.get("alarm") is True:
                bound_owner = "" if reading else "agent's "
                newest_tag = beat.get("newest_tag", "")
                running_ref = beat.get("running_ref", "")
                lag_seconds = beat.get("lag_seconds", 0)
                alarm_after_seconds = beat.get("alarm_after_seconds", 0)
                detail = (
                    f"the lane is behind {repo}'s newest dev tag {newest_tag}: "
                    f"running {running_ref}, behind for {lag_seconds}s, "
                    f"past the {bound_owner}{alarm_after_seconds}s bound"
                )
                readings.append(f"{repo}: {reading or 'alarmed'}")
                streak = stored.get(repo, 0) + 1
                breaching[repo] = streak
                self._classify(repo, streak, detail, alarms, reasons)
                continue
            readings.append(f"{repo}: {reading or 'fresh'}")
        if request.write:
            to_save = dict(stored)
            for repo in repositories:
                if repo in breaching:
                    to_save[repo] = breaching[repo]
                else:
                    to_save.pop(repo, None)
            for key in unit_keys:
                if key in breaching:
                    to_save[key] = breaching[key]
                else:
                    to_save.pop(key, None)
            # A watched key that was not read this run keeps its stored streak.
            for key in watched_cleared:
                to_save.pop(key, None)
            to_save.update(breaching)
            self._streaks.save(to_save)
        outcome = (
            EnumDevTagHeartbeatOutcome.ALARM
            if alarms
            else EnumDevTagHeartbeatOutcome.INDETERMINATE
            if watched_unreadable
            else EnumDevTagHeartbeatOutcome.OK
        )
        evidence = "; ".join(readings) if readings else "no repositories declared"
        return self._finish(
            request,
            outcome,
            repositories,
            tuple(readings),
            tuple(alarms),
            tuple(reasons),
            evidence,
        )

    def _watched_tags(self, workload: ModelWatchedWorkload) -> tuple[str, ...]:
        """The build tags one watched Deployment runs, listed through the lab record's cluster API.

        Empty at zero replicas. An unlisted namespace, an absent Deployment or one that runs no
        image of the record raises HeartbeatUnreadableError.
        """
        record = self._settings.lab_record
        if record is None or record.cluster_api is None:
            raise HeartbeatUnreadableError("the overlay names no cluster API")
        api = record.cluster_api
        try:
            bearer = Path(api.token_path).read_text(encoding="utf-8").strip()
            request = urllib.request.Request(
                f"{api.url.rstrip('/')}/apis/apps/v1/namespaces/{workload.namespace}/deployments",
                headers={"Authorization": f"Bearer {bearer}"},
            )
            context = (
                ssl.create_default_context(cafile=api.ca_path)
                if request.type == "https"
                else None
            )
            with (
                urllib.request.urlopen(  # no-contract-check: the cluster API url is injected by the overlay
                    request, timeout=self._settings.timeout_seconds, context=context
                ) as response
            ):
                payload: Any = json.loads(response.read())
            spec = next(
                item["spec"]
                for item in payload["items"]
                if item["metadata"]["name"] == workload.deployment
            )
            if spec.get("replicas", 1) == 0:
                return ()
            tags = tuple(
                image.rsplit(":", 1)[1]
                for container in spec["template"]["spec"]["containers"]
                if (image := container["image"])
                .rsplit(":", 1)[0]
                .endswith(f"/{record.image_repository}")
            )
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            IndexError,
            StopIteration,
            http.client.HTTPException,
        ) as exc:
            raise HeartbeatUnreadableError(
                f"{workload.deployment} could not be read ({type(exc).__name__})"
            ) from exc
        if not tags:
            raise HeartbeatUnreadableError(
                f"{workload.deployment} runs no {record.image_repository} image"
            )
        return tags

    def _classify(
        self,
        subject: str,
        streak: int,
        detail: str,
        alarms: list[str],
        reasons: list[str],
    ) -> None:
        """One breaching subject's verdict: an alarm line at the bound, a waiting reason before it.

        ``subject`` is a repository name or a ``unit:<name>`` key; both live in the same streak store.
        """
        bound = self._settings.persistence.persist_runs
        if streak >= bound:
            alarms.append(f"dev-tag-heartbeat:{subject}: {detail}")
        else:
            reasons.append(f"waiting:{subject}: run {streak} of {bound}")

    def _finish(
        self,
        request: ModelDevTagHeartbeatCommand,
        outcome: EnumDevTagHeartbeatOutcome,
        repositories: tuple[str, ...],
        readings: tuple[str, ...],
        alarms: tuple[str, ...],
        reasons: tuple[str, ...],
        evidence: str,
    ) -> ModelDevTagHeartbeatResult:
        failure = ""
        if outcome is EnumDevTagHeartbeatOutcome.ALARM:
            failure = f"alarm:{CONDITION}" + "".join(f";{r}" for r in reasons)
        elif outcome is EnumDevTagHeartbeatOutcome.INDETERMINATE:
            failure = "indeterminate:" + ";".join(reasons)
        result = ModelDevTagHeartbeatResult(
            correlation_id=request.correlation_id,
            outcome=outcome,
            fault=request.fault,
            repositories=repositories,
            readings=readings,
            alarms=alarms,
            reasons=reasons,
            evidence=evidence,
            failure=failure,
        )
        return self._deliver(request, result)

    def _deliver(
        self, request: ModelDevTagHeartbeatCommand, result: ModelDevTagHeartbeatResult
    ) -> ModelDevTagHeartbeatResult:
        """Hand the verdict to the alarm delivery; a probe and a drill never deliver.

        An INDETERMINATE or OK verdict is handed over too, as HandlerBrokerLag does: an OK is what
        clears an episode that an alarm opened. A delivery that fails or cannot run is named in the
        result's failure, so the run ends as an alarm meanwhile.
        """
        if (
            self._delivery is None
            or not request.write
            or request.fault is not EnumDevTagHeartbeatFault.NONE
        ):
            return result
        try:
            typed = []
            for line in result.alarms:
                subject, separator, detail = line.partition(": ")
                if not separator:
                    raise ValueError(
                        f"alarm line {line!r} names no subject before ': '"
                    )
                typed.append(
                    ModelLabAlarm(condition=CONDITION, subject=subject, detail=detail)
                )
            reply = self._delivery.handle(
                ModelLabAlarmDeliveryRequest(
                    correlation_id=request.correlation_id,
                    condition=CONDITION,
                    outcome=EnumDeliveryCondition(result.outcome.value),
                    alarms=tuple(typed),
                    evidence=result.evidence,
                )
            )
        except (ValueError, OSError) as exc:
            return self._with_delivery_failure(
                result, (), f"delivery-unavailable:{type(exc).__name__}"
            )
        entries = tuple(d.line() for d in reply.deliveries)
        if reply.outcome is EnumDeliveryOutcome.FAILED:
            return self._with_delivery_failure(
                result, entries, f"delivery-failed:{reply.failure}"
            )
        return result.model_copy(update={"delivery": entries})

    @staticmethod
    def _with_delivery_failure(
        result: ModelDevTagHeartbeatResult, entries: tuple[str, ...], failure: str
    ) -> ModelDevTagHeartbeatResult:
        return result.model_copy(
            update={
                "delivery": entries,
                "failure": f"{result.failure}; {failure}"
                if result.failure
                else failure,
            }
        )


def events_for(
    result: ModelDevTagHeartbeatResult, topics: Mapping[str, str]
) -> list[tuple[str, dict[str, object]]]:
    """The chain of one run: started, then the completed or the failed terminal."""
    cid = result.correlation_id
    chain: list[tuple[str, dict[str, object]]] = [
        (topics["dev_tag_heartbeat_run_started"], {"correlation_id": cid})
    ]
    final = topics[
        "dev_tag_heartbeat_run_completed"
        if result.outcome is EnumDevTagHeartbeatOutcome.OK
        else "dev_tag_heartbeat_run_failed"
    ]
    chain.append(
        (
            final,
            {
                "correlation_id": cid,
                "outcome": result.outcome.value,
                "fault": result.fault.value,
                "repositories": list(result.repositories),
                "reasons": list(result.reasons),
                "failure": result.failure,
            },
        )
    )
    return chain


__all__ = [
    "CONDITION",
    "HandlerDevTagHeartbeat",
    "events_for",
    "load_old_build_watch",
    "load_topics",
]
