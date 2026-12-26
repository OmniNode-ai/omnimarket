# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One alarm row per episode when the Temporal server or its worker is down, one recovery row when both are back.

The row shape is the deploy-job-failed alarm's (omnibase_infra ``handler_deploy_job_reading``): a ``STATUS`` row with
``src=alarm``, ``alarm=<name>``, the owner and the action the owner takes. Three facts are read on each tick:

* the server answers (``server-down`` when it does not);
* a worker is polling the task queue (``worker-not-polling`` when no poller is listed);
* the newest workflow task poll is under ``poll_stale_after_s`` old (``no-task-polled``, also when no poll is known).
  A poll exactly ``poll_stale_after_s`` old is stale.

The first unhealthy tick opens an episode in the state directory and appends the alarm row; later unhealthy ticks of
the same episode write nothing. The first healthy tick after it appends the recovery row and closes the episode. The
episode state is written only after its row was appended, so a row that could not be appended is tried again on the
next tick. A reading informs and refuses nothing: an append error is reported in the result, never raised.

A fourth reason, ``run-not-completed``, is read per declared schedule: its two newest closed runs did not complete.
Each schedule has its own episode: one alarm row naming it, and one recovery row when its newest closed run completed.
A schedule that could not be read keeps its episode as it is.

Each episode is also sent to the alert channel, as a request to the lab alarm's delivery
(``node_lab_alarm_deliver_effect``), when a notifier is injected: once when it opens and once when it recovers. Sending
does not wait for the ledger row. A send that fails is reported in the result and tried again on the next tick.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_temporal_health_alarm_effect.models.model_temporal_health_alarm import (
    ModelAlarmNotice,
    ModelScheduleAlarmRow,
    ModelTemporalHealthAlarmRequest,
    ModelTemporalHealthAlarmResult,
    ModelTemporalHealthFacts,
    ModelTemporalHealthSettings,
)

logger = logging.getLogger(__name__)

EPISODE_FILE = "episode.json"
SCHEDULE_EPISODES_FILE = "schedule_episodes.json"
NOTICES_FILE = "notices.json"
RUN_NOT_COMPLETED = "run-not-completed"
ENVIRONMENT_DOES_NOT_IMPORT = "environment-does-not-import"

# An appender takes one row and returns an error text, or "" when the row was appended.
Appender = Callable[[str], str]
# A notifier sends one delivery request and returns an error text, or "" when it was sent.
Notifier = Callable[[ModelLabAlarmDeliveryRequest], str]


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def evaluate(
    facts: ModelTemporalHealthFacts, settings: ModelTemporalHealthSettings
) -> tuple[str, ...]:
    """The reasons the reading is unhealthy, in a fixed order; empty when every fact read holds."""
    reasons: list[str] = []
    if not facts.server_answers:
        reasons.append("server-down")
    if not facts.worker_polling:
        reasons.append("worker-not-polling")
    if facts.newest_poll_at is None:
        reasons.append("no-task-polled")
    else:
        age_s = (facts.read_at - facts.newest_poll_at).total_seconds()
        if age_s >= settings.poll_stale_after_s:
            reasons.append("no-task-polled")
    if facts.environment_imports is False:
        reasons.append(ENVIRONMENT_DOES_NOT_IMPORT)
    return tuple(reasons)


def _head(settings: ModelTemporalHealthSettings, moment: datetime) -> list[str]:
    cells = [
        f"{_stamp(moment)} | STATUS",
        f"lane={settings.row_lane}",
        "src=alarm",
        f"actor={settings.row_actor}",
        "model=none",
        f"alarm={settings.alarm}",
    ]
    if settings.row_ticket:
        cells.append(f"ticket={settings.row_ticket}")
    return cells


def build_alarm_row(
    settings: ModelTemporalHealthSettings,
    request: ModelTemporalHealthAlarmRequest,
    reasons: tuple[str, ...],
    episode: str,
) -> str:
    facts = request.facts
    newest = _stamp(facts.newest_poll_at) if facts.newest_poll_at else "none"
    cells = [
        *_head(settings, facts.read_at),
        f"host={request.host}",
        "state=alarm",
        f"episode={episode}",
        f"reasons={','.join(reasons)}",
        f"newest_poll_at={newest}",
        f"owner={settings.alarm_owner}",
        f"owner_line={settings.alarm_owner_line}",
        f"Temporal on {request.host} is unhealthy ({', '.join(reasons)}); {facts.detail}".rstrip(
            "; "
        ),
    ]
    return " | ".join(cells)


def build_recovery_row(
    settings: ModelTemporalHealthSettings,
    request: ModelTemporalHealthAlarmRequest,
    episode: str,
) -> str:
    facts = request.facts
    newest = _stamp(facts.newest_poll_at) if facts.newest_poll_at else "none"
    cells = [
        *_head(settings, facts.read_at),
        f"host={request.host}",
        "state=recovered",
        f"episode={episode}",
        f"newest_poll_at={newest}",
        f"Temporal on {request.host} is healthy again: the server answers and a worker polled at {newest}",
    ]
    return " | ".join(cells)


def _episode_reasons(state_dir: Path) -> tuple[str, ...]:
    """The reasons the open episode was opened for; empty when there is no readable episode."""
    try:
        data = json.loads((state_dir / EPISODE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ()
    reasons = data.get("reasons") if isinstance(data, dict) else None
    return tuple(str(r) for r in reasons) if isinstance(reasons, list) else ()


def _read_episode(state_dir: Path) -> str:
    path = state_dir / EPISODE_FILE
    if not path.is_file():
        return ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    episode = data.get("episode") if isinstance(data, dict) else None
    return episode if isinstance(episode, str) else ""


def _write_episode(state_dir: Path, episode: str, reasons: tuple[str, ...]) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    tmp = state_dir / f"{EPISODE_FILE}.tmp"
    tmp.write_text(
        json.dumps({"episode": episode, "reasons": list(reasons)}) + "\n",
        encoding="utf-8",
    )
    tmp.replace(state_dir / EPISODE_FILE)


def build_schedule_row(
    settings: ModelTemporalHealthSettings,
    request: ModelTemporalHealthAlarmRequest,
    schedule_id: str,
    statuses: tuple[str, ...],
    episode: str,
    *,
    recovered: bool,
) -> str:
    cells = [
        *_head(settings, request.facts.read_at),
        f"host={request.host}",
        f"state={'recovered' if recovered else 'alarm'}",
        f"episode={episode}",
        f"schedule={schedule_id}",
    ]
    if recovered:
        cells.append(
            f"A run of schedule {schedule_id} on {request.host} completed again"
        )
    else:
        cells += [
            f"reasons={RUN_NOT_COMPLETED}",
            f"owner={settings.alarm_owner}",
            f"owner_line={settings.alarm_owner_line}",
            f"The two newest closed runs of schedule {schedule_id} on {request.host} did not complete "
            f"({', '.join(statuses[:2])})",
        ]
    return " | ".join(cells)


def _read_schedule_episodes(state_dir: Path) -> dict[str, str]:
    try:
        data = json.loads(
            (state_dir / SCHEDULE_EPISODES_FILE).read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, str)}


def _write_schedule_episodes(state_dir: Path, episodes: dict[str, str]) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    tmp = state_dir / f"{SCHEDULE_EPISODES_FILE}.tmp"
    tmp.write_text(json.dumps(episodes, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(state_dir / SCHEDULE_EPISODES_FILE)


def _read_notices(state_dir: Path) -> dict[str, str]:
    try:
        data = json.loads((state_dir / NOTICES_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, str)}


def _write_notices(state_dir: Path, notices: dict[str, str]) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    tmp = state_dir / f"{NOTICES_FILE}.tmp"
    tmp.write_text(json.dumps(notices, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(state_dir / NOTICES_FILE)


def _readings(
    settings: ModelTemporalHealthSettings,
    request: ModelTemporalHealthAlarmRequest,
) -> list[tuple[str, str, str, bool]]:
    """What this tick read, per subject: the delivery condition, the subject, a detail and whether it is failing.

    A schedule that was not read, or has one failed run and no episode, is left out: it neither opens nor ends one.
    """
    facts, host = request.facts, request.host
    reasons = evaluate(facts, settings)
    detail = (
        f"Temporal on {host} is unhealthy ({', '.join(reasons)}); {facts.detail}"
        if reasons
        else f"Temporal on {host} is healthy again: the server answers and a worker is polling"
    )
    readings = [(f"temporal_down/{host}", host, detail.rstrip("; "), bool(reasons))]
    for runs in facts.schedule_runs:
        schedule_id, newest = runs.schedule_id, runs.statuses[:2]
        failing = len(newest) == 2 and "completed" not in newest
        if not failing and newest[:1] != ("completed",):
            continue
        text = (
            f"The two newest closed runs of schedule {schedule_id} on {host} did not complete"
            if failing
            else f"A run of schedule {schedule_id} on {host} completed again"
        )
        condition = f"temporal_run_not_completed/{host}/{schedule_id}"
        readings.append((condition, schedule_id, text, failing))
    return readings


def _no_appender(row: str) -> str:
    return "no appender is configured for the alarm row"


class HandlerTemporalHealthAlarm:
    """Turn one reading into at most one alarm or recovery row."""

    def __init__(
        self,
        *,
        settings: ModelTemporalHealthSettings | None = None,
        append: Appender | None = None,
        notify: Notifier | None = None,
    ) -> None:
        # Both optional so the routed handler boots with no constructor arguments; a row with no appender is
        # reported as unappended (and tried again next tick), never raised.
        self._settings = settings or ModelTemporalHealthSettings()
        self._append: Appender = append or _no_appender
        self._notify = notify

    def handle(
        self, request: ModelTemporalHealthAlarmRequest
    ) -> ModelTemporalHealthAlarmResult:
        request = self._hold_unread_environment(request)
        server = self._handle_server(request)
        rows, failing = self._handle_schedules(request)
        reasons = (*server.reasons, RUN_NOT_COMPLETED) if failing else server.reasons
        return server.model_copy(
            update={
                "verdict": "unhealthy" if reasons else "healthy",
                "reasons": reasons,
                "schedule_rows": rows,
                "unread_schedules": request.facts.unread_schedules,
                "notices": self._handle_notices(request),
            }
        )

    def _hold_unread_environment(
        self, request: ModelTemporalHealthAlarmRequest
    ) -> ModelTemporalHealthAlarmRequest:
        """An unread import does not end an episode that was opened because the import failed."""
        if (
            request.facts.environment_imports is not None
            or not self._settings.environment_import_command
            or ENVIRONMENT_DOES_NOT_IMPORT not in _episode_reasons(request.state_dir)
        ):
            return request
        facts = request.facts.model_copy(update={"environment_imports": False})
        return request.model_copy(update={"facts": facts})

    def _handle_notices(
        self, request: ModelTemporalHealthAlarmRequest
    ) -> tuple[ModelAlarmNotice, ...]:
        """Send each episode that opened or recovered and has not been sent yet."""
        if self._notify is None:
            return ()
        sent = _read_notices(request.state_dir)
        notices: list[ModelAlarmNotice] = []
        for condition, subject, detail, failing in _readings(self._settings, request):
            if failing == (condition in sent):
                continue
            episode = sent.get(condition) or _stamp(request.facts.read_at)
            outcome = (
                EnumDeliveryCondition.ALARM if failing else EnumDeliveryCondition.OK
            )
            error = self._notify(
                ModelLabAlarmDeliveryRequest(
                    correlation_id=str(
                        uuid5(NAMESPACE_URL, f"onex:{condition}:{episode}:{outcome}")
                    ),
                    condition=condition,
                    outcome=outcome,
                    alarms=(
                        ModelLabAlarm(
                            condition=condition, subject=subject, detail=detail
                        ),
                    )
                    if failing
                    else (),
                    recovery_detail="" if failing else detail,
                )
            )
            notices.append(
                ModelAlarmNotice(
                    condition=condition, outcome=outcome, episode=episode, error=error
                )
            )
            if error:
                logger.warning("temporal alarm notice not sent: %s", error)
                continue
            if failing:
                sent[condition] = episode
            else:
                del sent[condition]
            _write_notices(request.state_dir, sent)
        return tuple(notices)

    def _handle_schedules(
        self, request: ModelTemporalHealthAlarmRequest
    ) -> tuple[tuple[ModelScheduleAlarmRow, ...], bool]:
        """The rows of this tick, and whether any schedule is failing."""
        episodes = _read_schedule_episodes(request.state_dir)
        rows: list[ModelScheduleAlarmRow] = []
        failing = set(episodes)
        for runs in request.facts.schedule_runs:
            schedule_id, newest = runs.schedule_id, runs.statuses[:2]
            episode = episodes.get(schedule_id, "")
            if episode:
                if not newest or newest[0] != "completed":
                    continue
                failing.discard(schedule_id)
            else:
                if len(newest) < 2 or "completed" in newest:
                    continue
                failing.add(schedule_id)
            recovered = bool(episode)
            episode = episode or _stamp(request.facts.read_at)
            row = build_schedule_row(
                self._settings,
                request,
                schedule_id,
                newest,
                episode,
                recovered=recovered,
            )
            error = self._append(row)
            rows.append(
                ModelScheduleAlarmRow(
                    schedule_id=schedule_id,
                    row_kind="recovery" if recovered else "alarm",
                    row=row,
                    outcome="unappended" if error else "appended",
                    episode=episode,
                    error=error,
                )
            )
            if error:
                logger.warning("temporal schedule row not appended: %s", error)
                continue
            if recovered:
                del episodes[schedule_id]
            else:
                episodes[schedule_id] = episode
            _write_schedule_episodes(request.state_dir, episodes)
        if request.facts.unread_schedules and request.facts.server_answers:
            logger.warning(
                "temporal schedule runs not read: %s",
                ", ".join(request.facts.unread_schedules),
            )
        return tuple(rows), bool(failing)

    def _handle_server(
        self, request: ModelTemporalHealthAlarmRequest
    ) -> ModelTemporalHealthAlarmResult:
        reasons = evaluate(request.facts, self._settings)
        episode = _read_episode(request.state_dir)
        if reasons:
            if episode:
                return ModelTemporalHealthAlarmResult(
                    verdict="unhealthy", reasons=reasons, episode=episode
                )
            episode = _stamp(request.facts.read_at)
            row = build_alarm_row(self._settings, request, reasons, episode)
            error = self._append(row)
            if error:
                logger.warning("temporal alarm row not appended: %s", error)
                return ModelTemporalHealthAlarmResult(
                    verdict="unhealthy",
                    reasons=reasons,
                    row_kind="alarm",
                    row=row,
                    outcome="unappended",
                    episode=episode,
                    error=error,
                )
            _write_episode(request.state_dir, episode, reasons)
            return ModelTemporalHealthAlarmResult(
                verdict="unhealthy",
                reasons=reasons,
                row_kind="alarm",
                row=row,
                outcome="appended",
                episode=episode,
            )
        if not episode:
            return ModelTemporalHealthAlarmResult(verdict="healthy")
        row = build_recovery_row(self._settings, request, episode)
        error = self._append(row)
        if error:
            logger.warning("temporal recovery row not appended: %s", error)
            return ModelTemporalHealthAlarmResult(
                verdict="healthy",
                row_kind="recovery",
                row=row,
                outcome="unappended",
                episode=episode,
                error=error,
            )
        (request.state_dir / EPISODE_FILE).unlink(missing_ok=True)
        return ModelTemporalHealthAlarmResult(
            verdict="healthy",
            row_kind="recovery",
            row=row,
            outcome="appended",
            episode=episode,
        )
