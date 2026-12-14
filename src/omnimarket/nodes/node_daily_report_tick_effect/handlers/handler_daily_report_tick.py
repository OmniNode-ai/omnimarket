# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One daily better-than-yesterday report tick (OMN-27562).

Writes ``better-than-yesterday-<UTC date>.md`` under ``<registry_root>/.claude_scratch/reports`` on every tick, so a
day has its report even when the host was down for part of it, and writes any of the previous ``backfill_days``
reports that is missing. The readings are the ones a unit can take with no model: merges per repository from the
canonical clones' git history, yesterday against today. A section that needs a reader this unit does not have says so.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from omnimarket.nodes.node_daily_report_tick_effect.models.model_daily_report_tick import (
    ModelDailyReportTickRequest,
    ModelDailyReportTickResult,
)

NOT_READ = "not read by this unit"
UNREAD = "unread"
_PR_SUBJECT = re.compile(r"\(#\d+\)$")
_NOW_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

MergeReader = Callable[[Path, str, str], list[str]]


def report_name(day: date) -> str:
    return f"better-than-yesterday-{day.isoformat()}.md"


def read_merge_subjects(repo: Path, since: str, until: str) -> list[str]:
    argv = [
        "git",
        "-C",
        str(repo),
        "log",
        "origin/dev",
        "origin/main",
        f"--since={since}",
        f"--until={until}",
        "--format=%s",
    ]
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)
    if proc.returncode != 0:
        raise OSError(f"git log failed in {repo.name}: {proc.stderr.strip()}")
    return [line for line in proc.stdout.splitlines() if line.strip()]


def write_atomic(target: Path, text: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class HandlerDailyReportTick:
    def __init__(self, read_merges: MergeReader | None = None) -> None:
        self._read_merges = read_merges or read_merge_subjects

    def handle(
        self, request: ModelDailyReportTickRequest
    ) -> ModelDailyReportTickResult:
        root = Path(request.registry_root)
        if not root.is_dir():
            return ModelDailyReportTickResult(
                status="failure",
                state="REFUSED",
                exit_code=2,
                error_message=f"registry_root is not a directory: {root}",
            )
        try:
            today = (
                datetime.strptime(request.now, _NOW_FORMAT).replace(tzinfo=UTC)
                if request.now
                else datetime.now(UTC)
            ).date()
        except ValueError as exc:
            return ModelDailyReportTickResult(
                status="failure",
                state="REFUSED",
                exit_code=2,
                error_message=f"bad now: {exc}",
            )
        reports = (
            Path(request.reports_dir)
            if request.reports_dir
            else root / ".claude_scratch" / "reports"
        )
        repos = sorted(child for child in root.iterdir() if (child / ".git").exists())
        counts: dict[date, dict[str, int | str]] = {}
        for offset in range(request.backfill_days + 2):
            day = today - timedelta(days=offset)
            counts[day] = self._count(repos, day)
        wanted = [today] + [
            today - timedelta(days=offset)
            for offset in range(1, request.backfill_days + 1)
            if not (reports / report_name(today - timedelta(days=offset))).exists()
        ]
        text = ""
        written: list[str] = []
        for day in wanted:
            body = render(day, counts[day], counts[day - timedelta(days=1)])
            if day == today:
                text = body
            if not request.dry_run:
                write_atomic(reports / report_name(day), body)
            written.append(report_name(day))
        return ModelDailyReportTickResult(
            state="OK",
            exit_code=0,
            date=today.isoformat(),
            written=written,
            log_line=f"daily-report: {today.isoformat()} wrote {len(written)} report(s): {', '.join(written)}",
            report_text=text,
        )

    def _count(self, repos: list[Path], day: date) -> dict[str, int | str]:
        since = f"{day.isoformat()}T00:00:00Z"
        until = f"{(day + timedelta(days=1)).isoformat()}T00:00:00Z"
        row: dict[str, int | str] = {}
        for repo in repos:
            try:
                subjects = self._read_merges(repo, since, until)
            except (OSError, subprocess.SubprocessError):
                row[repo.name] = UNREAD
                continue
            row[repo.name] = sum(1 for s in subjects if _PR_SUBJECT.search(s))
        return row


def render(
    day: date, today: dict[str, int | str], yesterday: dict[str, int | str]
) -> str:
    repos = sorted(set(today) | set(yesterday))
    better: list[str] = []
    worse: list[str] = []
    rows: list[str] = []
    for repo in repos:
        then, now = yesterday.get(repo, UNREAD), today.get(repo, UNREAD)
        rows.append(f"| {repo} | {then} | {now} |")
        if isinstance(then, int) and isinstance(now, int):
            if now > then:
                better.append(f"- {repo}: {then} merges yesterday, {now} today")
            elif now < then:
                worse.append(f"- {repo}: {then} merges yesterday, {now} today")
    prev = day - timedelta(days=1)
    table = "\n".join(
        [
            f"| repository | {prev.isoformat()} | {day.isoformat()} |",
            "| --- | --- | --- |",
            *rows,
        ]
    )
    return "\n".join(
        [
            f"# Better than yesterday: {day.isoformat()}",
            "",
            "## 1. Milestone",
            "",
            NOT_READ,
            "",
            "## 2. Better today",
            "",
            "\n".join(better) or NOT_READ,
            "",
            "## 3. Worse today",
            "",
            "\n".join(worse) or NOT_READ,
            "",
            "## 4. Still broken",
            "",
            NOT_READ,
            "",
            "## 5. Numbers today vs yesterday",
            "",
            table,
            "",
            "## 6. What should improve tomorrow",
            "",
            NOT_READ,
            "",
        ]
    )
