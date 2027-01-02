# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One alarm row per episode when the Temporal server or its worker is down, one recovery row when both are back.

The row shape is the deploy-job-failed alarm's (omnibase_infra ``handler_deploy_job_reading``): a ``STATUS`` row with
``src=alarm``, ``alarm=<name>``, the owner and the action the owner takes. Three facts are read on each tick:

* the server answers (``server-down`` when it does not);
* a worker is polling the task queue (``worker-not-polling`` when no poller is listed);
* the newest workflow task poll is under ``poll_stale_after_s`` old (``no-task-polled``, also when no poll is known).
  A poll exactly ``poll_stale_after_s`` old is stale.

The first unhealthy tick opens an episode in the state directory, holding the alarm row marked unsent, and then
appends that row; later unhealthy ticks of the same episode write nothing. An unsent row (the append failed, or the
tick was cut during it) is sent again by the next tick, with the same text and so the same append request. The first
healthy tick after it appends the recovery row and closes the episode. A reading informs and refuses nothing: an append
error is reported in the result, never raised.

A task queue that could not be read while the server answers writes no alarm row until the next tick could not read it
either; it neither opens nor ends an episode on its own.

A fourth reason, ``run-not-completed``, is read per declared schedule: its two newest closed runs did not complete.
Each schedule has its own episode: one alarm row naming it, and one recovery row when its newest closed run completed.
A schedule that could not be read keeps its episode as it is.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from omnimarket.nodes.node_temporal_health_alarm_effect.models.model_temporal_health_alarm import (
    ModelScheduleAlarmRow,
    ModelTemporalHealthAlarmRequest,
    ModelTemporalHealthAlarmResult,
    ModelTemporalHealthFacts,
    ModelTemporalHealthSettings,
)

logger = logging.getLogger(__name__)

EPISODE_FILE = "episode.json"
SCHEDULE_EPISODES_FILE = "schedule_episodes.json"
SCHEDULE_UNSENT_FILE = "schedule_unsent.json"
QUEUE_UNREAD_FILE = "task_queue_unread"
TASK_QUEUE_UNREAD = "task-queue-unread"
RUN_NOT_COMPLETED = "run-not-completed"

# An appender takes one row and returns an error text, or "" when the row was appended.
Appender = Callable[[str], str]


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def evaluate(
    facts: ModelTemporalHealthFacts, settings: ModelTemporalHealthSettings
) -> tuple[str, ...]:
    """The reasons the reading is unhealthy, in a fixed order; empty when all three facts hold."""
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


def _write_json(state_dir: Path, name: str, data: object) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    tmp = state_dir / f"{name}.tmp"
    tmp.write_text(json.dumps(data, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(state_dir / name)


def _read_json(state_dir: Path, name: str) -> dict[str, object]:
    try:
        data = json.loads((state_dir / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _read_episode(state_dir: Path) -> tuple[str, tuple[str, ...], str]:
    """The open episode, its reasons and its alarm row while that row is unsent; an empty episode when none is open."""
    data = _read_json(state_dir, EPISODE_FILE)
    episode, reasons = data.get("episode"), data.get("reasons")
    row = data.get("unsent_row")
    return (
        episode if isinstance(episode, str) else "",
        tuple(str(r) for r in reasons) if isinstance(reasons, list) else (),
        row if isinstance(row, str) else "",
    )


def _write_episode(
    state_dir: Path, episode: str, reasons: tuple[str, ...], unsent_row: str = ""
) -> None:
    data: dict[str, object] = {"episode": episode, "reasons": list(reasons)}
    if unsent_row:
        data["unsent_row"] = unsent_row
    _write_json(state_dir, EPISODE_FILE, data)


def _first_unread_queue(state_dir: Path, unread: bool) -> bool:
    """True when this tick could not read the task queue and the tick before it could."""
    marker = state_dir / QUEUE_UNREAD_FILE
    if not unread:
        marker.unlink(missing_ok=True)
        return False
    if marker.exists():
        return False
    state_dir.mkdir(parents=True, exist_ok=True)
    marker.touch()
    return True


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
    data = _read_json(state_dir, SCHEDULE_EPISODES_FILE)
    return {k: v for k, v in data.items() if isinstance(v, str)}


def _read_unsent_schedule_rows(state_dir: Path) -> dict[str, dict[str, str]]:
    data = _read_json(state_dir, SCHEDULE_UNSENT_FILE)
    return {
        k: v
        for k, v in data.items()
        if isinstance(v, dict) and {"episode", "row"} <= v.keys()
    }


def _no_appender(row: str) -> str:
    return "no appender is configured for the alarm row"


class HandlerTemporalHealthAlarm:
    """Turn one reading into at most one alarm or recovery row."""

    def __init__(
        self,
        *,
        settings: ModelTemporalHealthSettings | None = None,
        append: Appender | None = None,
    ) -> None:
        # Both optional so the routed handler boots with no constructor arguments; a row with no appender is
        # reported as unappended (and tried again next tick), never raised.
        self._settings = settings or ModelTemporalHealthSettings()
        self._append: Appender = append or _no_appender

    def handle(
        self, request: ModelTemporalHealthAlarmRequest
    ) -> ModelTemporalHealthAlarmResult:
        server = self._handle_server(request)
        rows, failing = self._handle_schedules(request)
        reasons = (*server.reasons, RUN_NOT_COMPLETED) if failing else server.reasons
        return server.model_copy(
            update={
                "verdict": "unhealthy" if reasons else "healthy",
                "reasons": reasons,
                "schedule_rows": rows,
                "unread_schedules": request.facts.unread_schedules,
            }
        )

    def _handle_schedules(
        self, request: ModelTemporalHealthAlarmRequest
    ) -> tuple[tuple[ModelScheduleAlarmRow, ...], bool]:
        """The rows of this tick, and whether any schedule is failing."""
        episodes = _read_schedule_episodes(request.state_dir)
        unsent = _read_unsent_schedule_rows(request.state_dir)
        rows: list[ModelScheduleAlarmRow] = []
        for schedule_id, owed in list(unsent.items()):
            episodes[schedule_id] = owed["episode"]
            rows.append(
                self._append_schedule_alarm(
                    request.state_dir, unsent, schedule_id, owed
                )
            )
        if rows:
            _write_json(request.state_dir, SCHEDULE_EPISODES_FILE, episodes)
        failing = set(episodes)
        for runs in request.facts.schedule_runs:
            schedule_id, newest = runs.schedule_id, runs.statuses[:2]
            if schedule_id in unsent:
                continue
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
            if not recovered:
                unsent[schedule_id] = {"episode": episode, "row": row}
                _write_json(request.state_dir, SCHEDULE_UNSENT_FILE, unsent)
                episodes[schedule_id] = episode
                _write_json(request.state_dir, SCHEDULE_EPISODES_FILE, episodes)
                rows.append(
                    self._append_schedule_alarm(
                        request.state_dir, unsent, schedule_id, unsent[schedule_id]
                    )
                )
                continue
            error = self._append(row)
            rows.append(
                ModelScheduleAlarmRow(
                    schedule_id=schedule_id,
                    row_kind="recovery",
                    row=row,
                    outcome="unappended" if error else "appended",
                    episode=episode,
                    error=error,
                )
            )
            if error:
                logger.warning("temporal schedule row not appended: %s", error)
                continue
            del episodes[schedule_id]
            _write_json(request.state_dir, SCHEDULE_EPISODES_FILE, episodes)
        if request.facts.unread_schedules and request.facts.server_answers:
            logger.warning(
                "temporal schedule runs not read: %s",
                ", ".join(request.facts.unread_schedules),
            )
        return tuple(rows), bool(failing)

    def _append_schedule_alarm(
        self,
        state_dir: Path,
        unsent: dict[str, dict[str, str]],
        schedule_id: str,
        owed: dict[str, str],
    ) -> ModelScheduleAlarmRow:
        """Append one saved alarm row and drop it from the unsent rows once it is in."""
        error = self._append(owed["row"])
        result = ModelScheduleAlarmRow(
            schedule_id=schedule_id,
            row_kind="alarm",
            row=owed["row"],
            outcome="unappended" if error else "appended",
            episode=owed["episode"],
            error=error,
        )
        if error:
            logger.warning("temporal schedule row not appended: %s", error)
        else:
            del unsent[schedule_id]
            _write_json(state_dir, SCHEDULE_UNSENT_FILE, unsent)
        return result

    def _send_alarm(
        self,
        request: ModelTemporalHealthAlarmRequest,
        reasons: tuple[str, ...],
        episode: str,
        episode_reasons: tuple[str, ...],
        row: str,
    ) -> ModelTemporalHealthAlarmResult:
        """Append an episode's saved alarm row and mark it sent once it is in."""
        error = self._append(row)
        if error:
            logger.warning("temporal alarm row not appended: %s", error)
        else:
            _write_episode(request.state_dir, episode, episode_reasons)
        return ModelTemporalHealthAlarmResult(
            verdict="unhealthy" if reasons else "healthy",
            reasons=reasons,
            row_kind="alarm",
            row=row,
            outcome="unappended" if error else "appended",
            episode=episode,
            error=error,
        )

    def _handle_server(
        self, request: ModelTemporalHealthAlarmRequest
    ) -> ModelTemporalHealthAlarmResult:
        reasons = evaluate(request.facts, self._settings)
        first_unread = _first_unread_queue(
            request.state_dir, request.facts.task_queue_unread
        )
        episode, episode_reasons, unsent_row = _read_episode(request.state_dir)
        if unsent_row:
            sent = self._send_alarm(
                request, reasons, episode, episode_reasons, unsent_row
            )
            if reasons or sent.error:
                return sent
        if reasons:
            if episode:
                return ModelTemporalHealthAlarmResult(
                    verdict="unhealthy", reasons=reasons, episode=episode
                )
            if first_unread:
                return ModelTemporalHealthAlarmResult(
                    verdict="unhealthy", reasons=(TASK_QUEUE_UNREAD,)
                )
            episode = _stamp(request.facts.read_at)
            row = build_alarm_row(self._settings, request, reasons, episode)
            _write_episode(request.state_dir, episode, reasons, unsent_row=row)
            return self._send_alarm(request, reasons, episode, reasons, row)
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
