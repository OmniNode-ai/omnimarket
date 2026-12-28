# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A cleanup unit that is dead is named, in each of four ways (OMN-26097).

On a lab host a hand-placed drop-in (90-hold-31d9.conf, ConditionPathExists on a path that
never exists) kept onex-worktree-triage from running for 21 days, and four other cleaners
failed unseen: a missing ExecStart --project path, a unit that failed every run, a unit
activating for days. Root read 89 percent and nothing paged. The check reads `systemctl show`
and `systemctl cat` output only and changes nothing.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.cleanup_unit_liveness import (
    ACTIVATING_TOO_LONG,
    EXECSTART_PATH_MISSING,
    FAILED_LAST_3,
    STALE_CONDITION_DROPIN,
    check_cleanup_units,
    classify_unit,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 15, 12, 0, 0, tzinfo=UTC)
GONE = "/x/omni_worktrees/OMN-26109/omnimarket"
HOLD_PATH = "/etc/systemd/system/onex-worktree-triage.service.d/90-hold-31d9.conf"


def _stamp(when: datetime) -> str:
    return when.strftime("%a %Y-%m-%d %H:%M:%S UTC")


def _show(**over: str) -> dict[str, str]:
    base = {
        "ActiveState": "inactive",
        "Result": "success",
        "TimeoutStartUSec": "1min 30s",
        "StateChangeTimestamp": _stamp(NOW - timedelta(hours=1)),
        "ExecStart": (
            "{ path=/usr/bin/uv ; argv[]=/usr/bin/uv run --project /x/ok onex-thing ; "
            "ignore_errors=no ; pid=0 ; code=(null) ; status=0/0 }"
        ),
    }
    return {**base, **over}


def _cat(
    path: str = HOLD_PATH, body: str = "ConditionPathExists=/run/onex-hold-31d9-never"
) -> str:
    return (
        "# /etc/systemd/system/onex-worktree-triage.service\n[Service]\nExecStart=/usr/bin/uv\n\n"
        f"# {path}\n[Unit]\n{body}\n"
    )


def _classify(
    name: str,
    show: dict[str, str],
    cat: str = "# /etc/systemd/system/x.service\n[Service]\nExecStart=/usr/bin/uv\n",
    *,
    mtime: float | None = None,
    results: Sequence[str] = ("success",),
) -> tuple[str, ...]:
    return classify_unit(
        name,
        show,
        cat,
        now=NOW,
        exists=lambda path: path != GONE,
        mtime=lambda _path: mtime,
        recent_results=results,
    )


def test_a_condition_drop_in_older_than_48h_is_dead() -> None:
    old = datetime(2026, 11, 24, tzinfo=UTC).timestamp()
    got = _classify("onex-worktree-triage.service", _show(), _cat(), mtime=old)
    assert got == (STALE_CONDITION_DROPIN,)


def test_a_fresh_condition_drop_in_and_an_old_non_condition_drop_in_are_not() -> None:
    fresh = (NOW - timedelta(hours=1)).timestamp()
    old = datetime(2026, 11, 24, tzinfo=UTC).timestamp()
    assert _classify("a.service", _show(), _cat(), mtime=fresh) == ()
    assert _classify("a.service", _show(), _cat(body="Nice=5"), mtime=old) == ()


def test_a_missing_execstart_project_path_is_dead() -> None:
    show = _show(
        ExecStart=(
            "{ path=/usr/bin/uv ; argv[]=/usr/bin/uv run --project "
            + GONE
            + " onex-x ; "
            "ignore_errors=no ; status=0/0 }"
        )
    )
    assert _classify("onex-host-retention-uv-cache.service", show) == (
        EXECSTART_PATH_MISSING,
    )


def test_a_missing_execstart_binary_is_dead() -> None:
    show = _show(
        ExecStart="{ path=" + GONE + " ; argv[]=" + GONE + " ; ignore_errors=no }"
    )
    assert _classify("a.service", show) == (EXECSTART_PATH_MISSING,)


def test_three_failed_runs_are_dead_and_a_recovered_unit_is_not() -> None:
    bad = ("success", "exit-code", "exit-code", "exit-code")
    assert _classify("onex-retention-cleanup.service", _show(), results=bad) == (
        FAILED_LAST_3,
    )
    assert (
        _classify("a.service", _show(), results=("exit-code", "exit-code", "success"))
        == ()
    )
    assert _classify("a.service", _show(), results=("exit-code", "exit-code")) == ()


def test_activating_past_the_timeout_is_dead_and_a_young_activation_is_not() -> None:
    long = _show(
        ActiveState="activating",
        TimeoutStartUSec="infinity",
        StateChangeTimestamp=_stamp(NOW - timedelta(days=3)),
    )
    young = _show(
        ActiveState="activating",
        TimeoutStartUSec="infinity",
        StateChangeTimestamp=_stamp(NOW - timedelta(minutes=10)),
    )
    assert _classify("onex-disk-gc.service", long) == (ACTIVATING_TOO_LONG,)
    assert _classify("onex-disk-gc.service", young) == ()
    finite = _show(
        ActiveState="activating",
        TimeoutStartUSec="1min 30s",
        StateChangeTimestamp=_stamp(NOW - timedelta(minutes=5)),
    )
    assert _classify("a.service", finite) == (ACTIVATING_TOO_LONG,)


def test_a_healthy_unit_is_not_dead() -> None:
    assert _classify("onex-retention-ok.service", _show()) == ()


def test_a_unit_dead_two_ways_names_both_in_fixed_order() -> None:
    show = _show(ExecStart="{ path=" + GONE + " ; argv[]=" + GONE + " }")
    got = _classify("a.service", show, results=("exit-code",) * 3)
    assert got == (EXECSTART_PATH_MISSING, FAILED_LAST_3)


class FakeSystemctl:
    """Answers `systemctl list-units|show|cat`; records every argv."""

    def __init__(self, units: dict[str, tuple[dict[str, str], str]]) -> None:
        self.units = units
        self.calls: list[list[str]] = []

    def run(self, argv: Sequence[str], **_: Any) -> subprocess.CompletedProcess[str]:
        argv = list(argv)
        self.calls.append(argv)
        if argv[1] == "list-unit-files":
            return subprocess.CompletedProcess(
                argv, 0, "".join(f"{n} enabled enabled\n" for n in self.units), ""
            )
        timer = {"UnitFileState": "enabled", "ActiveState": "active"}
        show, cat = self.units.get(argv[-1], (timer, ""))
        if argv[1] == "show":
            return subprocess.CompletedProcess(
                argv, 0, "".join(f"{k}={v}\n" for k, v in show.items()), ""
            )
        return subprocess.CompletedProcess(argv, 0, cat, "")


def test_the_tick_names_every_dead_unit_reads_only_and_keeps_history(
    tmp_path: Path,
) -> None:
    old = datetime(2026, 11, 24, tzinfo=UTC).timestamp()
    hold = tmp_path / "onex-worktree-triage.service.d" / "90-hold.conf"
    hold.parent.mkdir()
    hold.write_text("[Unit]\nConditionPathExists=/run/never\n")
    os.utime(hold, (old, old))
    fake = FakeSystemctl(
        {
            "onex-worktree-triage.service": (_show(), _cat(path=str(hold))),
            "onex-host-retention-uv-cache.service": (
                _show(
                    ExecStart="{ path=/usr/bin/uv ; argv[]=/usr/bin/uv --project "
                    + GONE
                    + " }"
                ),
                "# /etc/systemd/system/onex-host-retention-uv-cache.service\n",
            ),
            "onex-retention-cleanup.service": (
                _show(Result="exit-code", InvocationID="3"),
                "# /etc/systemd/system/onex-retention-cleanup.service\n",
            ),
            "onex-disk-gc.service": (
                _show(
                    ActiveState="activating",
                    TimeoutStartUSec="infinity",
                    StateChangeTimestamp=_stamp(NOW - timedelta(days=3)),
                ),
                "# /etc/systemd/system/onex-disk-gc.service\n",
            ),
            "onex-retention-ok.service": (_show(), "# /etc/systemd/system/x.service\n"),
        }
    )
    history = tmp_path / "history.json"
    history.write_text(
        json.dumps(
            {"onex-retention-cleanup.service": [["1", "exit-code"], ["2", "exit-code"]]}
        )
    )
    dead = check_cleanup_units(
        run=fake.run,
        now=NOW,
        exists=lambda path: path != GONE,
        history_path=history,
        record_history=True,
    )
    assert dict(dead) == {
        "onex-disk-gc.service": (ACTIVATING_TOO_LONG,),
        "onex-host-retention-uv-cache.service": (EXECSTART_PATH_MISSING,),
        "onex-retention-cleanup.service": (FAILED_LAST_3,),
        "onex-worktree-triage.service": (STALE_CONDITION_DROPIN,),
    }
    assert {call[1] for call in fake.calls} <= {"list-unit-files", "show", "cat"}
    assert json.loads(history.read_text())["onex-retention-cleanup.service"][2:] == [
        ["3", "exit-code"]
    ]


@pytest.fixture
def host_in_us_eastern(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """systemctl prints a unit's timestamps in the host's own zone (OMN-28162)."""
    monkeypatch.setenv("TZ", "EST5EDT,M3.2.0,M11.1.0")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.parametrize(
    ("minutes_ago", "expected"), [(1, ()), (60, (ACTIVATING_TOO_LONG,))]
)
def test_cleanup_unit_local_time_activation_is_aged_in_the_host_zone(
    host_in_us_eastern: None, minutes_ago: int, expected: tuple[str, ...]
) -> None:
    started = (NOW - timedelta(minutes=minutes_ago)).astimezone()
    show = _show(
        ActiveState="activating",
        TimeoutStartUSec="10min",
        StateChangeTimestamp=started.strftime("%a %Y-%m-%d %H:%M:%S %Z"),
    )
    assert _classify("onex-disk-watermark.service", show) == expected


@pytest.mark.parametrize("quote", ['"', "'"])
def test_cleanup_unit_quoted_project_path_is_checked_without_its_quotes(
    quote: str,
) -> None:
    exec_start = (
        "{{ path=/usr/bin/uv ; argv[]=/bin/bash -c exec uv run --project {q}{path}{q} "
        "python -m onex ; ignore_errors=no ; status=0/0 }}"
    )
    seen: list[str] = []

    def exists(path: str) -> bool:
        seen.append(path)
        return path != GONE

    for path, expected in (("/x/ok", ()), (GONE, (EXECSTART_PATH_MISSING,))):
        reasons = classify_unit(
            "onex-retention-cleanup.service",
            _show(ExecStart=exec_start.format(q=quote, path=path)),
            "# /etc/systemd/system/x.service\n[Service]\nExecStart=/usr/bin/uv\n",
            now=NOW,
            exists=exists,
            mtime=lambda _: None,
            recent_results=("success",),
        )
        assert reasons == expected
    assert seen == ["/usr/bin/uv", "/x/ok", "/usr/bin/uv", GONE]
