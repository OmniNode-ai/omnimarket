# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hourly version report run through its own tick, for the first naming checks (OMN-28682).

Stand-ins replace only the reading of ledger rows, the clock and the append of the row. The watcher state is a file
under the registry root, read by the report's own reader. The fixture ledgers hold a few rows, so the floor of rows a
read day must hold is set to none.

The ledger rows are invented. Instants are given as seconds before ``MERGED_AT``.
"""

from __future__ import annotations

import io
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.rsd_versions_row import newest_rsd_versions_lines
from omnimarket.nodes.node_rsd_arm_outcomes_compute import (
    runtime_rsd_arm_outcomes as runtime,
)
from omnimarket.nodes.node_rsd_arm_outcomes_compute import (
    runtime_rsd_arm_outcomes_tick as tick,
)

NOW = datetime(2026, 12, 28, 12, 0, 0, tzinfo=UTC)
MERGED_AT = datetime(2026, 12, 25, 12, 0, 0, tzinfo=UTC)
STAMP = "%Y-%m-%dT%H:%M:%SZ"
OWNERLESS = "merged_without_owner"


def stamp(at: datetime) -> str:
    return at.strftime(STAMP)


def before(seconds: float) -> datetime:
    return MERGED_AT - timedelta(seconds=seconds)


@dataclass
class Job:
    """One lane's rows. ``claim_pr``, ``end_pr`` and ``handoffs`` hold the pr= cells as they stand on the rows."""

    lane: str
    claimed: datetime
    version: str = ""
    ticket: str = ""
    claim_pr: str = ""
    ended: datetime | None = None
    end_pr: str = ""
    end_version: str = ""
    check: str = "NOT-READY"
    handoffs: Sequence[tuple[datetime, str]] = ()
    claim_extra: Sequence[str] = ()
    end_extra: Sequence[str] = ()

    def rows(self) -> list[str]:
        ticket = self.ticket or f"OMN-{30000 + sum(map(ord, self.lane))}"
        claim = [
            stamp(self.claimed),
            "CLAIM",
            f"lane={self.lane}",
            f"ticket={ticket}",
        ]
        if self.version:
            claim.append(f"rsd={self.version}")
        if self.claim_pr:
            claim.append(f"pr={self.claim_pr}")
        out = [" | ".join((*claim, *self.claim_extra, "work"))]
        for at, pr in self.handoffs:
            out.append(
                " | ".join(
                    (
                        stamp(at),
                        "MSG",
                        f"from={self.lane}",
                        "to=landing-controller",
                        f"ticket={ticket}",
                        f"pr={pr}",
                        "needs=land",
                    )
                )
            )
        if self.ended is not None:
            end = [
                stamp(self.ended),
                "TERMINAL",
                f"lane={self.lane}",
                f"ticket={ticket}",
                f"rsd-check={self.check}",
            ]
            if self.end_version:
                end.append(f"rsd={self.end_version}")
            if self.end_pr:
                end.append(f"pr={self.end_pr}")
            out.append(" | ".join((*end, *self.end_extra, "done")))
        return out


@dataclass
class Pr:
    """One pull request as the watcher state holds it. ``merged`` None is an open one."""

    number: int
    merged: datetime | None = MERGED_AT
    repo: str = "OmniNode-ai/omnimarket"
    in_merges: bool = True
    in_prs: bool = False
    ticket: str = ""

    def record(self) -> dict[str, Any]:
        return {
            "repo": self.repo,
            "number": self.number,
            "title": f"fix({self.ticket or f'OMN-{40000 + self.number}'}): a change",
            "merged_at": None if self.merged is None else stamp(self.merged),
        }


def watcher_state(prs: Sequence[Pr]) -> dict[str, Any]:
    state: dict[str, Any] = {"last_tick": stamp(NOW), "merges": {}, "prs": {}}
    for pr in prs:
        key = f"{pr.repo}#{pr.number}"
        if pr.merged is not None and pr.in_merges:
            state["merges"][key] = pr.record()
        if pr.merged is None or pr.in_prs:
            facts = {**pr.record(), "state": "OPEN" if pr.merged is None else "MERGED"}
            state["prs"][key] = {"facts": facts}
    return state


@dataclass
class Run:
    """What one tick left: the written report, what it printed and the row it appended."""

    code: int
    printed: str
    report: str
    rows: list[str] = field(default_factory=list)

    def line(self, start: str) -> str:
        (found,) = [x for x in self.report.splitlines() if x.startswith(start)]
        return found

    def figure(self, version: str, name: str) -> str:
        found = re.search(rf" {name}=(\S+)", self.line(f"rsd={version} "))
        assert found is not None, f"no {name} on the line of version {version}"
        return found[1]

    def merged(self) -> dict[str, str]:
        return {v: self.figure(v, "merged_prs") for v in ("control", "1.1", "2")}

    @property
    def verdict(self) -> str:
        found = re.search(r"verdict=(\S+)", self.line("rsd versions verdict"))
        assert found is not None
        return found[1]

    @property
    def ownerless(self) -> str:
        """The count of merged changes without an owner: once in the report, on the verdict line."""
        found = re.findall(rf"{OWNERLESS}=([^\s;|]+)", self.report)
        assert len(found) == 1, f"{OWNERLESS}= stands {len(found)} times in the report"
        assert f"{OWNERLESS}=" in self.line("rsd versions verdict")
        return str(found[0])

    def standup(self) -> list[str]:
        """The appended row as the standup reads it back."""
        (row,) = self.rows
        return newest_rsd_versions_lines(f"{row} | req=x", datetime.now(UTC), 26.0)


class _Frozen(datetime):
    @classmethod
    def now(cls, tz: tzinfo | None = None) -> _Frozen:
        return cls.fromtimestamp(NOW.timestamp(), tz)


def run_tick(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    jobs: Sequence[Job],
    prs: Sequence[Pr] | None,
    *,
    append_status: str = "accepted",
) -> Run:
    """One pass of the tick's own ``main``. ``prs`` None means no watcher state file."""
    lines = sorted((row for job in jobs for row in job.rows()), key=lambda r: r[:20])
    appended: list[str] = []

    def loader(argv: Sequence[str]) -> int:
        args = list(argv)
        since = args[args.index("--since") + 1] if "--since" in args else ""
        until = args[args.index("--until") + 1] if "--until" in args else "9"
        for row in lines:
            if since <= row[:20] <= until:
                print(row)
        return 0

    class Appender:
        def __init__(self, *_args: object) -> None:
            pass

        def append(self, row: str, _request_id: str) -> Any:
            appended.append(row)
            return type("R", (), {"status": append_status, "message": "stand-in"})()

    load = runtime.load_rsd_arm_outcomes_config
    monkeypatch.setattr(runtime, "rows_loader_main", loader)
    monkeypatch.setattr(
        runtime,
        "load_rsd_arm_outcomes_config",
        lambda path: load(path).model_copy(update={"history_min_rows_per_day": 0}),
    )
    monkeypatch.setattr(runtime, "datetime", _Frozen)
    monkeypatch.setattr(tick, "CommandLedgerAppender", Appender)

    home = tmp_path / "omni"
    block = tick._scheduled_report()
    if prs is not None:
        watcher = home / block.watcher_state_relpath
        watcher.parent.mkdir(parents=True, exist_ok=True)
        watcher.write_text(json.dumps(watcher_state(prs)), encoding="utf-8")
    out = io.StringIO()
    code = tick.main(
        ["--omni-home", str(home), "--state-dir", str(tmp_path / "state")],
        stdout=out,
        environ={
            "ONEX_LEDGER_BUS_APPEND_COMMAND": "append-stand-in",
            "ONEX_HOST_NAME": "host-a",
        },
    )
    report = home / block.report_relpath
    return Run(
        code=code,
        printed=out.getvalue(),
        report=report.read_text(encoding="utf-8") if report.is_file() else "",
        rows=appended,
    )
