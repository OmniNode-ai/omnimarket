# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28708 -- a unit asked for in a full lab waits for its place, and is sent once.

``test_lab_unit_waits_for_a_place_*`` hold the waiting (AC1);
``test_lab_unit_wait_changes_nothing_else_*`` hold what stays as it was (AC2).
Every run goes through ``onex lab-work run`` with the real placement, on the
scripted pool and clock of :mod:`tests.unit.lab_work.waiting_pool`. The test
fixes the option ``--wait-seconds``, the stored setting's name and the exit
codes, and no name of the code that does the waiting.

The full pool: each host advertises one busy slot of one, at 1, 11 and 21
seconds; the first placement is at 22. A stored ceiling of 600 and a caller's 100
put the end of the wait at 122.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from tests.unit.lab_work.waiting_pool import (
    FIRST_PLACEMENT,
    FREE,
    FULL,
    SETTING,
    Outcome,
    Pool,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("lab_admit_limits")]

BUSY = "unit slots busy"
NOT_RUN_LINE = "lab-work: no pool host can take this unit; not running it anywhere"


@pytest.fixture
def pool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Pool:
    return Pool(monkeypatch, tmp_path)


def _full(pool: Pool, *hosts: str, until: float = 400.0) -> None:
    for host in hosts:
        pool.every(host, FULL, stop=until)


def _opening_full(pool: Pool, *hosts: str) -> None:
    for host in hosts:
        pool.opening(host, FULL)


def _added(waited: Outcome, plain: Outcome) -> list[str]:
    """What the waiting run wrote to stderr beyond the run that did not wait."""
    left = Counter(waited.result.stderr.splitlines()) - Counter(
        plain.result.stderr.splitlines()
    )
    return list(left.elements())


def _says_waited(lines: list[str], seconds: int) -> bool:
    number = re.compile(
        rf"(?<![\d.]){seconds}(\.\d+)?\s*(s\b|sec)|seconds?\W+{seconds}(?![\d])"
    )
    return any("wait" in line.lower() and number.search(line) for line in lines)


def _says_of(lines: list[str], host: str, reason: str) -> bool:
    return any(
        host in part and reason in part for line in lines for part in line.split(";")
    )


def _sent_once(pool: Pool, done: Outcome, host: str, since: float) -> None:
    assert [s.host for s in pool.sent] == [host], done.result.output
    assert since <= pool.sent[0].at < since + 10, done.result.output
    assert pool.sent[0].argv == ["uv", "run", "pytest"]
    assert done.code == 3, done.result.output
    assert "stand-in ran" in done.result.stdout
    pool.assert_judged_only_on_news()


def _gave_up(pool: Pool, done: Outcome, at: float) -> None:
    assert pool.sent == [], done.result.output
    assert done.code == 75, done.result.output
    assert at <= done.ended_at <= at + 1, done.result.output
    pool.assert_judged_only_on_news()


# -- AC1 ----------------------------------------------------------------------


def test_lab_unit_waits_for_a_place_and_takes_it_at_the_third_newer_reading(
    pool: Pool,
) -> None:
    _full(pool, "worker-b")
    _opening_full(pool, "worker-a")
    pool.says(31, "worker-a", **FULL)
    pool.says(41, "worker-a", **FULL)
    pool.says(51, "worker-a", **FREE)
    done = pool.run()
    _sent_once(pool, done, "worker-a", 51)


def test_lab_unit_waits_for_a_place_to_the_deadline_and_says_how_long(
    pool: Pool,
) -> None:
    _full(pool, "worker-b")
    _opening_full(pool, "worker-a")
    pool.every("worker-a", FULL, start=31, stop=101)
    pool.every("worker-a", {"mem_available_bytes": 1024}, start=111)
    plain = pool.run(wait=None)
    done = pool.run()
    _gave_up(pool, done, 122)
    added = _added(done, plain)
    assert _says_waited(added, 100), done.result.stderr
    assert _says_of(added, "worker-a", "short of free memory"), done.result.stderr
    assert _says_of(added, "worker-b", BUSY), done.result.stderr


def test_lab_unit_waits_for_a_place_and_ends_when_every_host_goes_quiet(
    pool: Pool,
) -> None:
    _opening_full(pool, "worker-a", "worker-b")
    done = pool.run()
    _gave_up(pool, done, 122)
    assert len(pool.judged) == 1, pool.judged


def test_lab_unit_waits_for_a_place_but_not_one_offered_at_the_deadline(
    pool: Pool,
) -> None:
    _opening_full(pool, "worker-a", "worker-b")
    pool.says(122, "worker-a", **FREE)
    done = pool.run()
    _gave_up(pool, done, 122)


@pytest.mark.parametrize(
    ("stored", "asked", "end"),
    [
        pytest.param(100, 600, 122, id="the_stored_ceiling_cuts_the_caller"),
        pytest.param(600, 100, 122, id="the_caller_asks_for_less"),
    ],
)
def test_lab_unit_waits_for_a_place_no_longer_than_the_smaller_of_the_two(
    pool: Pool, stored: int, asked: int, end: int
) -> None:
    pool.settings.document = {SETTING: stored}
    _full(pool, "worker-a", "worker-b")
    plain = pool.run(wait=None)
    done = pool.run(wait=asked)
    _gave_up(pool, done, end)
    added = _added(done, plain)
    assert _says_waited(added, 100), done.result.stderr
    # Said in words of the builder's choosing: the cut names the ceiling.
    cut = any(re.search(rf"cut|ceiling|{SETTING}", line) for line in added)
    assert cut == (asked > stored), done.result.stderr


def test_lab_unit_waits_for_a_place_past_a_hundred_seconds_when_asked(
    pool: Pool,
) -> None:
    _opening_full(pool, "worker-a", "worker-b")
    pool.every("worker-a", FULL, start=31, stop=141)
    pool.says(151, "worker-a", **FREE)
    done = pool.run(wait=600)
    _sent_once(pool, done, "worker-a", 151)


PRIVATE_MARKER = "private-setting-witness"


def _no_wait(pool: Pool, asked: int, why: str) -> None:
    _full(pool, "worker-a", "worker-b")
    plain = pool.run(wait=None)
    assert pool.settings.reads == []
    done = pool.run(wait=asked)
    assert pool.sent == [], done.result.output
    assert done.code == 75, done.result.output
    assert done.ended_at == FIRST_PLACEMENT, done.result.output
    assert PRIVATE_MARKER not in done.result.stdout
    assert PRIVATE_MARKER not in done.result.stderr
    assert done.result.stdout == plain.result.stdout == ""
    assert _added(done, plain) == [f"lab-work: not waiting: {why}"], done.result.stderr


@pytest.mark.parametrize(
    ("document", "category"),
    [
        pytest.param(None, "absent", id="no_record"),
        pytest.param({}, "absent", id="no_value"),
        pytest.param({"other": PRIVATE_MARKER}, "absent", id="other_keys"),
        pytest.param({SETTING: 0}, "unusable", id="zero"),
        pytest.param({SETTING: -5}, "unusable", id="negative"),
        pytest.param({SETTING: "ten"}, "unusable", id="text"),
        pytest.param({SETTING: "600"}, "unusable", id="digits_as_text"),
        pytest.param({SETTING: 2.5}, "unusable", id="not_whole"),
        pytest.param({SETTING: 1.0}, "unusable", id="integer_float"),
        pytest.param({SETTING: True}, "unusable", id="true"),
        pytest.param({SETTING: False}, "unusable", id="false"),
        pytest.param({SETTING: [1]}, "unusable", id="array"),
        pytest.param({SETTING: {"key": PRIVATE_MARKER}}, "unusable", id="object"),
        pytest.param({SETTING: None}, "unusable", id="null"),
        pytest.param(ConnectionError(PRIVATE_MARKER), "unread", id="unread"),
    ],
)
def test_lab_unit_waits_for_a_place_not_at_all_without_a_stored_ceiling(
    pool: Pool, document: object, category: str
) -> None:
    pool.settings.document = document
    _no_wait(pool, 100, f"stored ceiling {category}")


def test_lab_unit_waits_for_a_place_but_a_record_without_a_document_is_unread(
    pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def no_document(overlay_id: str) -> dict[str, object]:
        pool.settings.reads.append(overlay_id)
        return {}

    monkeypatch.setattr(pool.settings, "read_current", no_document)
    _no_wait(pool, 100, "stored ceiling unread")
    assert pool.settings.reads == ["lab_unit_wait_limits"]


def test_notice_of_own_bus_an_unmarked_notice_never_lets_a_unit_wait(
    pool: Pool,
) -> None:
    pool.notice_lane = None  # this pool's serving process publishes no bus-lane word
    _full(pool, "worker-a", "worker-b")
    plain = pool.run(wait=None)
    done = pool.run(wait=100)
    assert pool.sent == [], done.result.output
    assert done.code == 75, done.result.output
    assert done.ended_at == FIRST_PLACEMENT, done.result.output
    assert PRIVATE_MARKER not in done.result.stdout
    assert PRIVATE_MARKER not in done.result.stderr
    assert done.result.stdout == plain.result.stdout == ""
    assert _added(done, plain) == [], done.result.stderr
    assert pool.settings.reads == [], pool.settings.reads


@pytest.mark.parametrize("asked", [0, -1])
@pytest.mark.parametrize(
    "document",
    [
        pytest.param({SETTING: 7}, id="valid"),
        pytest.param({SETTING: {"key": PRIVATE_MARKER}}, id="unusable"),
        pytest.param(None, id="absent"),
        pytest.param(ConnectionError(PRIVATE_MARKER), id="unread"),
    ],
)
def test_lab_unit_wait_changes_nothing_else_when_not_asked(
    pool: Pool, document: object, asked: int
) -> None:
    pool.settings.document = document
    _no_wait(pool, asked, "not asked")


@pytest.mark.parametrize(
    ("asked", "seconds", "capped"),
    [(3, 3, False), (7, 7, False), (10, 7, True)],
    ids=["shorter", "equal", "longer"],
)
def test_lab_unit_waits_for_a_place_with_a_ceiling_beside_unknown_keys(
    pool: Pool, asked: int, seconds: int, capped: bool
) -> None:
    pool.settings.document = {SETTING: 7, "other": PRIVATE_MARKER}
    _opening_full(pool, "worker-a")
    plain = pool.run(wait=None)
    done = pool.run(wait=asked)
    _gave_up(pool, done, FIRST_PLACEMENT + seconds)
    assert done.ended_at == FIRST_PLACEMENT + seconds
    assert done.result.stdout == ""
    assert PRIVATE_MARKER not in done.result.stderr
    expected = ["lab-work: the pool is full; asking again on newer advertisements"]
    if capped:
        expected.append("lab-work: --wait-seconds cut to the stored ceiling")
    expected.append(
        f"lab-work: waited {seconds}s for a place; last reasons: worker-a: all 1 unit slots busy"
    )
    assert _added(done, plain) == expected, done.result.stderr


def _asked_at_31(pool: Pool, ends: float) -> None:
    """A full pool whose second asking, at 31 on a free worker-a, ends at ``ends``."""
    _full(pool, "worker-b")
    _opening_full(pool, "worker-a")
    pool.every("worker-a", FREE, start=31)
    pool.ask_takes = {2: ends - 31}


@pytest.mark.parametrize(
    ("ends", "waited"),
    [
        pytest.param(122.0, 100, id="exactly_on_the_deadline"),
        pytest.param(150.0, 128, id="after_the_deadline"),
    ],
)
def test_lab_unit_waits_for_a_place_and_sends_nothing_once_the_asking_ends_too_late(
    pool: Pool, ends: float, waited: int
) -> None:
    """Plan point 6: the deadline over ends with 75, the seconds waited and the last refusal."""
    _asked_at_31(pool, ends)
    plain = pool.run(wait=None)
    done = pool.run()
    assert pool.sent == [], done.result.output
    assert done.code == 75, done.result.output
    assert done.ended_at == ends, done.result.output
    added = _added(done, plain)
    assert _says_waited(added, waited), done.result.stderr
    assert _says_of(added, "worker-a", BUSY), done.result.stderr
    assert not any("eligible" in line for line in added), added


def test_lab_unit_waits_for_a_place_and_takes_one_found_just_before_the_deadline(
    pool: Pool,
) -> None:
    """Plan point 5: placed before the deadline, one publication."""
    _asked_at_31(pool, 121.5)
    done = pool.run()
    assert [(s.host, s.at) for s in pool.sent] == [("worker-a", 121.5)], (
        done.result.output
    )
    assert done.code == 3, done.result.output


def test_lab_unit_waits_for_a_place_and_gives_up_with_75_on_a_late_other_refusal(
    pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Plan point 6: the deadline over ends with 75, also when the last asking could not be judged."""
    _opening_full(pool, "worker-a", "worker-b")
    pool.every("worker-a", FULL, start=31)
    pool.ask_takes = {2: 120.0}
    pool.actions.append(
        (
            25,
            lambda: monkeypatch.setattr(
                "omnimarket.handlers.admit_bars_overlay._snapshot_document", _unread
            ),
        )
    )
    done = pool.run()
    assert pool.sent == [], done.result.output
    assert done.code == 75, done.result.output
    assert "waited" in done.result.stderr, done.result.stderr


def test_lab_unit_waits_for_a_place_and_closes_up_when_interrupted(
    pool: Pool,
) -> None:
    _full(pool, "worker-a", "worker-b")
    done = pool.run(interrupt_at=60)
    assert pool.sent == [], done.result.output
    assert done.code != 0
    assert 60 <= done.ended_at <= 61, done.result.output
    assert pool.bus is not None
    assert pool.bus.opened >= 3
    assert pool.bus.closed == pool.bus.opened


def test_lab_unit_waits_for_a_place_on_any_host_not_only_those_first_heard(
    pool: Pool,
) -> None:
    _full(pool, "worker-a")
    pool.every("worker-b", FREE, start=31)
    done = pool.run()
    _sent_once(pool, done, "worker-b", 31)


def test_lab_unit_waits_for_a_place_and_a_full_preferred_host_still_overflows(
    pool: Pool,
) -> None:
    _full(pool, "worker-a")
    _opening_full(pool, "worker-b")
    pool.every("worker-b", FREE, start=41)
    done = pool.run("--host", "worker-a")
    _sent_once(pool, done, "worker-b", 41)


@pytest.mark.parametrize(
    "options",
    [
        pytest.param(("--read-only", "--host", "worker-a"), id="read_only_pin"),
        pytest.param(("--avoid-host", "worker-b"), id="avoided_host"),
    ],
)
def test_lab_unit_waits_for_a_place_under_the_callers_own_restrictions(
    pool: Pool, options: tuple[str, ...]
) -> None:
    pool.every("worker-b", FREE)
    _opening_full(pool, "worker-a")
    pool.every("worker-a", FULL, start=31, stop=41)
    pool.every("worker-a", FREE, start=51)
    done = pool.run(*options)
    _sent_once(pool, done, "worker-a", 51)


def test_lab_unit_waits_for_a_place_that_has_the_needed_tool(pool: Pool) -> None:
    has = ["git", "uv", "docker"]
    pool.every("worker-b", FREE)
    pool.every("worker-a", {**FULL, "tools": has}, stop=31)
    pool.every("worker-a", {**FREE, "tools": has}, start=41)
    done = pool.run("--need", "docker")
    _sent_once(pool, done, "worker-a", 41)


def test_lab_unit_waits_for_a_place_in_a_pool_refused_for_several_reasons(
    pool: Pool,
) -> None:
    pool.every("worker-a", FULL, stop=31)
    pool.every("worker-a", FREE, start=41)
    pool.every("worker-b", {"tools": ["git", "uv", "disk-watermark:page"]})
    drained = ["git", "uv", "draining-until:2027-01-01T00:00:00Z"]
    pool.every("worker-c", {"tools": drained})
    done = pool.run()
    _sent_once(pool, done, "worker-a", 41)


def test_lab_unit_waits_for_a_place_short_only_of_memory(pool: Pool) -> None:
    pool.every("worker-a", {"mem_available_bytes": 1024}, stop=31)
    pool.every("worker-a", FREE, start=41)
    done = pool.run()
    _sent_once(pool, done, "worker-a", 41)


def test_lab_unit_waits_for_a_place_and_leaves_a_down_host_out(pool: Pool) -> None:
    pool.down = ("worker-c",)
    pool.every("worker-a", FULL, stop=31)
    pool.every("worker-a", FREE, start=41)
    done = pool.run()
    _sent_once(pool, done, "worker-a", 41)


def test_lab_unit_waits_for_a_place_only_on_a_newer_reading(pool: Pool) -> None:
    _opening_full(pool, "worker-a", "worker-b")
    pool.says(31, "worker-a", stamped=21, **FREE)
    pool.says(32, "worker-a", stamped=11, **FREE)
    done = pool.run()
    _gave_up(pool, done, 122)
    assert len(pool.judged) == 1, pool.judged


@pytest.mark.parametrize(
    ("asking_takes", "code"),
    [
        pytest.param(1.0, 69, id="before_the_deadline"),
        pytest.param(120.0, 75, id="after_the_deadline"),
    ],
)
def test_lab_unit_waits_for_a_place_and_exits_by_when_the_same_unjudged_asking_ends(
    pool: Pool, asking_takes: float, code: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One unreadable second asking: 69 while the wait is on, 75 once it is over."""
    _opening_full(pool, "worker-a", "worker-b")
    pool.every("worker-a", FULL, start=31)
    pool.ask_takes = {2: asking_takes}
    pool.actions.append(
        (
            25,
            lambda: monkeypatch.setattr(
                "omnimarket.handlers.admit_bars_overlay._snapshot_document", _unread
            ),
        )
    )
    done = pool.run()
    assert pool.sent == [], done.result.output
    assert len(pool.judged) == 2, pool.judged
    assert (done.code, done.ended_at) == (code, 31 + asking_takes), done.result.output


def test_lab_unit_waits_for_a_place_without_naming_the_needed_tool_again(
    pool: Pool,
) -> None:
    word = "marked-secret-word"
    pool.every("worker-a", {**FULL, "tools": ["git", "uv", word]})
    pool.every("worker-b", FREE)
    plain = pool.run("--need", word, wait=None)
    done = pool.run("--need", word)
    _gave_up(pool, done, 122)
    added = _added(done, plain)
    assert _says_waited(added, 100), done.result.stderr
    assert not any(word in line for line in added), added


# -- AC2 ----------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["other", "test", "lint"])
def test_lab_unit_wait_changes_nothing_else_for_a_caller_that_does_not_ask(
    pool: Pool, kind: str
) -> None:
    _opening_full(pool, "worker-a", "worker-b")
    pool.every("worker-a", FREE, start=31)
    done = pool.run("--kind", kind, wait=None)
    assert pool.sent == []
    assert done.code == 75
    assert done.ended_at == FIRST_PLACEMENT
    assert done.result.stdout == ""
    assert done.result.stderr == (
        "placement: refused (over_capacity)\n"
        "  worker-a: all 1 unit slots busy load/core=0.03 free=32.0GB age=1s\n"
        "  worker-b: all 1 unit slots busy load/core=0.03 free=32.0GB age=1s\n"
        f"{NOT_RUN_LINE}\n"
    )
    assert pool.settings.reads == []


@pytest.mark.parametrize(
    ("fields", "code"),
    [pytest.param(FULL, 75, id="full"), pytest.param(FREE, 0, id="free")],
)
def test_lab_unit_wait_changes_nothing_else_in_a_dry_run(
    pool: Pool, fields: dict[str, Any], code: int
) -> None:
    pool.opening("worker-a", fields)
    pool.every("worker-a", FREE, start=31)
    plain = pool.run("--dry-run", wait=None)
    done = pool.run("--dry-run")
    assert pool.sent == []
    assert (done.code, done.ended_at) == (code, FIRST_PLACEMENT), done.result.output
    assert done.result.stdout == plain.result.stdout
    assert done.result.stderr == plain.result.stderr


@pytest.mark.parametrize("wait", [None, 100])
def test_lab_unit_wait_changes_nothing_else_about_a_unit_placed_at_once(
    pool: Pool, wait: int | None
) -> None:
    pool.every("worker-a", FREE)
    done = pool.run(wait=wait)
    _sent_once(pool, done, "worker-a", FIRST_PLACEMENT)


def _tools(*more: str) -> dict[str, Any]:
    return {"tools": ["git", "uv", *more]}


@pytest.mark.parametrize(
    ("hosts", "options", "down", "code", "refusal"),
    [
        pytest.param({}, (), (), 69, "could_not_check", id="nothing_heard"),
        pytest.param(
            {"worker-a": _tools()},
            ("--need", "docker"),
            (),
            75,
            "missing_tools",
            id="missing_tool",
        ),
        pytest.param(
            {"worker-a": _tools("draining-until:2027-01-01T00:00:00Z")},
            (),
            (),
            75,
            "host_table",
            id="drained",
        ),
        pytest.param(
            {"worker-a": _tools("disk-watermark:page")},
            (),
            (),
            75,
            "disk_watermark",
            id="disk_mark",
        ),
        pytest.param(
            {"worker-a": _tools("run-root-writable:false")},
            (),
            (),
            75,
            "run_root",
            id="run_root",
        ),
        pytest.param(
            {"worker-a": _tools("clone-root:read")},
            (),
            (),
            75,
            "clone",
            id="clone",
        ),
        pytest.param(
            {"worker-a": _tools()},
            ("--need-test-env",),
            (),
            75,
            "test_environment_unknown",
            id="environment_unknown",
        ),
        pytest.param(
            {"worker-a": _tools("test-env:omnimarket:stale")},
            ("--need-test-env",),
            (),
            75,
            "test_environment_stale",
            id="environment_stale",
        ),
        pytest.param(
            {"worker-a": FULL},
            ("--avoid-host", "worker-a"),
            (),
            75,
            "host_table",
            id="every_host_avoided",
        ),
        pytest.param(
            {"worker-a": FULL}, (), ("worker-a",), 69, "could_not_check", id="down"
        ),
        pytest.param(
            {"worker-z": FULL}, (), (), 75, "host_table", id="not_in_the_table"
        ),
        pytest.param(
            {"worker-a": FULL},
            ("--need", "gh-login"),
            (),
            75,
            "gh_login_defect",
            id="login_defect",
        ),
    ],
)
def test_lab_unit_wait_changes_nothing_else_about_another_refusal(
    pool: Pool,
    hosts: dict[str, dict[str, Any]],
    options: tuple[str, ...],
    down: tuple[str, ...],
    code: int,
    refusal: str,
) -> None:
    pool.down = down
    for host, fields in hosts.items():
        pool.every(host, fields)
    plain = pool.run(*options, wait=None)
    done = pool.run(*options)
    assert f"placement: refused ({refusal})" in plain.result.stderr
    assert pool.sent == []
    assert (done.code, done.ended_at) == (code, FIRST_PLACEMENT), done.result.output
    assert done.result.stderr == plain.result.stderr


@pytest.mark.parametrize(
    "broken", ["host_table", "limits", "stale"], ids=["table", "limits", "stale"]
)
def test_lab_unit_wait_changes_nothing_else_when_nothing_could_be_judged(
    pool: Pool, broken: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    if broken == "stale":
        pool.says(1, "worker-a", stamped=-60, **FULL)
    else:
        pool.every("worker-a", FULL)
    if broken == "host_table":
        monkeypatch.setenv("ONEX_LAB_RUN_HOSTS", str(tmp_path / "absent.yaml"))
    if broken == "limits":
        monkeypatch.setattr(
            "omnimarket.handlers.admit_bars_overlay._snapshot_document", _unread
        )
    plain = pool.run(wait=None)
    done = pool.run()
    assert pool.sent == []
    assert (done.code, done.ended_at) == (69, FIRST_PLACEMENT), done.result.output
    assert done.result.stderr == plain.result.stderr


def _unread() -> object:
    raise ConnectionError("unread")


@pytest.mark.parametrize(
    ("later", "code", "refusal"),
    [
        pytest.param("missing_tool", 75, "missing_tools", id="missing_tool"),
        pytest.param("limits", 69, "admission_limits_unread", id="limits_unread"),
        pytest.param("disk", 75, "disk_watermark", id="disk_mark"),
    ],
)
def test_lab_unit_wait_changes_nothing_else_when_the_refusal_becomes_another(
    pool: Pool,
    later: str,
    code: int,
    refusal: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with_tool = {**FULL, **_tools("docker")}
    pool.opening("worker-a", with_tool)
    if later == "missing_tool":
        pool.every("worker-a", _tools(), start=31)
    elif later == "disk":
        pool.every("worker-a", _tools("docker", "disk-watermark:page"), start=31)
    else:
        pool.every("worker-a", with_tool, start=31)
        pool.actions.append(
            (
                25,
                lambda: monkeypatch.setattr(
                    "omnimarket.handlers.admit_bars_overlay._snapshot_document",
                    _unread,
                ),
            )
        )
    done = pool.run("--need", "docker")
    assert pool.sent == [], done.result.output
    assert done.code == code, done.result.output
    assert 31 <= done.ended_at <= 32, done.result.output
    assert refusal in done.result.stderr


ANSWERS = [
    pytest.param({"status": "completed", "exit_code": 0}, 0, id="passed"),
    pytest.param({"status": "completed", "exit_code": 75}, 75, id="exit_75"),
    pytest.param({"status": "completed", "exit_code": 69}, 69, id="exit_69"),
    pytest.param({"status": "refused", "detail": "no"}, 70, id="refused"),
    pytest.param({"status": "infra_error", "detail": "no"}, 70, id="infra_error"),
    pytest.param({"status": "timed_out", "detail": "no"}, 70, id="timed_out"),
    pytest.param("failure", 70, id="failure_terminal"),
    pytest.param("unreadable", 70, id="unreadable_receipt"),
    pytest.param("silent", 70, id="no_terminal"),
    pytest.param("allowlist", 70, id="executable_not_allowed"),
]


@pytest.mark.parametrize("wait", [None, 100], ids=["no_option", "option"])
@pytest.mark.parametrize(("answer", "code"), ANSWERS)
def test_lab_unit_wait_changes_nothing_else_once_the_unit_is_sent(
    pool: Pool, answer: dict[str, Any] | str, code: int, wait: int | None
) -> None:
    pool.answer = answer
    pool.every("worker-a", FREE)
    words = ("perl", "-e", "1") if answer == "allowlist" else ("uv", "run", "pytest")
    done = pool.run(wait=wait, words=words)
    assert [(s.host, s.at) for s in pool.sent] == [("worker-a", FIRST_PLACEMENT)]
    assert pool.sent[0].argv == list(words)
    assert done.code == code, done.result.output


@pytest.mark.parametrize(("answer", "code"), ANSWERS)
def test_lab_unit_wait_changes_nothing_else_once_a_waited_unit_is_sent(
    pool: Pool, answer: dict[str, Any] | str, code: int
) -> None:
    pool.answer = answer
    _opening_full(pool, "worker-a", "worker-b")
    pool.every("worker-a", FREE, start=41)
    pool.every("worker-b", FREE, start=51)
    words = ("perl", "-e", "1") if answer == "allowlist" else ("uv", "run", "pytest")
    done = pool.run(words=words)
    assert [(s.host, s.at) for s in pool.sent] == [("worker-a", 41)]
    assert done.code == code, done.result.output


@pytest.mark.parametrize(
    ("fields", "code", "units"),
    [pytest.param(FULL, 75, 0, id="full"), pytest.param(FREE, 3, 1, id="free")],
)
def test_lab_unit_wait_changes_nothing_else_for_words_after_the_separator(
    pool: Pool, fields: dict[str, Any], code: int, units: int
) -> None:
    pool.opening("worker-a", fields)
    pool.every("worker-a", FREE, start=31)
    words = ["uv", "run", "pytest", "--wait-seconds", "600"]
    done = pool.run(wait=None, words=words)
    assert [s.argv for s in pool.sent] == [words] * units
    assert (done.code, done.ended_at) == (code, FIRST_PLACEMENT), done.result.output
    assert pool.settings.reads == []
