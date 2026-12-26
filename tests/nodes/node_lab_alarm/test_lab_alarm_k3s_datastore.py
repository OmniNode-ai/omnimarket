# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The k3s-datastore condition of node_lab_alarm and its seam to the alarm delivery (OMN-28167, AC13).

The lab cluster's server database stopped removing old revisions on 2026-12-18 and nothing alarmed for five days. The two
fixtures are the compaction lines of the server's system log, as ``journalctl -o cat`` prints them: healthy (one success
every five minutes, 2026-12-18 up to 17:26:54Z) and broken (the same run followed by the two failures of 2026-12-18 and
2026-12-19, and no success after them). The broken database size is the reading of 2026-12-23; the healthy size is a small
made-up number. A third fixture is four batch lines of the catch-up pass that followed the repair on 2026-12-23: the server
logs the pass summary line only when a whole pass ends, so during a long pass the batch lines are the only success.
"""

from __future__ import annotations

import stat
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_lab_alarm.adapters.k3s_datastore_adapters import (
    InMemoryK3sDatastoreReader,
    SshK3sDatastoreReader,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_k3s_datastore import (
    CONDITION,
    HandlerK3sDatastore,
    events_for,
    load_topics,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_k3s_datastore import (
    EnumK3sDatastoreOutcome,
    ModelK3sDatastoreCommand,
    ModelK3sDatastoreResult,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    SCHEDULABLE_VERBS,
    ModelK3sDatastoreSettings,
    ModelLabAlarmOverlay,
)
from omnimarket.nodes.node_lab_alarm.protocols import K3sDatastoreUnreadableError
from omnimarket.nodes.node_lab_alarm.runtime_lab_alarm_conditions import (
    build_k3s_datastore_reader,
    run_k3s_datastore,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.inmemory_adapters import (
    InMemoryAlarmChannel,
    InMemoryAlarmLedger,
    InMemoryDeliveryState,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver import (
    HandlerLabAlarmDeliver,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import ModelDeliveryOverlay

pytestmark = pytest.mark.unit

_NODE = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes/node_lab_alarm"
_DELIVER = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_lab_alarm_deliver_effect"
)
_FIXTURES = Path(__file__).parent / "fixtures"
_HEALTHY = (_FIXTURES / "k3s_compaction_healthy.txt").read_text(encoding="utf-8")
_BROKEN = (_FIXTURES / "k3s_compaction_broken.txt").read_text(encoding="utf-8")
_CATCHING_UP = (_FIXTURES / "k3s_compaction_catching_up.txt").read_text(
    encoding="utf-8"
)
#: One compaction of a k3s server on its own etcd, recorded from a lab rehearsal of the move (2026-12-25).
_ETCD = (_FIXTURES / "k3s_compaction_etcd.txt").read_text(encoding="utf-8")
_SMALL_BYTES = 200_000_000
_BROKEN_BYTES = 27_823_251_456
_MAX_BYTES = 8 * 1024**3
#: Three minutes after the last success of the healthy recording.
_HEALTHY_NOW = datetime(2026, 12, 18, 17, 30, tzinfo=UTC)
#: The evening the failure was found, five days later.
_FOUND_NOW = datetime(2026, 12, 23, 19, 31, tzinfo=UTC)
_UNIT = "k3s.service"


def _settings(**changes: object) -> ModelK3sDatastoreSettings:
    values: dict[str, object] = {
        "host_command": ("sudo", "-n"),
        "unit": _UNIT,
        "database_path": "/var/lib/example/db/state.db",
        "max_compaction_age_seconds": 900,
        "max_database_bytes": _MAX_BYTES,
        "journal_window_seconds": 3600,
        "timeout_seconds": 30,
    }
    values.update(changes)
    return ModelK3sDatastoreSettings.model_validate(values)


def _command(*, write: bool = True) -> ModelK3sDatastoreCommand:
    return ModelK3sDatastoreCommand(correlation_id="k3s-datastore-1", write=write)


class _Rig:
    def __init__(
        self,
        journal: str | None = _BROKEN,
        size: int | None = _BROKEN_BYTES,
        *,
        now: datetime = _FOUND_NOW,
        unit_logged: bool = True,
        deliver: bool = True,
        **settings: object,
    ) -> None:
        self.reader = InMemoryK3sDatastoreReader(
            journal=journal, size=size, unit_logged=unit_logged
        )
        self.channel = InMemoryAlarmChannel()
        self.ledger = InMemoryAlarmLedger()
        delivery = HandlerLabAlarmDeliver(
            overlay=ModelDeliveryOverlay.model_validate(
                yaml.safe_load(
                    (_DELIVER / "overlay.example.yaml").read_text(encoding="utf-8")
                )
            ),
            channel=self.channel,
            ledger=self.ledger,
            state=InMemoryDeliveryState(),
            clock=lambda: now,
        )
        self.handler = HandlerK3sDatastore(
            settings=_settings(**settings),
            reader=self.reader,
            clock=lambda: now,
            delivery=delivery if deliver else None,
        )

    def run(self, *, write: bool = True) -> ModelK3sDatastoreResult:
        return self.handler.handle(_command(write=write))


def _subjects(result: ModelK3sDatastoreResult) -> list[str]:
    return [line.partition(": ")[0] for line in result.alarms]


def test_k3s_datastore_the_recorded_healthy_server_reads_ok() -> None:
    result = _Rig(_HEALTHY, _SMALL_BYTES, now=_HEALTHY_NOW).run()
    assert result.outcome is EnumK3sDatastoreOutcome.OK
    assert result.alarms == ()
    assert result.failure == ""
    assert result.compaction_age_seconds == 186
    assert result.database_bytes == _SMALL_BYTES


def test_k3s_datastore_the_recorded_broken_server_breaches_both_limits() -> None:
    result = _Rig().run(write=False)
    assert result.outcome is EnumK3sDatastoreOutcome.ALARM
    assert _subjects(result) == [f"{_UNIT}/compaction", f"{_UNIT}/database-size"]
    compaction, size = result.alarms
    assert "2026-12-18T17:26:54Z" in compaction
    assert "failed to record compact revision" in compaction
    assert str(_BROKEN_BYTES) in size
    assert str(_MAX_BYTES) in size
    assert result.failure.startswith(f"alarm:{CONDITION};")


def test_k3s_datastore_the_failure_of_the_eighteenth_alarms_within_the_bound() -> None:
    inside = _Rig(size=_SMALL_BYTES, now=datetime(2026, 12, 18, 17, 33, tzinfo=UTC))
    assert inside.run().outcome is EnumK3sDatastoreOutcome.OK
    past = _Rig(size=_SMALL_BYTES, now=datetime(2026, 12, 18, 17, 45, tzinfo=UTC))
    assert _subjects(past.run()) == [f"{_UNIT}/compaction"]


@pytest.mark.parametrize(
    ("max_age", "outcome"),
    [(186, EnumK3sDatastoreOutcome.OK), (185, EnumK3sDatastoreOutcome.ALARM)],
)
def test_k3s_datastore_the_age_bound_is_the_setting(
    max_age: int, outcome: EnumK3sDatastoreOutcome
) -> None:
    rig = _Rig(
        _HEALTHY, _SMALL_BYTES, now=_HEALTHY_NOW, max_compaction_age_seconds=max_age
    )
    assert rig.run().outcome is outcome


@pytest.mark.parametrize(
    ("size", "outcome"),
    [
        (_MAX_BYTES, EnumK3sDatastoreOutcome.OK),
        (_MAX_BYTES + 1, EnumK3sDatastoreOutcome.ALARM),
    ],
)
def test_k3s_datastore_the_size_bound_is_the_setting(
    size: int, outcome: EnumK3sDatastoreOutcome
) -> None:
    assert _Rig(_HEALTHY, size, now=_HEALTHY_NOW).run().outcome is outcome


def test_k3s_datastore_no_success_line_in_the_window_is_stale() -> None:
    result = _Rig("", _SMALL_BYTES).run()
    assert result.outcome is EnumK3sDatastoreOutcome.ALARM
    assert _subjects(result) == [f"{_UNIT}/compaction"]
    assert "no successful compaction in the last 3600s" in result.alarms[0]
    assert result.compaction_age_seconds is None


def test_k3s_datastore_a_unit_that_logged_nothing_is_indeterminate() -> None:
    result = _Rig("", _SMALL_BYTES, unit_logged=False).run()
    assert result.outcome is EnumK3sDatastoreOutcome.INDETERMINATE
    assert result.alarms == ()
    assert result.reasons == ("unreadable:compaction",)


def test_k3s_datastore_a_pass_still_running_counts_its_batches_as_success() -> None:
    now = datetime(2026, 12, 23, 21, 13, tzinfo=UTC)
    result = _Rig(_BROKEN + _CATCHING_UP, now=now).run()
    assert _subjects(result) == [f"{_UNIT}/database-size"]
    assert result.compaction_age_seconds == 21
    assert result.last_compaction_at == datetime(2026, 12, 23, 21, 12, 39, tzinfo=UTC)


def test_k3s_datastore_a_server_on_its_own_etcd_reads_its_compaction() -> None:
    now = datetime(2026, 12, 25, 22, 31, 10, tzinfo=UTC)
    result = _Rig(_ETCD, _SMALL_BYTES, now=now).run()
    assert result.outcome is EnumK3sDatastoreOutcome.OK
    assert result.compaction_age_seconds == 119


def test_k3s_datastore_an_etcd_start_that_repeats_the_last_line_is_not_a_success() -> (
    None
):
    repeated = _ETCD.replace("22:29:10.238120Z", "22:49:10.238120Z")
    now = datetime(2026, 12, 25, 22, 50, tzinfo=UTC)
    result = _Rig(_ETCD + repeated, _SMALL_BYTES, now=now).run()
    assert _subjects(result) == [f"{_UNIT}/compaction"]


def test_k3s_datastore_a_run_that_advanced_nothing_is_not_a_success() -> None:
    stuck = (
        'time="2026-12-23T14:30:00-05:00" level=info '
        'msg="COMPACT compacted from 9366702 to 9366702 in 0 transactions over 1ms"\n'
    )
    result = _Rig(_BROKEN + stuck, _SMALL_BYTES).run()
    assert _subjects(result) == [f"{_UNIT}/compaction"]


def test_k3s_datastore_a_success_line_with_no_readable_time_is_indeterminate() -> None:
    garbled = 'level=info msg="COMPACT compacted from 1 to 2 in 1 transactions"\n'
    result = _Rig(garbled, _SMALL_BYTES).run()
    assert result.outcome is EnumK3sDatastoreOutcome.INDETERMINATE


@pytest.mark.parametrize(
    ("journal", "size", "reason"),
    [
        (None, _SMALL_BYTES, "unreadable:compaction"),
        (_HEALTHY, None, "unreadable:database-size"),
    ],
)
def test_k3s_datastore_an_unread_side_is_never_ok(
    journal: str | None, size: int | None, reason: str
) -> None:
    result = _Rig(journal, size, now=_HEALTHY_NOW).run()
    assert result.outcome is EnumK3sDatastoreOutcome.INDETERMINATE
    assert result.reasons == (reason,)
    assert result.failure == f"indeterminate:{reason}"


@pytest.mark.parametrize(
    ("journal", "size", "subject"),
    [
        (None, _BROKEN_BYTES, f"{_UNIT}/database-size"),
        (_BROKEN, None, f"{_UNIT}/compaction"),
    ],
)
def test_k3s_datastore_a_breach_alarms_although_the_other_side_is_unread(
    journal: str | None, size: int | None, subject: str
) -> None:
    result = _Rig(journal, size).run()
    assert result.outcome is EnumK3sDatastoreOutcome.ALARM
    assert _subjects(result) == [subject]
    assert "UNREADABLE" in result.evidence


def test_k3s_datastore_alarm_is_delivered_once_and_ok_ends_the_episode() -> None:
    rig = _Rig()
    first = rig.run()
    assert first.delivery == (
        f"{CONDITION}:{_UNIT}/compaction channel=delivered ledger=delivered",
        f"{CONDITION}:{_UNIT}/database-size channel=delivered ledger=delivered",
    )
    assert len(rig.channel.posts) == 2
    rig.run()
    assert len(rig.channel.posts) == 2
    topics = load_topics()
    assert events_for(first, topics)[-1][0] == topics["k3s_datastore_run_failed"]


def test_k3s_datastore_a_probe_delivers_nothing() -> None:
    rig = _Rig()
    assert rig.run(write=False).delivery == ()
    assert rig.channel.posts == []
    assert rig.ledger.rows == []


def test_k3s_datastore_a_failed_delivery_is_named() -> None:
    rig = _Rig()
    rig.ledger.refuse = "ledger host unreachable"
    assert "delivery-failed" in rig.run().failure


@pytest.mark.parametrize(
    "missing",
    [
        "host_command",
        "unit",
        "database_path",
        "max_compaction_age_seconds",
        "max_database_bytes",
        "journal_window_seconds",
        "timeout_seconds",
    ],
)
def test_k3s_datastore_every_setting_is_declared_and_has_no_default(
    missing: str,
) -> None:
    values = _settings().model_dump()
    del values[missing]
    with pytest.raises(ValueError, match=missing):
        ModelK3sDatastoreSettings.model_validate(values)


def test_k3s_datastore_a_window_shorter_than_the_age_bound_is_refused() -> None:
    with pytest.raises(ValueError, match="journal_window_seconds"):
        _settings(max_compaction_age_seconds=900, journal_window_seconds=899)


def test_k3s_datastore_the_contract_routes_and_schedules_the_condition() -> None:
    contract = yaml.safe_load((_NODE / "contract.yaml").read_text(encoding="utf-8"))
    topics = load_topics()
    for role in (
        "k3s_datastore_run_started",
        "k3s_datastore_run_completed",
        "k3s_datastore_run_failed",
    ):
        assert topics[role] in contract["externally_consumed_topics"]
    assert "k3s_datastore_requested" in contract["topics"]
    assert any(
        row["condition"] == CONDITION
        and row["operation"] == "k3s_datastore"
        and row["severity"] == "page"
        for row in contract["alarm_sources"]
    )
    assert "k3s-datastore" in SCHEDULABLE_VERBS


def _example_overlay(**changes: object) -> ModelLabAlarmOverlay:
    raw = yaml.safe_load((_NODE / "overlay.example.yaml").read_text(encoding="utf-8"))
    return ModelLabAlarmOverlay.model_validate(raw | changes)


def test_k3s_datastore_verb_refuses_an_overlay_without_the_block(
    capsys: pytest.CaptureFixture[str],
) -> None:
    overlay = _example_overlay(k3s_datastore=None)
    assert run_k3s_datastore("k3s-datastore", overlay=overlay) == 1
    assert "LAB-ALARM-REFUSED k3s_datastore" in capsys.readouterr().err


def test_k3s_datastore_verb_prints_the_reading_and_exits_by_outcome() -> None:
    overlay = _example_overlay()
    settings = overlay.k3s_datastore
    assert settings is not None
    assert isinstance(
        build_k3s_datastore_reader(overlay, settings), InMemoryK3sDatastoreReader
    )
    lines: list[str] = []
    code = run_k3s_datastore(
        "k3s-datastore-probe",
        overlay=overlay,
        handler=_Rig().handler,
        out=lines.append,
    )
    text = "".join(lines)
    assert code == 2
    assert "K3S-DATASTORE outcome=ALARM alarms=2" in text
    assert f"ALARM {_UNIT}/database-size: " in text


def _standin(tmp_path: Path, name: str, body: str) -> str:
    path = tmp_path / name
    path.write_text(f"#!/bin/sh\n{body}", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


def test_k3s_datastore_real_reader_runs_the_declared_prefix(tmp_path: Path) -> None:
    fixture = _FIXTURES / "k3s_compaction_broken.txt"
    prefix = _standin(
        tmp_path,
        "host",
        'case "$1" in\n'
        f"  stat) echo {_BROKEN_BYTES} ;;\n"
        f"  journalctl) cat {fixture} ;;\n"
        "  *) exit 9 ;;\n"
        "esac\n",
    )
    reader = SshK3sDatastoreReader((prefix,), _UNIT, "/var/lib/example/state.db")
    assert reader.read_compaction_journal(3600, 10) == _BROKEN
    assert reader.read_database_bytes(10) == _BROKEN_BYTES


def test_k3s_datastore_real_reader_an_empty_grep_is_no_lines(tmp_path: Path) -> None:
    prefix = _standin(tmp_path, "nomatch", "exit 1\n")
    reader = SshK3sDatastoreReader((prefix,), _UNIT, "/var/lib/example/state.db")
    assert reader.read_compaction_journal(3600, 10) == ""


def test_k3s_datastore_real_reader_names_what_it_could_not_read(
    tmp_path: Path,
) -> None:
    refusing = SshK3sDatastoreReader(
        (
            _standin(
                tmp_path, "refusing", 'echo "a password is required" >&2\nexit 1\n'
            ),
        ),
        _UNIT,
        "/var/lib/example/state.db",
    )
    with pytest.raises(K3sDatastoreUnreadableError, match="exited 1"):
        refusing.read_compaction_journal(3600, 10)
    with pytest.raises(K3sDatastoreUnreadableError, match="exited 1"):
        refusing.read_database_bytes(10)
    wordy = SshK3sDatastoreReader(
        (_standin(tmp_path, "wordy", "echo not-a-number\n"),),
        _UNIT,
        "/var/lib/example/state.db",
    )
    with pytest.raises(K3sDatastoreUnreadableError, match="byte count"):
        wordy.read_database_bytes(10)


def test_k3s_datastore_only_an_ssh_prefix_is_shell_quoted() -> None:
    remote = SshK3sDatastoreReader(
        ("ssh", "host", "sudo", "-n"), _UNIT, "/a b/state.db"
    )
    assert remote._argv(["stat", "-c", "%s", "/a b/state.db"])[-1] == "'/a b/state.db'"
    local = SshK3sDatastoreReader(("sudo", "-n"), _UNIT, "/a b/state.db")
    assert local._argv(["stat", "-c", "%s", "/a b/state.db"])[-1] == "/a b/state.db"
