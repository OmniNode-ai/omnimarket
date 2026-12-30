# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The checks of ``judge_expected_hosts`` and the harness that runs one against any body (OMN-28247).

A check is data: hosts as ``(name, aliases)``, rows as ``(actor, seconds before NOW)``, and the findings written out by
hand. The harness builds the records, permutes hosts, aliases and rows, and compares types before values.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from tests.nodes.node_capture_silence_watch_effect.support import NOW

WINDOW = 86400
SILENCE = 14400
FRESH, SILENT, NO_EVENT = "FRESH", "SILENT", "NO_EVENT"
_MODELS = "omnimarket.nodes.node_capture_silence_watch_effect.models"


@dataclass(frozen=True)
class Check:
    cid: str
    what: str
    hosts: tuple[tuple[str, tuple[str, ...]], ...]
    rows: tuple[tuple[str, float], ...]
    # (host, state, age, expected, seconds before NOW of newest_at)
    out: tuple[tuple[str, str, float | None, bool, float | None], ...]


def _listed(name: str, state: str, seconds: float | None) -> Any:
    age = None if seconds is None else max(0.0, float(seconds))
    return (name, state, age, True, seconds)


def _other(name: str, state: str, seconds: float) -> Any:
    return (name, state, max(0.0, float(seconds)), False, seconds)


CHECKS = (
    Check(
        "C01",
        "a listed host 72 hours silent is kept",
        (("harbor-finch", ()),),
        (("harbor-finch", 259200),),
        (_listed("harbor-finch", SILENT, 259200),),
    ),
    Check(
        "C02",
        "age equal to the silence limit is fresh",
        (("harbor-finch", ()),),
        (("harbor-finch", SILENCE),),
        (_listed("harbor-finch", FRESH, SILENCE),),
    ),
    Check(
        "C03",
        "an unlisted name exactly at active_since gives no finding",
        (("harbor-finch", ()),),
        (("harbor-finch", 1), ("tally-wren", WINDOW)),
        (_listed("harbor-finch", FRESH, 1),),
    ),
    Check(
        "C04",
        "an event under an alias only counts for the host",
        (("harbor-finch", ("harbor-finch.local",)),),
        (("harbor-finch.local", 20000),),
        (_listed("harbor-finch", SILENT, 20000),),
    ),
    Check(
        "C05",
        "two aliases with competing times give the latest",
        (("harbor-finch", ("hf-one", "hf-two")),),
        (("hf-one", 20000), ("hf-two", 50)),
        (_listed("harbor-finch", FRESH, 50),),
    ),
    Check(
        "C06",
        "two aliases with events give one finding under the canonical name",
        (("harbor-finch", ("hf-one", "hf-two")),),
        (("hf-one", 30), ("hf-two", 30)),
        (_listed("harbor-finch", FRESH, 30),),
    ),
    Check(
        "C07",
        "a listed host without any event is no_event",
        (("harbor-finch", ("hf-one",)), ("quartz-heron", ())),
        (("quartz-heron", 5),),
        (
            _listed("harbor-finch", NO_EVENT, None),
            _listed("quartz-heron", FRESH, 5),
        ),
    ),
    Check(
        "C08",
        "an unlisted name older than the window gives no finding",
        (("harbor-finch", ()),),
        (("harbor-finch", 1), ("tally-wren", 100000)),
        (_listed("harbor-finch", FRESH, 1),),
    ),
    Check(
        "C09",
        "a future event has age 0.0 and keeps its time, listed and unlisted",
        (("harbor-finch", ()),),
        (("harbor-finch", -30), ("tally-wren", -90)),
        (_listed("harbor-finch", FRESH, -30), _other("tally-wren", FRESH, -90)),
    ),
    Check(
        "C10",
        "one name twice, both inside the window: the latest counts, listed, alias and unlisted",
        (("harbor-finch", ()), ("quartz-heron", ("qh-one",))),
        (
            ("harbor-finch", 100),
            ("harbor-finch", 20000),
            ("qh-one", 20000),
            ("qh-one", 200),
            ("tally-wren", 300),
            ("tally-wren", 30000),
        ),
        (
            _listed("harbor-finch", FRESH, 100),
            _listed("quartz-heron", FRESH, 200),
            _other("tally-wren", FRESH, 300),
        ),
    ),
    Check(
        "C11",
        "one unlisted name on both sides of the window: its latest decides",
        (("harbor-finch", ()),),
        (
            ("harbor-finch", 1),
            ("tally-wren", WINDOW + 500),
            ("tally-wren", 300),
            ("tally-wren", WINDOW),
        ),
        (_listed("harbor-finch", FRESH, 1), _other("tally-wren", FRESH, 300)),
    ),
    Check(
        "C12",
        "one microsecond over the silence limit is silent",
        (("harbor-finch", ()),),
        (("harbor-finch", SILENCE + 0.000001), ("tally-wren", SILENCE + 0.000001)),
        (
            _listed("harbor-finch", SILENT, SILENCE + 0.000001),
            _other("tally-wren", SILENT, SILENCE + 0.000001),
        ),
    ),
    Check(
        "C13",
        "one microsecond after active_since an unlisted name is judged",
        (("harbor-finch", ()),),
        (("harbor-finch", 1), ("tally-wren", WINDOW - 0.000001)),
        (
            _listed("harbor-finch", FRESH, 1),
            _other("tally-wren", SILENT, WINDOW - 0.000001),
        ),
    ),
    Check(
        "C14",
        "names that differ in case, a domain part or a trailing space are distinct",
        (("harbor-finch", ()),),
        (
            ("harbor-finch", 20000),
            ("Harbor-Finch", 10),
            ("harbor-finch.local", 20),
            ("harbor-finch ", 30),
        ),
        (
            _other("Harbor-Finch", FRESH, 10),
            _listed("harbor-finch", SILENT, 20000),
            _other("harbor-finch ", FRESH, 30),
            _other("harbor-finch.local", FRESH, 20),
        ),
    ),
    Check(
        "C15",
        "findings are sorted by exact text",
        (("abe-host", ()), ("Zed-host", ()), ("mid-host", ())),
        (("mid-host", 1), ("Zed-host", 1), ("abe-host", 1), ("Bo-host", 1)),
        (
            _other("Bo-host", FRESH, 1),
            _listed("Zed-host", FRESH, 1),
            _listed("abe-host", FRESH, 1),
            _listed("mid-host", FRESH, 1),
        ),
    ),
    Check(
        "C16",
        "an empty alias tuple and no row at all",
        (("quartz-heron", ()), ("harbor-finch", ())),
        (),
        (
            _listed("harbor-finch", NO_EVENT, None),
            _listed("quartz-heron", NO_EVENT, None),
        ),
    ),
    Check(
        "C17",
        "three aliases, only the third has an event",
        (("harbor-finch", ("hf-a", "hf-b", "hf-c")),),
        (("hf-c", 50),),
        (_listed("harbor-finch", FRESH, 50),),
    ),
    Check(
        "C18",
        "three aliases, the third is the newest of three",
        (("harbor-finch", ("hf-a", "hf-b", "hf-c")),),
        (("hf-a", 30000), ("hf-b", 20000), ("hf-c", 50)),
        (_listed("harbor-finch", FRESH, 50),),
    ),
    Check(
        "C19",
        "five aliases, the decisive one stands last",
        (("harbor-finch", ("hf-a", "hf-b", "hf-c", "hf-d", "hf-five")),),
        (
            ("hf-a", 30000),
            ("hf-b", 25000),
            ("hf-c", 20000),
            ("hf-d", 18000),
            ("hf-five", 50),
        ),
        (_listed("harbor-finch", FRESH, 50),),
    ),
    Check(
        "C20",
        "five aliases, the decisive one stands fourth",
        (("harbor-finch", ("hf-a", "hf-b", "hf-c", "hf-five", "hf-d")),),
        (
            ("hf-a", 30000),
            ("hf-b", 25000),
            ("hf-c", 20000),
            ("hf-d", 18000),
            ("hf-five", 50),
        ),
        (_listed("harbor-finch", FRESH, 50),),
    ),
)
BY_ID = {check.cid: check for check in CHECKS}


def _permutations(check: Check) -> Any:
    models = importlib.import_module(_MODELS)
    for hosts_step in (1, -1):
        for alias_step in (1, -1):
            for rows_step in (1, -1):
                expected = tuple(
                    models.ModelExpectedHost(name=name, aliases=aliases[::alias_step])
                    for name, aliases in check.hosts[::hosts_step]
                )
                observed = tuple(
                    models.ModelActorNewest(
                        actor=actor, newest_at=NOW - timedelta(seconds=seconds)
                    )
                    for actor, seconds in check.rows[::rows_step]
                )
                yield expected, observed


def run_check(check: Check, judge: Callable[..., Any]) -> None:
    cid = check.cid
    models = importlib.import_module(_MODELS)
    state_type = models.EnumCaptureWatchState
    states = (state_type.FRESH, state_type.SILENT, state_type.NO_EVENT)
    for expected, observed in _permutations(check):
        found = judge(expected, observed, NOW - timedelta(seconds=WINDOW), NOW, SILENCE)
        assert type(found) is tuple, f"{cid}: result type"
        for item in found:
            assert type(item) is models.ModelHostFinding, f"{cid}: record type"
            assert type(item.expected) is bool, f"{cid}: expected type"
            assert item.state in states, f"{cid}: state"
            assert isinstance(item.state, state_type), f"{cid}: state type"
            assert item.age_seconds is None or type(item.age_seconds) is float, (
                f"{cid}: age type"
            )
            assert item.newest_at is None or isinstance(item.newest_at, datetime), (
                f"{cid}: newest_at type"
            )
        seen = [(f.host, str(f.state), f.age_seconds, f.expected) for f in found]
        assert seen == [row[:4] for row in check.out], f"{cid}: findings {seen}"
        for item, row in zip(found, check.out, strict=True):
            if item.state is state_type.NO_EVENT:
                assert item.newest_at is None, f"{cid}: newest_at of no_event"
                assert item.age_seconds is None, f"{cid}: age of no_event"
                continue
            seconds = row[4]
            assert seconds is not None, f"{cid}: the check gives no source time"
            source = NOW - timedelta(seconds=seconds)
            assert item.newest_at == source, f"{cid}: newest_at"
