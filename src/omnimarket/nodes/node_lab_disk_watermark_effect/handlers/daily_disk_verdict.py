# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The daily disk verdict over every declared lab host's own reading file (OMN-28174).

A reading file is overwritten on every tick, so each tick carries a day record forward in a file beside it
(``next_day_record``): the volumes it saw past their page mark, the newest good run of each upkeep unit, and since
when the readings are unbroken. The verdict reads both files and is red when a volume passed its mark that day,
when a host was not read or not watched for the whole day, and when an upkeep unit had no good run. Every failure to
read is red: a host is good only when its own file says so.
"""

from __future__ import annotations

import json
import shlex
import subprocess
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta

from omnimarket.handlers.adapter_host_bash import run_bash
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_daily_disk_verdict import (
    ModelDailyDiskHostVerdict,
    ModelDailyDiskVerdict,
    ModelDailyDiskVerdictDeclaration,
    ModelDailyDiskVerdictRequest,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelLabDiskWatermarkReading,
    ModelVolumeReading,
    ModelWatermarkDayRecord,
    ModelWatermarkHost,
    ModelWatermarkPastMark,
    ModelWatermarkUpkeepRun,
)

_STAMP = "%Y-%m-%dT%H:%M:%SZ"

#: (the host's overlay row, whether it is this host) -> the texts of its reading file and of the day record beside it;
#: raises when either cannot be read.
ReadingReader = Callable[[ModelWatermarkHost, bool], tuple[str, str]]
DAY_SUFFIX = ".day.json"


def _at(stamp: str) -> datetime:
    return datetime.strptime(stamp, _STAMP).replace(tzinfo=UTC)


def next_day_record(
    host_name: str,
    previous_text: str,
    now: datetime,
    volumes: Sequence[ModelVolumeReading],
    upkeep: Sequence[tuple[str, datetime | None]],
    declared: ModelDailyDiskVerdictDeclaration,
) -> ModelWatermarkDayRecord:
    """The day record of this tick, carried forward from the previous reading file.

    A missing or unreadable previous record, or one older than the longest gap, starts the watch again.
    """
    stamp = now.strftime(_STAMP)
    since = stamp
    past: dict[str, str] = {}
    good: dict[str, str] = {}
    listed = {unit for unit, _ in upkeep}
    start = now - timedelta(hours=declared.window_hours)
    try:
        day = ModelWatermarkDayRecord.model_validate_json(previous_text)
        gap = now - _at(day.read_at)
        if timedelta(0) <= gap <= timedelta(minutes=declared.max_gap_minutes):
            since = day.watched_since
        past = {item.path: item.at for item in day.past_mark if _at(item.at) >= start}
        # A unit that is no longer listed stays for the day its good run covers, so it cannot vanish unseen.
        good = {
            item.unit: item.last_good_at
            for item in day.upkeep
            if item.unit in listed
            or (item.last_good_at and _at(item.last_good_at) >= start)
        }
    except ValueError:
        since, past, good = stamp, {}, {}
    past.update({volume.path: stamp for volume in volumes if volume.level == "page"})
    for unit, ended in upkeep:
        seen = ended.astimezone(UTC).strftime(_STAMP) if ended else ""
        good[unit] = max(good.get(unit, ""), seen)
    return ModelWatermarkDayRecord(
        host_name=host_name,
        read_at=stamp,
        watched_since=since,
        past_mark=tuple(
            ModelWatermarkPastMark(path=p, at=at) for p, at in sorted(past.items())
        ),
        upkeep=tuple(
            ModelWatermarkUpkeepRun(unit=u, last_good_at=at)
            for u, at in sorted(good.items())
        ),
    )


def _quoted(path: str) -> str:
    prefix = "$HOME/"
    if path.startswith(prefix):
        return '"$HOME"/' + shlex.quote(path[len(prefix) :])
    return shlex.quote(path)


def read_host_reading(
    row: ModelWatermarkHost, local: bool, *, timeout: float
) -> tuple[str, str]:
    """The host's reading file and day record: from this filesystem, or over ssh under the host's own home."""
    reading, day = _quoted(row.reading_file), _quoted(row.reading_file + DAY_SUFFIX)
    done = run_bash(
        None if local else row.name,
        f"cat -- {reading} && printf '\\0' && cat -- {day}\n",
        timeout=timeout,
        connect_timeout=int(timeout),
    )
    if done.returncode != 0:
        raise OSError(f"exit {done.returncode}: {done.stderr.strip()[:200]}")
    reading_text, _, day_text = done.stdout.partition("\0")
    return reading_text, day_text


class HandlerDailyDiskVerdict:
    """Judge every host of the watermark overlay; ``read_reading`` and ``now`` are injected so a test names its own."""

    def __init__(
        self,
        *,
        read_reading: ReadingReader | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.read_reading = read_reading
        self.now = now

    def handle(self, request: ModelDailyDiskVerdictRequest) -> ModelDailyDiskVerdict:
        declared, now = request.declared, self.now()
        hosts = tuple(
            self._host(row, row.name == request.local_host, declared, now)
            for row in request.hosts
        )
        return ModelDailyDiskVerdict(
            checked_at=now.strftime(_STAMP),
            green=all(host.read and not host.reasons for host in hosts),
            hosts=hosts,
        )

    def _host(
        self,
        row: ModelWatermarkHost,
        local: bool,
        declared: ModelDailyDiskVerdictDeclaration,
        now: datetime,
    ) -> ModelDailyDiskHostVerdict:
        def unread(why: str) -> ModelDailyDiskHostVerdict:
            return ModelDailyDiskHostVerdict(
                host_name=row.name, read=False, reasons=(f"not read: {why}",)
            )

        try:
            if self.read_reading is not None:
                text, day_text = self.read_reading(row, local)
            else:
                text, day_text = read_host_reading(
                    row, local, timeout=declared.read_timeout_seconds
                )
        except (OSError, subprocess.SubprocessError) as exc:
            return unread(f"{type(exc).__name__}: {exc}")
        try:
            reading = ModelLabDiskWatermarkReading.model_validate(json.loads(text))
            day = ModelWatermarkDayRecord.model_validate_json(day_text)
            ages = (now - _at(reading.read_at), now - _at(day.read_at))
            since = _at(day.watched_since)
            past = [(item.path, _at(item.at)) for item in day.past_mark]
            upkeep = [
                (item.unit, _at(item.last_good_at) if item.last_good_at else None)
                for item in day.upkeep
            ]
        except ValueError as exc:
            return unread(f"its reading file does not parse ({type(exc).__name__})")
        if {reading.host_name, day.host_name} != {row.name}:
            return unread(f"its files are of {reading.host_name} and {day.host_name}")
        missing = {v.path for v in row.volumes} - {v.path for v in reading.volumes}
        if missing:
            return unread(f"no reading of {', '.join(sorted(missing))}")
        limit = timedelta(minutes=declared.max_gap_minutes)
        if any(abs(age) > limit for age in ages):
            return unread(f"its newest reading is of {reading.read_at}")

        start = now - timedelta(hours=declared.window_hours)
        reasons: list[str] = []
        if since > start:
            reasons.append(
                f"not read for the whole day: readings are unbroken only since {day.watched_since}"
            )
        passed = {path for path, at in past if at >= start}
        passed.update(v.path for v in reading.volumes if v.level == "page")
        reasons.extend(f"{path} passed its mark" for path in sorted(passed))
        if not upkeep:
            reasons.append("no upkeep unit was read")
        reasons.extend(
            f"upkeep unit {unit} had no good run"
            for unit, at in upkeep
            if at is None or at < start
        )
        return ModelDailyDiskHostVerdict(
            host_name=row.name, read=True, reasons=tuple(reasons)
        )
