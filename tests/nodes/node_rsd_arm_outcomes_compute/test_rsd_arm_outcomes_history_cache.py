# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The daily read keeps its closed days on the host and asks the store only for the days after them (OMN-28005).

On 2026-12-23 every run read 923,464 rows over the bus, six to ten minutes against the unit's 600 s, and two runs ended on it.
The store is faked: it prints the rows from the ``--since`` it is asked for and records each ask.
"""

from __future__ import annotations

import gzip
import io
import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_rsd_arm_outcomes_compute import (
    runtime_rsd_arm_outcomes as runtime,
)
from omnimarket.nodes.node_rsd_arm_outcomes_compute import (
    runtime_rsd_arm_outcomes_tick as tick,
)
from omnimarket.nodes.node_rsd_arm_outcomes_compute.adapters.history_cache import (
    history_dir,
)
from omnimarket.nodes.node_rsd_arm_outcomes_compute.adapters.readers import (
    load_rsd_arm_outcomes_config,
)

pytestmark = pytest.mark.unit

CONFIG = load_rsd_arm_outcomes_config(runtime.CONTRACT_PATH)
FLOOR = CONFIG.history_min_rows_per_day
SETTLE = CONFIG.history_cache_settle_days
SINCE = datetime(2026, 12, 1, 23, 26, 0, tzinfo=UTC)
_STAMP = "%Y-%m-%dT%H:%M:%SZ"


def _day(day: int, count: int) -> list[str]:
    start = datetime(2026, 12, day, tzinfo=UTC)
    rows = [
        f"{start + timedelta(seconds=n):{_STAMP}} | STATUS | lane=lane-{day}-{n} | green"
        for n in range(count - 1)
    ]
    rows.append(
        f"{start + timedelta(hours=20):{_STAMP}} | CLAIM | lane=work-{day} | principal=p | ticket=OMN-{30000 + day}"
        f" | actor=claude:sonnet:lane | model=m | arm=control | repo=omnimarket | worktree=none"
        f" | est ~1 lane-hours; displaces nothing; (OMN-{30000 + day}) | work"
    )
    return rows


def _partial_first_day() -> list[str]:
    return [
        f"{SINCE + timedelta(minutes=n):{_STAMP}} | STATUS | lane=first-{n} | green"
        for n in range(3)
    ]


class _Store:
    """The bus-fed store, faked: every row it holds from the asked ``--since`` to the asked ``--until``, inclusive.

    A read that starts at ``fails_from`` times out, as the loader answers it."""

    def __init__(self, rows: Sequence[str], fails_from: str | None = None) -> None:
        self.rows = list(rows)
        self.fails_from = fails_from
        self.asked: list[tuple[str, str | None]] = []

    def __call__(self, argv: Sequence[str]) -> int:
        words = list(argv)
        since = words[words.index("--since") + 1]
        until = words[words.index("--until") + 1] if "--until" in words else None
        self.asked.append((since, until))
        if since == self.fails_from:
            return 69
        print(
            "\n".join(
                row
                for row in self.rows
                if row[:20] >= since and (until is None or row[:20] <= until)
            )
        )
        return 0


def _report(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    store: _Store,
    now: str,
    cache: Path | None,
) -> tuple[int, list[str]]:
    monkeypatch.setattr(runtime, "rows_loader_main", store)
    argv = ["--ledger-since", f"{SINCE:{_STAMP}}", "--now", now]
    if cache is not None:
        argv += ["--history-cache", str(cache)]
    code = runtime.main(argv)
    return code, capsys.readouterr().out.splitlines()


def _kept(cache: Path) -> list[str]:
    return sorted(p.name for p in history_dir(cache, SINCE).iterdir())


def _history(last_day: int) -> list[str]:
    return [
        *_partial_first_day(),
        *(line for day in range(2, last_day + 1) for line in _day(day, FLOOR)),
    ]


def test_history_cache_the_first_read_keeps_each_closed_day_and_no_open_one(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    store = _Store(_history(6))
    code, _ = _report(monkeypatch, capsys, store, "2026-12-06T12:00:00Z", tmp_path)
    assert code == 0
    assert store.asked == [
        (f"{SINCE:{_STAMP}}", "2026-12-03T23:59:59Z"),
        ("2026-12-04T00:00:00Z", None),
    ]
    last_closed = datetime(2026, 12, 6, tzinfo=UTC) - timedelta(days=SETTLE + 1)
    days = (last_closed.date() - SINCE.date()).days + 1
    assert _kept(tmp_path) == [
        f"{SINCE.date() + timedelta(days=n)}.rows.gz" for n in range(days)
    ]


def test_history_cache_the_next_read_asks_the_store_only_after_the_kept_days(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _report(monkeypatch, capsys, _Store(_history(6)), "2026-12-06T12:00:00Z", tmp_path)
    store = _Store(_history(7))
    code, _ = _report(monkeypatch, capsys, store, "2026-12-07T12:00:00Z", tmp_path)
    assert code == 0
    assert store.asked == [
        ("2026-12-04T00:00:00Z", "2026-12-04T23:59:59Z"),
        ("2026-12-05T00:00:00Z", None),
    ]
    assert "2026-12-04.rows.gz" in _kept(tmp_path)


def test_history_cache_the_report_over_kept_and_fresh_rows_is_the_whole_read(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _report(monkeypatch, capsys, _Store(_history(6)), "2026-12-06T12:00:00Z", tmp_path)
    cached_code, cached = _report(
        monkeypatch, capsys, _Store(_history(7)), "2026-12-07T12:00:00Z", tmp_path
    )
    whole_code, whole = _report(
        monkeypatch, capsys, _Store(_history(7)), "2026-12-07T12:00:00Z", None
    )
    assert (cached_code, whole_code) == (0, 0)
    assert "closed days kept on this host" in cached[0]
    assert cached[1:] == whole[1:]
    assert any(line.startswith("arm=baseline") for line in whole)


def test_history_cache_a_day_below_the_floor_is_not_kept_and_is_read_again(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    rows = [
        *_partial_first_day(),
        *_day(2, FLOOR),
        *_day(3, 3),
        *_day(4, FLOOR),
        *_day(5, FLOOR),
    ]
    code, out = _report(
        monkeypatch, capsys, _Store(rows), "2026-12-06T12:00:00Z", tmp_path
    )
    assert (code, out) == (2, [])
    assert "2026-12-03.rows.gz" not in _kept(tmp_path)
    store = _Store(rows)
    _report(monkeypatch, capsys, store, "2026-12-06T13:00:00Z", tmp_path)
    assert store.asked == [
        ("2026-12-03T00:00:00Z", "2026-12-03T23:59:59Z"),
        ("2026-12-04T00:00:00Z", None),
    ]


def test_history_cache_a_read_from_another_start_uses_none_of_the_kept_days(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _report(monkeypatch, capsys, _Store(_history(6)), "2026-12-06T12:00:00Z", tmp_path)
    other = history_dir(tmp_path, SINCE - timedelta(days=1))
    assert not other.exists()
    kept = gzip.decompress(
        (history_dir(tmp_path, SINCE) / "2026-12-02.rows.gz").read_bytes()
    ).decode()
    assert kept.splitlines() == _day(2, FLOOR)


def test_history_cache_the_daily_tick_keeps_the_days_in_its_state_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asked: list[list[str]] = []

    def report(argv: Sequence[str]) -> int:
        asked.append(list(argv))
        return 2

    monkeypatch.setattr(tick, "run_report", report)
    tick.main(
        ["--omni-home", str(tmp_path / "omni"), "--state-dir", str(tmp_path / "state")],
        stdout=io.StringIO(),
    )
    (argv,) = asked
    assert argv[argv.index("--history-cache") + 1] == str(
        tmp_path / "state" / "history-cache"
    )
    assert (
        json.loads((tmp_path / "state" / tick.EVIDENCE_FILE).read_text())["exit_code"]
        == 2
    )


def test_history_cache_a_part_that_times_out_keeps_the_parts_before_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    load = runtime.load_rsd_arm_outcomes_config
    monkeypatch.setattr(
        runtime,
        "load_rsd_arm_outcomes_config",
        lambda path: load(path).model_copy(update={"history_cache_part_days": 1}),
    )
    store = _Store(_history(6), fails_from="2026-12-03T00:00:00Z")
    code, out = _report(monkeypatch, capsys, store, "2026-12-06T12:00:00Z", tmp_path)
    assert (code, out) == (2, [])
    assert [since for since, _ in store.asked] == [
        f"{SINCE:{_STAMP}}",
        "2026-12-02T00:00:00Z",
        "2026-12-03T00:00:00Z",
    ]
    assert _kept(tmp_path) == ["2026-12-01.rows.gz", "2026-12-02.rows.gz"]
    store = _Store(_history(6))
    code, _ = _report(monkeypatch, capsys, store, "2026-12-06T12:00:00Z", tmp_path)
    assert code == 0
    assert store.asked[0] == ("2026-12-03T00:00:00Z", "2026-12-03T23:59:59Z")
