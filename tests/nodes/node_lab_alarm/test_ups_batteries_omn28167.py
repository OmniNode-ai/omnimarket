# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Drive both UPS readings through the alarm verb, severity router and delivery (OMN-28167)."""

from __future__ import annotations

import argparse
import asyncio
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest
import yaml
from omnibase_core.types import JsonType

from omnimarket.handlers.overlay_store import declared_source
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.models.overlay_keys import ModelLabHostsTable
from omnimarket.nodes.node_lab_alarm import runtime_lab_alarm
from omnimarket.nodes.node_lab_alarm import runtime_lab_alarm_conditions as conditions
from omnimarket.nodes.node_lab_alarm.adapters import (
    condition_adapters,
    routed_delivery_adapters,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    SCHEDULABLE_VERBS,
    ModelLabAlarmOverlay,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.inmemory_adapters import (
    InMemoryAlarmChannel,
    InMemoryAlarmLedger,
    InMemoryDeliveryState,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import ModelDeliveryOverlay

pytestmark = pytest.mark.unit
_NODE = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes/node_lab_alarm"
_DELIVER = _NODE.parent / "node_lab_alarm_deliver_effect"
_UNITS = ("west", "east")


class _Watch:
    def __init__(self, patch: pytest.MonkeyPatch) -> None:
        raw = yaml.safe_load((_NODE / "overlay.example.yaml").read_text())
        raw["bus"]["backend"] = "runtime"
        raw["alarm_delivery"] = {"enabled": True}
        self.overlay = ModelLabAlarmOverlay.model_validate(raw)
        self.names: tuple[str, ...] = _UNITS
        self.targets: tuple[str, ...] = ("east", "spare", "west")
        self.status: dict[str, str | Exception] = {"west": "OL CHRG\n", "east": "OL"}
        self.calls: list[tuple[tuple[str, ...], float]] = []
        self.channel = InMemoryAlarmChannel()
        self.ledger = InMemoryAlarmLedger()
        self.state = InMemoryDeliveryState()
        delivery = ModelDeliveryOverlay.model_validate(
            yaml.safe_load((_DELIVER / "overlay.example.yaml").read_text())
        )
        parts = routed_delivery_adapters._Parts(
            self.channel, self.ledger, self.state, InMemoryDeliveryState()
        )
        patch.setattr(conditions, "load_delivery_overlay", lambda: delivery)
        patch.setitem(
            routed_delivery_adapters._PARTS_BUILDERS, "inmemory", lambda *_: parts
        )
        patch.setattr(
            declared_source,
            "resolve_declared_overlay_store",
            lambda *_args, **_kwargs: self.store(),
        )
        patch.setattr(conditions, "load_host_table", self.table)
        patch.setattr(condition_adapters, "run_command", self.run)

    def store(self) -> InMemoryOverlayStore:
        hosts: list[JsonType] = [
            {
                "name": name,
                "charge_low_percent": 20,
                "runtime_low_seconds": 100,
                "stop_seconds": 40,
            }
            for name in self.names
        ]
        store = InMemoryOverlayStore()
        asyncio.run(
            store.write_version(
                {"overlay_id": "nut_ups_limits", "document": {"hosts": hosts}}
            )
        )
        return store

    def table(self) -> ModelLabHostsTable:
        return ModelLabHostsTable.model_validate(
            {
                "hosts": [
                    {"name": name, "target": f"observer@{name}.invalid", "cap": 1}
                    for name in self.targets
                ]
            }
        )

    def run(
        self, argv: Sequence[str], timeout_seconds: float
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append((tuple(argv), timeout_seconds))
        name = argv[argv.index("--") + 1].split("@")[1].split(".")[0]
        value = self.status[name]
        if isinstance(value, Exception):
            raise value
        if value == "refused":
            return subprocess.CompletedProcess(argv, 1, "OL", "private diagnostic")
        return subprocess.CompletedProcess(argv, 0, value, "")

    def tick(self, verb: str = "ups-batteries") -> int:
        return conditions.run_condition_verb(verb, "none", overlay=self.overlay)

    @property
    def pages(self) -> list[str]:
        return [
            text
            for category, text in self.channel.posts
            if category == "lab-alarm" and "lab alarm cleared" not in text
        ]


@pytest.fixture
def watch(monkeypatch: pytest.MonkeyPatch) -> _Watch:
    return _Watch(monkeypatch)


def test_mains_reads_only_both_declared_units_and_stays_quiet(watch: _Watch) -> None:
    assert watch.tick() == 0
    settings = watch.overlay.ups_batteries
    assert settings is not None
    assert watch.calls == [
        (
            (
                "ssh",
                "-o",
                "BatchMode=yes",
                "--",
                f"observer@{name}.invalid",
                "upsc",
                "ups@localhost",
                "ups.status",
            ),
            settings.timeout_seconds,
        )
        for name in _UNITS
    ]
    assert watch.channel.posts == []
    assert watch.ledger.rows == []


@pytest.mark.parametrize("unit", _UNITS)
@pytest.mark.parametrize(
    ("flags", "reason"),
    [
        ("OB DISCHRG", "on battery"),
        ("LB OB", "low battery"),
        ("OB LB FSD", "forced shutdown"),
        ("FSD", "forced shutdown"),
        ("LB", "low battery"),
        ("refused", "status unreadable"),
    ],
)
def test_either_unit_pages_the_operator(
    watch: _Watch, unit: str, flags: str, reason: str
) -> None:
    watch.status[unit] = flags
    assert watch.tick() == 2
    [page] = watch.pages
    assert unit in page
    assert reason in page
    assert len(watch.calls) == 2
    [(_, row)] = watch.ledger.rows
    assert unit in row
    assert reason in row


@pytest.mark.parametrize(
    "fault",
    [
        "",
        "  ",
        "JOB",
        "UNKNOWN OLDER",
        "OL\nprivate diagnostic",
        "refused",
        OSError("private diagnostic"),
        ValueError("private diagnostic"),
        subprocess.TimeoutExpired("private diagnostic", 1),
    ],
)
def test_unreadable_first_unit_does_not_hide_the_second(
    watch: _Watch, fault: str | Exception, capsys: pytest.CaptureFixture[str]
) -> None:
    watch.status.update(west=fault, east="OB")
    assert watch.tick() == 2
    assert len(watch.pages) == 2
    assert any("west" in page and "unreadable" in page for page in watch.pages)
    assert any("east" in page and "on battery" in page for page in watch.pages)
    captured = capsys.readouterr()
    assert "private diagnostic" not in str(
        (watch.channel.posts, watch.ledger.rows, captured)
    )


def test_episodes_clear_independently_and_escalation_reaches_the_operator(
    watch: _Watch,
) -> None:
    watch.status.update(west="OB", east="OB")
    assert watch.tick() == 2
    assert watch.tick() == 2
    assert len(watch.pages) == 2
    for unit in _UNITS:
        assert sum(f"UPS {unit}: on battery" in page for page in watch.pages) == 1
    watch.status.update(west="OL", east="OB LB")
    assert watch.tick() == 2
    assert len(watch.pages) == 3
    assert "low battery" in watch.pages[-1]
    clears = [text for _, text in watch.channel.posts if "lab alarm cleared" in text]
    assert len(clears) == 1
    assert "west" in clears[0]
    watch.status.update(west="OB", east="OB LB")
    assert watch.tick() == 2
    assert len(watch.pages) == 4
    assert "west" in watch.pages[-1]
    watch.status.update(west="OL", east="OL")
    assert watch.tick() == 0
    watch.status["east"] = "FSD LB OB"
    assert watch.tick() == 2
    assert len(watch.pages) == 5
    assert "forced shutdown" in watch.pages[-1]


def test_missing_target_names_its_unit_and_still_reads_the_other(watch: _Watch) -> None:
    watch.targets = ("east",)
    assert watch.tick() == 2
    [page] = watch.pages
    assert "west" in page
    assert "unreadable" in page
    assert len(watch.calls) == 1


def test_inventory_short_or_unreadable_pages_instead_of_reporting_healthy(
    watch: _Watch,
) -> None:
    watch.names = ("west",)
    assert watch.tick() == 2
    assert len(watch.calls) == 1
    assert "inventory" in watch.pages[0]
    watch.names = ()
    assert watch.tick() == 2
    assert len(watch.calls) == 1


def test_probe_is_read_only_and_does_not_silence_the_next_alarm(watch: _Watch) -> None:
    watch.status["west"] = "OB"
    assert watch.tick("ups-batteries-probe") == 2
    assert len(watch.calls) == 2
    assert watch.channel.posts == []
    assert watch.ledger.rows == []
    assert watch.state.load() == {}
    assert watch.tick() == 2
    assert len(watch.pages) == 1


def test_unavailable_and_refused_receiver_are_named(
    watch: _Watch, capsys: pytest.CaptureFixture[str]
) -> None:
    watch.status["east"] = "OB"
    watch.channel.refuse = "no destination"
    assert watch.tick() == 2
    assert "delivery-failed" in capsys.readouterr().err
    watch.overlay = watch.overlay.model_copy(update={"alarm_delivery": None})
    assert watch.tick() == 2
    assert "delivery-unavailable" in capsys.readouterr().err


def test_scheduled_verb_reports_the_declared_event_chain(
    watch: _Watch, capsys: pytest.CaptureFixture[str]
) -> None:
    contract = yaml.safe_load((_NODE / "contract.yaml").read_text())
    assert {"ups-batteries", "ups-batteries-probe"} <= set(conditions.CONDITION_VERBS)
    assert "ups-batteries" in SCHEDULABLE_VERBS
    assert "ups-batteries" in (watch.overlay.condition_schedules or {})
    assert any(row["operation"] == "ups_batteries" for row in contract["cli_handlers"])
    for status, terminal, code in (("OL", "completed", 0), ("OB", "failed", 2)):
        watch.status["east"] = status
        assert watch.tick() == code
        captured = capsys.readouterr()
        assert captured.err == ""
        if status == "OB":
            assert "UPS-BATTERIES outcome=ALARM alarms=1" in captured.out
            assert "ALARM UPS east: on battery" in captured.out
            assert "DELIVERY " in captured.out
            assert "channel=delivered ledger=delivered" in captured.out
        else:
            assert "UPS-BATTERIES outcome=OK alarms=0" in captured.out
            assert "ALARM " not in captured.out
        events = [
            line.split()
            for line in captured.out.splitlines()
            if line.startswith("EVENT ")
        ]
        topics = [
            contract["topics"][f"ups_batteries_run_{part}"]
            for part in ("started", terminal)
        ]
        assert [words[1] for words in events] == [f"topic={topic}" for topic in topics]
        assert events[0][2] == events[1][2]
        assert set(topics) <= set(contract["externally_consumed_topics"])


def test_unreadable_sample_cannot_clear_an_outage(watch: _Watch) -> None:
    watch.status["west"] = "OB"
    assert watch.tick() == 2
    watch.status["west"] = ""
    assert watch.tick() == 2
    assert len(watch.pages) == 2
    assert len(watch.channel.posts) == 2
    watch.status["west"] = "OB"
    assert watch.tick() == 2
    assert len(watch.pages) == 2
    assert "lab alarm cleared" in watch.channel.posts[-1][1]
    assert "unreadable" in watch.channel.posts[-1][1]


def test_unread_host_table_still_names_both_units(watch: _Watch) -> None:
    watch.targets = ()
    assert watch.tick() == 2
    assert watch.calls == []
    assert len(watch.pages) == 2
    for unit in _UNITS:
        assert any(unit in page and "unreadable" in page for page in watch.pages)


def test_delivery_error_never_looks_like_a_completed_run(
    watch: _Watch, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken_state() -> None:
        raise OSError("private diagnostic")

    monkeypatch.setattr(watch.state, "load", broken_state)
    assert watch.tick() == 2
    captured = capsys.readouterr()
    assert "delivery-unavailable:OSError" in captured.err
    assert "private diagnostic" not in str(captured)
    assert "ups-batteries-failed" in captured.out


def test_probe_never_opens_the_receivers_and_the_cli_dispatches_both_verbs(
    watch: _Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime_lab_alarm, "load_overlay", lambda: watch.overlay)
    watch.status["east"] = "OB"
    assert runtime_lab_alarm.main(["ups-batteries"]) == 2
    assert len(watch.pages) == 1
    monkeypatch.setattr(
        conditions,
        "load_delivery_overlay",
        lambda: pytest.fail("probe opened delivery"),
    )
    watch.status["west"] = "LB"
    assert runtime_lab_alarm.main(["ups-batteries-probe"]) == 2
    assert len(watch.calls) == 4
    assert len(watch.pages) == 1


def test_inmemory_does_not_read_the_lab_and_missing_settings_refuse(
    watch: _Watch, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(watch, "store", lambda: pytest.fail("opened settings"))
    monkeypatch.setattr(
        conditions, "load_host_table", lambda: pytest.fail("opened lab table")
    )
    watch.overlay = watch.overlay.model_copy(
        update={"bus": watch.overlay.bus.model_copy(update={"backend": "inmemory"})}
    )
    assert watch.tick("ups-batteries-probe") == 2
    assert watch.calls == []
    watch.overlay = watch.overlay.model_copy(update={"ups_batteries": None})
    assert watch.tick() == 1
    assert "no ups_batteries block" in capsys.readouterr().err


def test_receiver_setup_failure_still_reads_and_reports_both_batteries(
    watch: _Watch, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def unavailable() -> None:
        raise ValueError("private diagnostic")

    watch.status.update(west="LB", east="OB")
    monkeypatch.setattr(conditions, "load_delivery_overlay", unavailable)
    assert watch.tick() == 2
    assert len(watch.calls) == 2
    captured = capsys.readouterr()
    assert "ALARM UPS west: low battery" in captured.out
    assert "ALARM UPS east: on battery" in captured.out
    assert "ups-batteries-failed" in captured.out
    assert "delivery-unavailable:ValueError" in captured.err
    assert "private diagnostic" not in str(captured)


def test_inventory_recovery_does_not_require_the_other_alarm_to_clear(
    watch: _Watch,
) -> None:
    watch.names = ("west",)
    watch.status["west"] = "OB"
    assert watch.tick() == 2
    assert len(watch.pages) == 2
    watch.names = _UNITS
    assert watch.tick() == 2
    assert len(watch.pages) == 2
    assert "lab alarm cleared" in watch.channel.posts[-1][1]
    assert "inventory" in watch.channel.posts[-1][1]
    watch.names = ("west",)
    assert watch.tick() == 2
    assert len(watch.pages) == 3
    assert "inventory" in watch.pages[-1]


def test_inventory_read_failure_pages_without_opening_the_host_table(
    watch: _Watch, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def unavailable() -> None:
        raise OSError("private diagnostic")

    monkeypatch.setattr(watch, "store", unavailable)
    monkeypatch.setattr(
        conditions, "load_host_table", lambda: pytest.fail("opened lab table")
    )
    assert watch.tick() == 2
    assert watch.calls == []
    [page] = watch.pages
    assert "inventory" in page
    assert "private diagnostic" not in str(
        (page, watch.ledger.rows, capsys.readouterr())
    )


def test_condition_cli_retains_all_registered_verbs(watch: _Watch) -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="verb")
    conditions.add_condition_parsers(sub)
    assert set(sub.choices) == set(conditions.CONDITION_VERBS)
    for verb in conditions.CONDITION_VERBS:
        parsed = parser.parse_args([verb])
        assert parsed.verb == verb
        assert parsed.fault == "none"


def test_probe_result_carries_each_units_evidence_in_declared_order(
    watch: _Watch,
) -> None:
    from omnimarket.nodes.node_host_installer_net_units.handlers.handler_net_units import (
        read_low_battery,
    )
    from omnimarket.nodes.node_lab_alarm.handlers.handler_ups_batteries import (
        HandlerUpsBatteries,
        load_rule,
    )
    from omnimarket.nodes.node_lab_alarm.models.model_ups_batteries import (
        ModelUpsBatteriesCommand,
    )

    watch.status.update(west="OB", east="LB")
    rule, _ = load_rule()
    handler = HandlerUpsBatteries(
        rule=rule,
        timeout_seconds=7,
        inventory=read_low_battery,
        table_source=watch.table,
        run=watch.run,
        delivery=lambda: pytest.fail("probe opened delivery"),
    )
    reading = handler.handle(
        ModelUpsBatteriesCommand(correlation_id="check-both", write=False)
    ).reading
    assert reading.correlation_id == "check-both"
    assert not reading.write
    assert reading.evidence == "UPS west: on battery; UPS east: low battery"
    assert [timeout for _, timeout in watch.calls] == [7, 7]


@pytest.mark.parametrize(
    ("field", "value"),
    [("timeout_seconds", 0), ("minimum_units", 0), ("status_command", ())],
)
def test_an_empty_limit_is_refused(field: str, value: object) -> None:
    """A zero bound or an empty command would leave a battery unread."""
    from omnimarket.nodes.node_lab_alarm.models.model_ups_batteries import (
        ModelUpsBatteriesRule,
    )
    from omnimarket.nodes.node_lab_alarm.overlay import ModelUpsBatteriesSettings

    model = (
        ModelUpsBatteriesSettings
        if field == "timeout_seconds"
        else ModelUpsBatteriesRule
    )
    valid: dict[str, object] = (
        {"timeout_seconds": 1}
        if field == "timeout_seconds"
        else {"minimum_units": 2, "status_command": ("upsc",)}
    )
    model.model_validate(valid)
    with pytest.raises(ValueError, match=field):
        model.model_validate(valid | {field: value})
