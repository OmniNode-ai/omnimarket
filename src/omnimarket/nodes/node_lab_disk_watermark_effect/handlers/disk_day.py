# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The disk day: what each host's runs noted, and one verdict a day over all of them (OMN-28174).

A reading says how the disks are now. Nothing said whether the lab had been free of a full volume for a week, so "fixed" was a
claim. Each run notes the day in a file beside the reading; the judging host reads every host's file once a day. What was not
read is red: a host that is down or whose timer was stopped can never count as a good day.
"""

from __future__ import annotations

import os
import subprocess
import uuid
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timedelta
from pathlib import Path

import yaml
from pydantic import TypeAdapter, ValidationError

from omnimarket.nodes.node_lab_alarm_deliver_effect.protocols import (
    ProtocolAlarmChannel,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.disk_alarm import CATEGORY
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.inode_alarm import (
    ACTOR,
    CONTRACT,
    STAMP_FORMAT,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_disk_day import (
    ModelDiskDay,
    ModelDiskDayRules,
    ModelDiskDays,
    ModelDiskDayVerdict,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelDayVerdictSettings,
    ModelLabDiskWatermarkReading,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ProtocolReadingAppender,
)

_DAY = "%Y-%m-%d"
_VERDICTS = TypeAdapter(dict[str, bool])
ReadDays = Callable[[str], ModelDiskDays | None]


def load_rules() -> ModelDiskDayRules:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    return ModelDiskDayRules(**document["disk_day"])


def day_file(reading_file: Path) -> Path:
    return reading_file.with_name(f"{reading_file.name}.days.json")


def parse_days(text: str) -> ModelDiskDays | None:
    """The content of one host's file, or None when the text is no such file."""
    try:
        return ModelDiskDays.model_validate_json(text)
    except ValidationError:
        return None


def note_day(
    path: Path,
    now: datetime,
    reading: ModelLabDiskWatermarkReading,
    dead_units: Iterable[str],
    runs: Mapping[str, tuple[str, str]],
    rules: ModelDiskDayRules,
) -> ModelDiskDay:
    """Add one reading to its day. ``runs`` is each cleanup unit's last run, counted once under its InvocationID."""
    kept = _days_of(path) or ModelDiskDays()
    today = now.strftime(_DAY)
    before = kept.days.get(today, ModelDiskDay())
    new = {
        unit: result
        for unit, (invocation, result) in runs.items()
        if kept.seen is not None and kept.seen.get(unit) != invocation
    }
    after = ModelDiskDay(
        readings=before.readings + 1,
        worst={
            v.path: max(v.used_percent, before.worst.get(v.path, 0.0))
            for v in reading.volumes
        },
        past_mark=_union(
            before.past_mark, (v.path for v in reading.volumes if v.level == "page")
        ),
        dead_units=_union(before.dead_units, dead_units),
        good_units=_union(
            before.good_units, (u for u, r in new.items() if r == "success")
        ),
        failed_units=_union(
            before.failed_units, (u for u, r in new.items() if r != "success")
        ),
    )
    days = {**kept.days, today: after}
    file = ModelDiskDays(
        days={day: days[day] for day in sorted(days)[-rules.keep_days :]},
        seen={**(kept.seen or {}), **{unit: run[0] for unit, run in runs.items()}},
    )
    _write(path, file.model_dump_json())
    return after


def judge(
    day: str,
    hosts: Mapping[str, ModelDiskDay | None],
    rules: ModelDiskDayRules,
    earlier: Mapping[str, bool],
) -> ModelDiskDayVerdict:
    """The verdict on ``day``. ``earlier`` holds the greens and reds of the days before it."""
    reasons: list[str] = []
    for host, noted in sorted(hosts.items()):
        if noted is None:
            reasons.append(f"{host} was not read")
            continue
        if noted.readings < rules.min_readings:
            reasons.append(
                f"{host} has {noted.readings} readings, needs {rules.min_readings}"
            )
        reasons.extend(
            f"{path} on {host} was past its mark, {noted.worst.get(path, 0.0):.0f}% used"
            for path in noted.past_mark
        )
        without = set(noted.failed_units) - set(noted.good_units)
        reasons.extend(
            f"{unit} on {host} had no good run"
            for unit in sorted(without | set(noted.dead_units))
        )
    count = 0
    if not reasons:
        count, at = 1, datetime.strptime(day, _DAY) - timedelta(days=1)
        while earlier.get(at.strftime(_DAY)):
            count, at = count + 1, at - timedelta(days=1)
    return ModelDiskDayVerdict(
        day=day,
        reasons=tuple(reasons),
        days_green=count,
        week_green=count >= rules.week_days,
    )


def verdict_row(
    verdict: ModelDiskDayVerdict, lane: str, ticket: str, stamp: str
) -> str:
    colour = "green" if verdict.green else "red"
    week = "green" if verdict.week_green else "red"
    return (
        f"{stamp} | STATUS | lane={lane} | ticket={ticket} | disk-day={verdict.day} | verdict={colour}"
        f" | days-green={verdict.days_green} | week={week} | actor={ACTOR}"
        f" | {'; '.join(verdict.reasons) or 'no volume past its mark, every host read, every upkeep unit ran well'}"
    )


def read_host_days(
    settings: ModelDayVerdictSettings, own_host: str, reading_file: Path, home: Path
) -> ReadDays:
    """Reads a host's day file: this host's directly, another's through the declared command."""
    own = day_file(reading_file)

    def read(host: str) -> ModelDiskDays | None:
        if host == own_host:
            return _days_of(own)
        # Every host keeps its reading under the same folder of its home, in a file named after itself.
        file = f"{own.parent.relative_to(home)}/{own.name.replace(own_host, host, 1)}"
        argv = [part.format(host=host, file=file) for part in settings.read_command]
        try:
            done = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                check=False,
                timeout=settings.timeout_seconds,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        return parse_days(done.stdout) if done.returncode == 0 else None

    return read


def run_day_verdict(
    settings: ModelDayVerdictSettings,
    lane: str,
    rules: ModelDiskDayRules,
    *,
    now: datetime,
    read: ReadDays,
    state_file: Path,
    appender: ProtocolReadingAppender | None,
    channel: ProtocolAlarmChannel | None,
) -> ModelDiskDayVerdict | None:
    """Judge yesterday once. A row that was not appended leaves the day unjudged, so the next run tries again."""
    if now.hour * 60 + now.minute < rules.settle_minutes:
        return None
    day = (now - timedelta(days=1)).strftime(_DAY)
    verdicts = _verdicts_of(state_file)
    if day in verdicts or appender is None:
        return None
    noted = {host: read(host) for host in settings.hosts}
    verdict = judge(
        day,
        {host: file.days.get(day) if file else None for host, file in noted.items()},
        rules,
        verdicts,
    )
    row = verdict_row(verdict, lane, settings.ticket, now.strftime(STAMP_FORMAT))
    if not appender.append(row + "\n", str(uuid.uuid4())).ok:
        return verdict
    kept = sorted({**verdicts, day: verdict.green}.items())[-rules.keep_days :]
    _write(state_file, _VERDICTS.dump_json(dict(kept)).decode())
    if channel is not None and (
        not verdict.green or verdict.days_green == rules.week_days
    ):
        channel.send(category=CATEGORY, text=_post(verdict, rules))
    return verdict


def _post(verdict: ModelDiskDayVerdict, rules: ModelDiskDayRules) -> str:
    if verdict.green:
        return (
            f":white_check_mark: Lab disks: {verdict.days_green} days in a row with no volume past its mark, "
            f"up to {verdict.day}."
        )
    return (
        f":red_circle: Lab disks on {verdict.day}: {'; '.join(verdict.reasons)}. "
        f"The count to {rules.week_days} good days starts again."
    )


def _union(kept: Iterable[str], more: Iterable[str]) -> tuple[str, ...]:
    return tuple(sorted({*kept, *more}))


def _days_of(path: Path) -> ModelDiskDays | None:
    try:
        return parse_days(path.read_text(encoding="utf-8"))
    except OSError:
        return None


def _verdicts_of(path: Path) -> dict[str, bool]:
    try:
        return _VERDICTS.validate_json(path.read_bytes())
    except (OSError, ValidationError):
        return {}


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(text + "\n", encoding="utf-8")
    os.replace(temporary, path)


__all__ = [
    "day_file",
    "judge",
    "load_rules",
    "note_day",
    "parse_days",
    "read_host_days",
    "run_day_verdict",
    "verdict_row",
]
