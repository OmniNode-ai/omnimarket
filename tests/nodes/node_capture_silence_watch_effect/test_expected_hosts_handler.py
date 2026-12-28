# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The expected hosts through the node's real reader, handler and command line, on a scratch Postgres (OMN-28247)."""

from __future__ import annotations

from datetime import timedelta
from itertools import product
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.overlay_store import declared_source
from omnimarket.handlers.overlay_store.store_wiring import KIND_INPUT
from tests.nodes.node_capture_silence_watch_effect.support import (
    NOW,
    Database,
    NamedFaultReader,
    Store,
    Tick,
    check_sends,
    hosts,
    tick,
    use_channel,
    use_store,
)

pytestmark = pytest.mark.unit

RENOTIFY = 21600
WINDOW = 86400


@pytest.fixture(autouse=True)
def _channel(monkeypatch: pytest.MonkeyPatch) -> None:
    use_channel(monkeypatch)


@pytest.fixture
def listed(monkeypatch: pytest.MonkeyPatch) -> Any:
    def declare(*entries: tuple[str, ...]) -> None:
        use_store(monkeypatch, Store(hosts(*entries)))

    return declare


def _base() -> Database:
    return Database().hook(("tally-wren", 10)).ledger(("ledger-writer", 5))


@pytest.mark.parametrize("age", [86399, 86400, 86401, 259200])
def test_expected_host_is_never_forgotten(listed: Any, age: int) -> None:
    listed(("harbor-finch",))
    run = tick(_base().hook(("harbor-finch", age), ("quartz-heron", age)))
    want = [("harbor-finch", "SILENT", float(age), True)]
    if age < WINDOW:
        want.append(("quartz-heron", "SILENT", float(age), False))
    want.append(("tally-wren", "FRESH", 10.0, False))
    assert run.states() == want
    check_sends(run.evaluation, run.sends)
    alarm = next(d for d in run.alarms if d.actor == "harbor-finch")
    text = run.text(alarm.idempotency_key)
    assert "harbor-finch" in text
    assert ("in the last 24" in text) is (age <= WINDOW)


def test_expected_host_is_never_forgotten_without_any_event(listed: Any) -> None:
    listed(("harbor-finch", "harbor-finch.local"))
    run = tick(_base())
    assert run.states()[0] == ("harbor-finch", "NO_EVENT", None, True)
    assert run.hook[0].newest_at is None
    assert len(run.alarms) == 1, "the never seen listed host raised no alarm"
    (alarm,) = run.alarms
    text = run.text(alarm.idempotency_key)
    assert "no event" in text.lower(), "the no-event alarm lacks the words"
    assert "harbor-finch" in text
    assert "in the last 24" not in text


def test_expected_host_is_never_forgotten_exact_spellings_and_window(
    listed: Any,
) -> None:
    listed(("Harbor-Finch", "HF.local"))
    run = tick(
        _base().hook(
            ("Harbor-Finch", 200000),
            ("HF.local", 90000),
            ("harbor-finch", 100000),
            ("HARBOR-FINCH", 30),
            ("hf.local", 40),
            ("Harbor-Finch ", 50),
            ("edge-host", WINDOW),
            ("twice-host", WINDOW + 500),
            ("twice-host", WINDOW),
            ("twice-host", 300),
        )
    )
    assert run.states() == [
        ("HARBOR-FINCH", "FRESH", 30.0, False),
        ("Harbor-Finch", "SILENT", 90000.0, True),
        ("Harbor-Finch ", "FRESH", 50.0, False),
        ("hf.local", "FRESH", 40.0, False),
        ("tally-wren", "FRESH", 10.0, False),
        ("twice-host", "FRESH", 300.0, False),
    ]


def test_expected_host_is_never_forgotten_in_any_order(listed: Any) -> None:
    rows = (("hf-one", 20000), ("hf-two", 50000), ("qh", 90000), ("zed", 100))
    seen = []
    for host_step, alias_step, row_step in product((1, -1), repeat=3):
        entries = (("harbor-finch", *("hf-one", "hf-two")[::alias_step]), ("qh",))
        listed(*entries[::host_step])
        run = tick(_base().hook(*rows[::row_step]))
        seen.append((run.states(), [v.newest_at for v in run.hook]))
    assert all(one == seen[0] for one in seen)
    assert seen[0][0][0] == ("harbor-finch", "SILENT", 20000.0, True)
    assert seen[0][1][0] == NOW - timedelta(seconds=20000)


@pytest.mark.parametrize(
    ("age", "state"),
    [(899.999999, "FRESH"), (900, "FRESH"), (900.000001, "STALE")],
)
def test_expected_host_is_never_forgotten_at_the_source_limit(
    listed: Any, age: float, state: str
) -> None:
    listed(("harbor-finch",), ("quartz-heron",))
    database = Database().hook(("tally-wren", age), ("harbor-finch", 100000))
    run = tick(database.ledger(("ledger-writer", 5)))
    assert str(run.source.state) == state
    assert [
        (v.actor, str(v.state)) for v in run.hook if getattr(v, "expected", False)
    ] == [
        ("harbor-finch", "SILENT"),
        ("quartz-heron", "NO_EVENT"),
    ]
    if state == "STALE":
        assert [d.actor for d in run.alarms] == [None]
    else:
        assert [d.actor for d in run.alarms] == ["harbor-finch", "quartz-heron"]
        assert len({d.idempotency_key for d in run.alarms}) == 2
    check_sends(run.evaluation, run.sends)


def _keys(run: Tick) -> dict[str, str]:
    return {d.actor: d.idempotency_key for d in run.alarms}


def test_expected_host_is_never_forgotten_keys_by_episode(listed: Any) -> None:
    listed(("harbor-finch",), ("quartz-heron",))
    border = (int(NOW.timestamp()) // RENOTIFY + 1) * RENOTIFY - NOW.timestamp()
    database = _base().hook(("harbor-finch", 100000))
    first = _keys(tick(database))
    again = _keys(tick(database, after=1))
    database.hook(("tally-wren", -(border - 1)))
    before = _keys(tick(database, after=border - 1))
    database.hook(("tally-wren", -border))
    after = _keys(tick(database, after=border))
    assert sorted(first) == ["harbor-finch", "quartz-heron"], "not both hosts alarmed"
    assert first == again == before
    assert after["harbor-finch"] == before["harbor-finch"]
    assert after["quartz-heron"] != before["quartz-heron"]
    # a newer event that still leaves the host silent starts a new episode
    database.hook(("harbor-finch", 50000))
    newer = tick(database, after=border)
    assert str(newer.hook[0].state) == "SILENT"
    assert _keys(newer)["harbor-finch"] != after["harbor-finch"]


BAD_LISTS = {
    "unset": Store(mode="unset"),
    "no_store": None,
    "no_document": Store(mode="no_document"),
    "bad_shape": Store("harbor-finch"),
    "unreadable": Store(mode="raise"),
    "empty": Store([]),
    "name_twice_in_one_host": Store(hosts(("a", "a"))),
    "duplicate_names": Store(hosts(("a",), ("a",))),
    "shared_alias": Store(hosts(("a", "x"), ("b", "x"))),
    "alias_is_another_name": Store(hosts(("a",), ("b", "a"))),
}


@pytest.mark.parametrize("case", BAD_LISTS)
def test_expected_list_must_be_read(monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    use_store(monkeypatch, BAD_LISTS[case])
    database = Database().hook(("tally-wren", 10), ("a", 259200))
    run = tick(database.ledger(("ledger-writer", 20000), ("other", 5)))
    assert str(run.source.state) == "UNKNOWN"
    assert (run.source.error or "").startswith(
        "expected host list not read: NodeOverlay"
    ), "the setting failure is not named"
    assert "capture_expected_hosts" in (run.source.error or "")
    # no list, so nobody is judged by name: today's rule still sees the host inside the window
    assert run.states() == [("tally-wren", "FRESH", 10.0, False)]
    assert run.alarms == []
    # the other source is judged as before
    assert [d.actor for d in run.evaluation.deliveries] == ["ledger-writer"]
    assert not any("no event" in str(payload).lower() for _, payload in run.sends)


@pytest.mark.parametrize("case", BAD_LISTS)
def test_expected_list_must_be_read_and_todays_rule_still_alarms(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    case: str,
) -> None:
    use_store(monkeypatch, BAD_LISTS[case])
    database = Database().hook(
        ("tally-wren", 10), ("quartz-heron", 6 * 3600), ("a", 259200)
    )
    run = tick(database.ledger(("ledger-writer", 5)))
    assert run.states() == [
        ("quartz-heron", "SILENT", 21600.0, False),
        ("tally-wren", "FRESH", 10.0, False),
    ], "today's rule no longer judges the hosts inside the window"
    assert [d.actor for d in run.alarms] == ["quartz-heron"], "today's alarm is lost"
    assert str(run.source.state) == "UNKNOWN", "the unread list is not UNKNOWN"
    assert "capture_expected_hosts" in (run.source.error or "")
    assert any(
        record.levelname == "ERROR" and "Capture list" in record.getMessage()
        for record in caplog.records
    ), "the unread list is not logged as an error"
    assert not any("no event" in str(payload).lower() for _, payload in run.sends)
    check_sends(run.evaluation, run.sends)


def test_expected_list_must_be_read_and_a_stale_source_still_alarms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_store(monkeypatch, Store(mode="unset"))
    run = tick(Database().hook(("tally-wren", 5000)).ledger(("ledger-writer", 5)))
    assert str(run.source.state) == "STALE"
    assert "capture_expected_hosts" in (run.source.error or "")
    assert [d.actor for d in run.alarms] == [None]
    assert run.states() == [("tally-wren", "FRESH", 5000.0, False)]


@pytest.mark.parametrize(
    "fault",
    ["breaks_off", "missing", "second_read_raises", "second_read_leaves_a_name_out"],
)
def test_expected_list_must_be_read_and_a_failed_read_is_unavailable(
    listed: Any, fault: str
) -> None:
    listed(("harbor-finch",), ("quartz-heron",))
    view = fault if fault in ("breaks_off", "missing") else "ok"
    database = Database(hook_view=view).hook(("tally-wren", 10))
    database.ledger(("ledger-writer", 20000), ("other", 5))
    reader = None
    if fault.startswith("second_read"):
        mode = "raises" if fault.endswith("raises") else "leaves_out"
        reader = NamedFaultReader(dsn=database.dsn, fault=mode)
    run = tick(database, reader=reader)
    assert str(run.source.state) == "UNKNOWN", "the failed read is not UNKNOWN"
    if fault == "second_read_leaves_a_name_out":
        assert "did not answer for ['quartz-heron']" in run.source.error
    assert run.hook == [], "a host is judged on a failed read"
    assert run.alarms == [], "an alarm went out on a failed read"
    assert [d.actor for d in run.evaluation.deliveries] == ["ledger-writer"]


def test_expected_list_must_be_read_from_its_own_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(hosts(("harbor-finch",)))
    use_store(monkeypatch, store)
    tick(_base())
    assert store.asked == ["capture_expected_hosts"]


def test_expected_list_must_be_read_from_a_store_only_the_bootstrap_file_names(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The lab node's case: no store input in the process, the provision overlay names a bootstrap file."""
    bootstrap = tmp_path / "store.bootstrap"
    bootstrap.write_text(f"{KIND_INPUT}=fixture-kind\n", encoding="utf-8")
    provision = tmp_path / "roots" / declared_source.PROVISION_NODE
    provision.mkdir(parents=True)
    (provision / "overlay.yaml").write_text(
        f"{declared_source.PROVISION_BOOTSTRAP_KEY}: {bootstrap}\n", encoding="utf-8"
    )
    monkeypatch.delenv(KIND_INPUT, raising=False)
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path / "roots"))
    # the suite replaces the resolver; this test needs the real one
    real = declared_source.resolve_declared_overlay_store
    monkeypatch.setattr(
        declared_source,
        "resolve_declared_overlay_store",
        getattr(real, "__wrapped__", real),
    )
    store = Store(hosts(("harbor-finch",)))
    built: list[str] = []

    def build(inputs: Any, **_kwargs: Any) -> Store:
        built.append(inputs[KIND_INPUT])
        return store

    monkeypatch.setattr(declared_source, "build_overlay_store", build)
    run = tick(_base())
    assert run.source.error is None, "the bootstrap file's store was not used"
    assert set(built) == {"fixture-kind"}
    assert store.asked == ["capture_expected_hosts"]
    assert run.states()[0] == ("harbor-finch", "NO_EVENT", None, True)


_FIVE = (
    ("hf-a", 30000),
    ("hf-b", 25000),
    ("hf-c", 20000),
    ("hf-d", 18000),
    ("hf-five", 50),
)


@pytest.mark.parametrize("cid", ["C17", "C18", "C19", "C20"])
def test_expected_host_is_never_forgotten_with_many_aliases(
    listed: Any, cid: str
) -> None:
    aliases, rows = {
        "C17": (("hf-a", "hf-b", "hf-c"), (("hf-c", 50),)),
        "C18": (
            ("hf-a", "hf-b", "hf-c"),
            (("hf-a", 30000), ("hf-b", 20000), ("hf-c", 50)),
        ),
        "C19": (("hf-a", "hf-b", "hf-c", "hf-d", "hf-five"), _FIVE),
        "C20": (("hf-a", "hf-b", "hf-c", "hf-five", "hf-d"), _FIVE),
    }[cid]
    listed(("harbor-finch", *aliases))
    run = tick(_base().hook(*rows))
    assert run.states() == [
        ("harbor-finch", "FRESH", 50.0, True),
        ("tally-wren", "FRESH", 10.0, False),
    ], f"{cid}: joined findings"
    assert run.hook[0].newest_at == NOW - timedelta(seconds=50), f"{cid}: joined time"
