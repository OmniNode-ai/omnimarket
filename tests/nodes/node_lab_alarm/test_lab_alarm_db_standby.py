# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The db-standby condition: a stopped or lagging standby and a piling slot alarm (OMN-28366)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import cast, get_args
from urllib.parse import unquote, urlsplit

import pytest

from omnimarket.nodes.node_lab_alarm.adapters.db_standby_adapters import (
    InMemoryDbPrimaryReader,
    InMemoryDbStandbySettings,
    PostgresDbPrimaryReader,
)
from omnimarket.nodes.node_lab_alarm.adapters.inmemory_adapters import (
    InMemoryGrowthStreaks,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_db_standby import (
    HandlerDbStandby,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_db_standby import (
    EnumDbStandbyOutcome,
    ModelDbPrimaryReading,
    ModelDbSlotReading,
    ModelDbStandbyCommand,
    ModelDbStandbyResult,
    ModelDbStandbySettings,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    ModelAlarmBackend,
    ModelLabAlarmOverlay,
)
from omnimarket.nodes.node_lab_alarm.protocols import DbStandbyUnreadableError
from omnimarket.nodes.node_lab_alarm.runtime_lab_alarm_db_standby import (
    ModelDbStandbyPorts,
    db_standby_ports,
    run_db_standby,
)
from omnimarket.projection import postgres_read_database

pytestmark = pytest.mark.unit

_SLOT = "example_standby"


def _settings(persist_runs: int = 2) -> ModelDbStandbySettings:
    return ModelDbStandbySettings(
        host="example-primary",
        port=5432,
        database="example",
        db_user="example_reader",
        password_ref="EXAMPLE_PASSWORD_REF",
        slot_name=_SLOT,
        max_behind_bytes=1000,
        max_retained_wal_bytes=5000,
        connect_timeout_seconds=5,
        persist_runs=persist_runs,
        streak_path="example-streaks.json",
    )


def _slot(
    name: str = _SLOT,
    *,
    active: bool = True,
    wal_status: str | None = "reserved",
    retained: int | None = 10,
    replay: int | None = 10,
) -> ModelDbSlotReading:
    return ModelDbSlotReading(
        slot_name=name,
        active=active,
        wal_status=wal_status,
        retained_bytes=retained,
        replay_behind_bytes=replay,
    )


def _reading(
    *slots: ModelDbSlotReading,
    bound: int | None = 10_000,
    in_recovery: bool = False,
) -> ModelDbPrimaryReading:
    return ModelDbPrimaryReading(
        in_recovery=in_recovery, slot_wal_keep_bytes=bound, slots=slots
    )


class _Rig:
    def __init__(
        self, reading: ModelDbPrimaryReading | None, persist_runs: int = 2
    ) -> None:
        self.streaks = InMemoryGrowthStreaks()
        self.reader = InMemoryDbPrimaryReader(reading)
        self.handler = HandlerDbStandby(
            settings_source=InMemoryDbStandbySettings(_settings(persist_runs)),
            reader=self.reader,
            streaks=lambda _path: self.streaks,
            delivery=None,
        )

    def run(self, write: bool = True) -> ModelDbStandbyResult:
        return self.handler.handle(
            ModelDbStandbyCommand(correlation_id="t", write=write)
        )


def test_a_connected_near_standby_is_ok() -> None:
    result = _Rig(_reading(_slot())).run()
    assert result.outcome is EnumDbStandbyOutcome.OK
    assert result.alarms == ()


@pytest.mark.parametrize(
    ("reading", "subject", "says"),
    [
        (_reading(), f"standby:{_SLOT}", "no replication slot"),
        (
            _reading(_slot(active=False, replay=None)),
            f"standby:{_SLOT}",
            "not connected",
        ),
        (_reading(_slot(retained=1001)), f"standby:{_SLOT}", "behind"),
        (_reading(_slot(retained=10, replay=1001)), f"standby:{_SLOT}", "behind"),
        (_reading(_slot(wal_status="lost")), f"standby:{_SLOT}", "copied again"),
        (_reading(_slot(wal_status="unreserved")), f"standby:{_SLOT}", "copied again"),
        (
            _reading(_slot(), _slot("orphan", active=False, retained=5001)),
            "retained-wal:orphan",
            "fill the primary's disk",
        ),
        (_reading(_slot(), bound=None), "wal-bound", "unbounded"),
    ],
)
def test_each_breach_alarms_only_after_it_persists(
    reading: ModelDbPrimaryReading, subject: str, says: str
) -> None:
    rig = _Rig(reading)
    first = rig.run()
    assert first.outcome is EnumDbStandbyOutcome.OK
    assert any(r.startswith(f"waiting:{subject}:") for r in first.reasons)
    second = rig.run()
    assert second.outcome is EnumDbStandbyOutcome.ALARM
    (line,) = [a for a in second.alarms if a.startswith(f"{subject}: ")]
    assert says in line


def test_a_recovered_standby_forgets_its_streak() -> None:
    rig = _Rig(_reading(_slot(active=False)))
    rig.run()
    rig.reader.reading = _reading(_slot())
    assert rig.run().outcome is EnumDbStandbyOutcome.OK
    rig.reader.reading = _reading(_slot(active=False))
    assert rig.run().outcome is EnumDbStandbyOutcome.OK


def test_a_probe_keeps_no_streak() -> None:
    rig = _Rig(_reading(_slot(active=False)), persist_runs=2)
    rig.run(write=False)
    assert rig.streaks.load() == {}


@pytest.mark.parametrize("reading", [None, _reading(in_recovery=True)])
def test_an_unread_primary_is_indeterminate(
    reading: ModelDbPrimaryReading | None,
) -> None:
    result = _Rig(reading).run()
    assert result.outcome is EnumDbStandbyOutcome.INDETERMINATE
    assert result.alarms == ()


def test_absent_settings_are_indeterminate_and_exit_3() -> None:
    ports = ModelDbStandbyPorts(
        InMemoryDbStandbySettings(),
        InMemoryDbPrimaryReader(_reading(_slot())),
        lambda _path: InMemoryGrowthStreaks(),
    )
    lines: list[str] = []
    code = run_db_standby("db-standby", ports=ports, delivery=None, out=lines.append)
    assert code == 3
    assert any("settings-unreadable" in line for line in lines)


def test_the_verb_exits_2_on_alarm_and_names_the_subject() -> None:
    ports = ModelDbStandbyPorts(
        InMemoryDbStandbySettings(_settings(persist_runs=1)),
        InMemoryDbPrimaryReader(_reading(_slot(active=False))),
        lambda _path: InMemoryGrowthStreaks(),
    )
    lines: list[str] = []
    code = run_db_standby("db-standby", ports=ports, delivery=None, out=lines.append)
    assert code == 2
    assert any(line.startswith(f"ALARM standby:{_SLOT}: ") for line in lines)


def test_the_limits_are_settable_one_at_a_time() -> None:
    """Every settings-store key of the record validates against the record's own model."""
    from omnimarket.handlers.settings.settings_cli import _declared

    keys = {s.key for s in _declared() if s.overlay_id == "node_lab_alarm_db_standby"}
    assert keys == {"standby", "max_behind_bytes", "max_retained_wal_bytes"}


@pytest.mark.parametrize(
    "backend", get_args(ModelAlarmBackend.model_fields["backend"].annotation)
)
def test_every_declared_backend_has_its_adapters(backend: str) -> None:
    overlay = SimpleNamespace(bus=SimpleNamespace(backend=backend))
    source = db_standby_ports(cast(ModelLabAlarmOverlay, overlay)).settings_source
    assert isinstance(source, InMemoryDbStandbySettings) is (backend == "inmemory")


def test_a_password_with_url_characters_reaches_the_connector_quoted_and_never_the_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dialled: list[str] = []

    def refuse(dsn: str, *, connect_timeout: int) -> None:
        dialled.append(dsn)
        raise OSError(dsn)

    monkeypatch.setenv("EXAMPLE_PASSWORD_REF", "a/b@c:d")
    monkeypatch.setattr(postgres_read_database, "connect_read_only", refuse)
    with pytest.raises(DbStandbyUnreadableError) as caught:
        PostgresDbPrimaryReader().read(_settings())
    assert urlsplit(dialled[0]).hostname == "example-primary"
    assert unquote(urlsplit(dialled[0]).password or "") == "a/b@c:d"
    assert "a/b" not in str(caught.value)
    assert "a%2Fb" not in str(caught.value)
