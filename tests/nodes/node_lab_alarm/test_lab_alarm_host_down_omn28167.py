# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host-down condition: a lab host that stops answering raises an alarm that reaches a person (OMN-28167).

The observer probes every available row of the lab host table itself, so the verdict depends on no other
machine's monitoring, and the same verb runs on any number of observers.
"""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.models.overlay_keys import ModelLabHostsTable
from omnimarket.nodes.node_host_down_compute.handlers.handler_host_down import (
    HandlerHostDown,
)
from omnimarket.nodes.node_lab_alarm.adapters.inmemory_adapters import (
    InMemoryGrowthStreaks,
)
from omnimarket.nodes.node_lab_alarm.adapters.runtime_adapters import (
    FileGrowthStreaks,
    SshConfigAddress,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_host_down_alarm import (
    CONDITION,
    HandlerHostDownAlarm,
    events_for,
    load_topics,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_host_down import (
    EnumHostDownAlarmOutcome,
    ModelHostDownAlarmCommand,
    ModelHostDownAlarmResult,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    SCHEDULABLE_VERBS,
    ModelHostDownAlarmSettings,
    ModelLabAlarmOverlay,
)
from omnimarket.nodes.node_lab_alarm.runtime_lab_alarm_conditions import (
    _HOST_DOWN_PORTS,
    CONDITION_VERBS,
    run_host_down,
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
_DELIVER = _NODE.parent / "node_lab_alarm_deliver_effect"
_START = datetime(2026, 11, 12, 5, 0, tzinfo=UTC)
_BOUND = 300
_HOSTS = ("lab-host-a", "lab-host-b", "lab-host-c")


def _table(names: tuple[str, ...] = _HOSTS) -> ModelLabHostsTable:
    rows = [
        {"name": name, "target": f"user@{name}.invalid", "cap": 1} for name in names
    ]
    rows.append(
        {
            "name": "lab-host-off",
            "target": "lab-host-off.invalid",
            "cap": 1,
            "available": False,
            "unavailable_reason": "out of the pool",
        }
    )
    return ModelLabHostsTable.model_validate({"hosts": rows})


class _Prober:
    def __init__(self) -> None:
        self.silent: set[str] = set()
        self.unrunnable: set[str] = set()
        self.probed: list[tuple[str, str, int]] = []

    def probe(
        self, host_name: str, address: str, port: int, timeout_s: float
    ) -> bool | None:
        self.probed.append((host_name, address, port))
        if host_name in self.unrunnable:
            return None
        return host_name not in self.silent


class _Rig:
    def __init__(self, *, deliver: bool = True, observer: str = "observer-1") -> None:
        self.now = _START
        self.prober = _Prober()
        #: What the local ssh config answers for a table target.
        self.addresses: dict[str, str] = {}
        self.failures = InMemoryGrowthStreaks()
        self.channel = InMemoryAlarmChannel()
        self.ledger = InMemoryAlarmLedger()
        self.table: ModelLabHostsTable | None = _table()
        delivery = HandlerLabAlarmDeliver(
            overlay=ModelDeliveryOverlay.model_validate(
                yaml.safe_load(
                    (_DELIVER / "overlay.example.yaml").read_text(encoding="utf-8")
                )
            ),
            channel=self.channel,
            ledger=self.ledger,
            state=InMemoryDeliveryState(),
            clock=lambda: self.now,
        )
        self.handler = HandlerHostDownAlarm(
            settings=ModelHostDownAlarmSettings(
                probe_port=22,
                probe_timeout_seconds=3,
                down_after_seconds=_BOUND,
                unknown_when_no_host_answers=True,
                state_path=".onex_state/lab-alarm/host-down-failures.json",
            ),
            table_source=self._read_table,
            compute=HandlerHostDown(),
            prober=self.prober,
            address_of=self._address_of,
            failures=self.failures,
            delivery=delivery if deliver else None,
            observer=observer,
            clock=lambda: self.now,
        )

    def _address_of(self, target: str) -> str:
        if target in self.addresses:
            return self.addresses[target]
        raise OSError("no address is configured for this alias")

    def _read_table(self) -> ModelLabHostsTable:
        if self.table is None:
            raise OSError("the host table is not on this host")
        return self.table

    def tick(self, *, after: int = 0, write: bool = True) -> ModelHostDownAlarmResult:
        self.now += timedelta(seconds=after)
        return self.handler.handle(
            ModelHostDownAlarmCommand(correlation_id="h-1", write=write)
        )


def test_every_host_answering_reads_ok_and_skips_unavailable_rows() -> None:
    rig = _Rig()
    result = rig.tick()
    assert result.outcome is EnumHostDownAlarmOutcome.OK
    assert result.answered == _HOSTS
    assert [name for name, _, _ in rig.prober.probed] == list(_HOSTS)
    assert rig.prober.probed[0][1:] == ("lab-host-a.invalid", 22)
    assert rig.channel.posts == []


def test_a_silent_host_alarms_at_the_bound_once_and_clears_when_it_answers() -> None:
    rig = _Rig()
    rig.prober.silent = {"lab-host-b"}
    first = rig.tick()
    assert first.outcome is EnumHostDownAlarmOutcome.OK
    assert first.reasons == ("waiting:lab-host-b",)
    assert rig.channel.posts == []
    at_bound = rig.tick(after=_BOUND)
    assert at_bound.outcome is EnumHostDownAlarmOutcome.ALARM
    [alarm] = at_bound.alarms
    assert alarm.startswith("lab-host-b: ")
    assert "observer-1" in alarm
    assert at_bound.delivery == (
        f"{CONDITION}:lab-host-b channel=delivered ledger=delivered",
    )
    rig.tick(after=60)
    assert len(rig.channel.posts) == 1, "one post per episode"
    rig.prober.silent = set()
    assert rig.tick(after=60).outcome is EnumHostDownAlarmOutcome.OK
    assert rig.failures.streaks == {}
    rig.prober.silent = {"lab-host-b"}
    rig.tick(after=60)
    rig.tick(after=_BOUND)
    assert len(rig.channel.posts) == 2, "a new episode posts again"


def test_an_unreadable_host_table_is_itself_an_alarm() -> None:
    rig = _Rig()
    rig.table = None
    result = rig.tick()
    assert result.outcome is EnumHostDownAlarmOutcome.ALARM
    assert result.alarms[0].startswith("lab-host-table: ")
    assert len(rig.channel.posts) == 1


def test_an_observer_that_reaches_no_host_alarms_about_itself_not_every_host() -> None:
    rig = _Rig()
    rig.prober.silent = set(_HOSTS)
    assert rig.tick().outcome is EnumHostDownAlarmOutcome.OK
    result = rig.tick(after=_BOUND)
    assert result.outcome is EnumHostDownAlarmOutcome.ALARM
    [alarm] = result.alarms
    assert alarm.startswith("observer:observer-1: ")


def test_a_probe_that_cannot_run_is_indeterminate_not_ok() -> None:
    rig = _Rig()
    rig.prober.unrunnable = {"lab-host-c"}
    result = rig.tick()
    assert result.outcome is EnumHostDownAlarmOutcome.INDETERMINATE
    assert "unmeasured:lab-host-c" in result.reasons


def test_a_probe_run_keeps_no_state_and_delivers_nothing() -> None:
    rig = _Rig()
    rig.prober.silent = {"lab-host-b"}
    rig.tick(write=False)
    assert rig.failures.streaks == {}
    assert rig.channel.posts == []


def test_a_down_host_with_no_delivery_wired_fails_loudly() -> None:
    rig = _Rig(deliver=False)
    rig.prober.silent = {"lab-host-b"}
    rig.tick()
    result = rig.tick(after=_BOUND)
    assert "delivery-unavailable:no-destination" in result.failure


def test_the_chain_topics_are_declared_and_the_verb_is_schedulable() -> None:
    rig = _Rig()
    rig.prober.silent = {"lab-host-b"}
    rig.tick()
    result = rig.tick(after=_BOUND)
    topics = load_topics()
    contract = yaml.safe_load((_NODE / "contract.yaml").read_text(encoding="utf-8"))
    emitted = [t for t, _ in events_for(result, topics)]
    assert emitted == [
        topics["host_down_run_started"],
        topics["host_down_run_failed"],
    ]
    assert set(emitted) <= set(contract["externally_consumed_topics"])
    assert {"host-down", "host-down-probe"} <= set(CONDITION_VERBS)
    assert "host-down" in SCHEDULABLE_VERBS


def test_the_verb_exits_with_the_alarm_code_and_refuses_without_its_settings(
    capsys: pytest.CaptureFixture[str],
) -> None:
    raw = yaml.safe_load((_NODE / "overlay.example.yaml").read_text(encoding="utf-8"))
    overlay = ModelLabAlarmOverlay.model_validate(raw)
    rig = _Rig()
    rig.prober.silent = {"lab-host-b"}
    rig.tick()
    rig.now += timedelta(seconds=_BOUND)
    lines: list[str] = []
    code = run_host_down(
        "host-down", overlay=overlay, handler=rig.handler, out=lines.append
    )
    assert code == 2
    assert any(line.startswith("HOST-DOWN outcome=ALARM") for line in lines)
    del raw["host_down"]
    assert (
        run_host_down("host-down", overlay=ModelLabAlarmOverlay.model_validate(raw))
        == 1
    )
    assert "no host_down block" in capsys.readouterr().err


def test_the_backend_chooses_where_the_failure_times_are_kept(tmp_path: Path) -> None:
    """Only the runtime backend keeps a silent host's first failure on disk, so it survives between runs."""
    settings = ModelHostDownAlarmSettings(
        probe_port=22,
        probe_timeout_seconds=1,
        down_after_seconds=_BOUND,
        unknown_when_no_host_answers=True,
        state_path=str(tmp_path / "streaks.json"),
    )
    assert isinstance(_HOST_DOWN_PORTS["runtime"](settings)[2], FileGrowthStreaks)
    assert isinstance(_HOST_DOWN_PORTS["inmemory"](settings)[2], InMemoryGrowthStreaks)


def test_the_probe_dials_the_address_the_ssh_config_gives_the_table_target() -> None:
    """A table target is an ssh alias, which does not resolve as a name on most observers."""
    rig = _Rig()
    rig.addresses["user@lab-host-a.invalid"] = "resolved-a.invalid"
    rig.tick()
    dialled = {name: address for name, address, _ in rig.prober.probed}
    assert dialled["lab-host-a"] == "resolved-a.invalid"
    # A target with no answer from the config is dialled by the name it carries, never skipped.
    assert dialled["lab-host-b"] == "lab-host-b.invalid"


def test_the_ssh_config_address_is_read_without_dialling() -> None:
    calls: list[list[str]] = []

    def run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(
            argv, 0, stdout="user someone\nhostname resolved-a.invalid\nport 22\n"
        )

    assert SshConfigAddress(3, run=run)("user@alias-a") == "resolved-a.invalid"
    assert calls == [["ssh", "-G", "--", "user@alias-a"]]


def test_an_ssh_config_answer_with_no_hostname_is_refused() -> None:
    def run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, stdout="port 22\n")

    with pytest.raises(OSError, match="no hostname"):
        SshConfigAddress(3, run=run)("alias-a")
