# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The dlq-depth condition of node_lab_alarm (OMN-24939): arrivals in any dead-letter topic alarm.

The counting and the bound are the infrastructure package's dead-letter monitor; these tests run it for real over an
in-memory transport, so the seam between the monitor and the alarm delivery is exercised.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from omnibase_infra.nodes.node_dlq_depth_monitor_effect.handlers.handler_dlq_depth_monitor import (
    HandlerDlqDepthMonitor,
)

from omnimarket.models.lab_alarm_delivery import ModelLabAlarmDeliveryRequest
from omnimarket.nodes.node_lab_alarm import runtime_lab_alarm_conditions
from omnimarket.nodes.node_lab_alarm.handlers.alarm_route import (
    GatedAlarmChannel,
    HandlerAlarmSeverityRoute,
    load_alarm_severity_table,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_alarm_digest import (
    HandlerAlarmDigest,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_dlq_depth import (
    CONDITION,
    HandlerDlqDepth,
    InMemoryDlqTransport,
    LaneDlqTransport,
    ModelDlqDepthBounds,
    dlq_transport_for,
    load_bounds,
    run_tick,
)
from omnimarket.nodes.node_lab_alarm.models.model_alarm_severity import (
    EnumAlarmSeverity,
    ModelAlarmDigestCommand,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_dlq_depth import (
    EnumDlqDepthOutcome,
    ModelDlqDepthCommand,
    ModelDlqDepthResult,
)
from omnimarket.nodes.node_lab_alarm.overlay import ModelAlarmBackend
from omnimarket.nodes.node_lab_alarm.runtime_lab_alarm import main
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.inmemory_adapters import (
    InMemoryAlarmChannel,
    InMemoryAlarmLedger,
    InMemoryDeliveryState,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver import (
    HandlerLabAlarmDeliver,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import ModelDeliveryOverlay

_NODES = Path(__file__).resolve().parents[3] / "src" / "omnimarket" / "nodes"
_NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
_QUARANTINE = "onex.dlq.example.quarantine.v1"
_OTHER = "onex.dlq.example.other.v1"


def _bounds(**over: object) -> ModelDlqDepthBounds:
    return load_bounds().model_copy(update=over)


class _Depth:
    def queued(self) -> int | None:
        return 0


class _Rig:
    """The real monitor and the real delivery over in-memory broker, channel and ledger."""

    def __init__(
        self, transport: InMemoryDlqTransport, *, deliver: bool = True, **bounds: object
    ) -> None:
        self.transport = transport
        self.channel = InMemoryAlarmChannel()
        self.ledger = InMemoryAlarmLedger()
        gate = GatedAlarmChannel(self.channel)
        delivery = HandlerAlarmSeverityRoute(
            table=load_alarm_severity_table(),
            gate=gate,
            channel=self.channel,
            inner=HandlerLabAlarmDeliver(
                overlay=ModelDeliveryOverlay.model_validate(
                    yaml.safe_load(
                        (
                            _NODES
                            / "node_lab_alarm_deliver_effect"
                            / "overlay.example.yaml"
                        ).read_text(encoding="utf-8")
                    )
                ),
                channel=gate,
                ledger=self.ledger,
                state=InMemoryDeliveryState(),
                clock=lambda: _NOW,
            ),
            digest=InMemoryDeliveryState(),
            clock=lambda: _NOW,
        )
        self.handler = HandlerDlqDepth(
            monitor=HandlerDlqDepthMonitor(
                transport=transport, kill_switch_disabled=False
            ),
            transport=transport,
            bounds=_bounds(**bounds),
            delivery=delivery if deliver else None,
        )

    def run(self, *, write: bool = True) -> ModelDlqDepthResult:
        return self.handler.handle(
            ModelDlqDepthCommand(correlation_id="dlq-1", write=write)
        )


def test_alarm_fix_cause_dlq_depth_is_a_declared_fix_cause_source() -> None:
    table = load_alarm_severity_table()
    source = next(
        s for s in table.of(EnumAlarmSeverity.FIX_CAUSE) if s.condition == CONDITION
    )
    assert source.operation == "dlq_depth"
    assert source.cause


def test_alarm_fix_cause_dlq_depth_is_listed_in_the_status_row() -> None:
    ledger = InMemoryAlarmLedger()
    delivery = ModelDeliveryOverlay.model_validate(
        yaml.safe_load(
            (
                _NODES / "node_lab_alarm_deliver_effect" / "overlay.example.yaml"
            ).read_text(encoding="utf-8")
        )
    )
    digest = HandlerAlarmDigest(
        table=load_alarm_severity_table(),
        channel=InMemoryAlarmChannel(),
        ledger=ledger,
        digest=InMemoryDeliveryState(),
        capture_depth=_Depth(),
        lane=delivery.ledger.lane,
        actor=delivery.ledger.actor,
        request_namespace=delivery.ledger.request_namespace,
        clock=lambda: _NOW,
    )
    digest.handle(ModelAlarmDigestCommand(correlation_id="d1"))
    (row,) = [row for _, row in ledger.rows if " | STATUS | " in row]
    assert CONDITION in row
    assert "arriving in a dead-letter topic" in row


def test_alarm_fix_cause_dlq_depth_arrivals_alarm_once_and_clear() -> None:
    rig = _Rig(InMemoryDlqTransport({_QUARANTINE: (40, 3), _OTHER: (7, 0)}))
    result = rig.run()
    assert result.outcome is EnumDlqDepthOutcome.ALARM
    assert result.alarms == (
        f"{_QUARANTINE}: 3 record(s) in 1800s (bound 0), 40 retained",
    )
    assert len(rig.channel.posts) == 1
    rig.run()
    assert len(rig.channel.posts) == 1
    rig.transport.topics = {_QUARANTINE: (40, 0), _OTHER: (7, 0)}
    assert rig.run().outcome is EnumDlqDepthOutcome.OK
    assert len(rig.channel.posts) == 2


def test_dlq_depth_standing_records_with_no_arrival_read_ok() -> None:
    result = _Rig(InMemoryDlqTransport({_QUARANTINE: (8_000_000, 0)})).run()
    assert result.outcome is EnumDlqDepthOutcome.OK
    assert result.topics_read == 1
    assert result.failure == ""


def test_dlq_depth_the_bound_is_the_declared_one() -> None:
    rig = _Rig(InMemoryDlqTransport({_QUARANTINE: (9, 3)}), max_arrivals_per_window=3)
    assert rig.run().outcome is EnumDlqDepthOutcome.OK


def test_dlq_depth_only_topics_of_the_prefix_are_judged() -> None:
    result = _Rig(
        InMemoryDlqTransport({"onex.evt.example.v1": (9, 9), _OTHER: (1, 0)})
    ).run()
    assert result.outcome is EnumDlqDepthOutcome.OK
    assert result.topics_read == 1


@pytest.mark.parametrize(
    ("transport", "reason"),
    [
        (InMemoryDlqTransport({}), "no-dead-letter-topic"),
        (InMemoryDlqTransport({"onex.evt.example.v1": (1, 1)}), "no-dead-letter-topic"),
        (
            InMemoryDlqTransport({_OTHER: (1, 0), _QUARANTINE: None}),
            "unreadable:partial",
        ),
        (
            InMemoryDlqTransport(
                {_OTHER: (1, 0)}, error=ConnectionError("secret-host")
            ),
            "unreadable:ConnectionError",
        ),
    ],
)
def test_dlq_depth_what_was_not_read_is_never_ok(
    transport: InMemoryDlqTransport, reason: str
) -> None:
    rig = _Rig(transport)
    result = rig.run()
    assert result.outcome is EnumDlqDepthOutcome.INDETERMINATE
    assert result.reasons == (reason,)
    assert "secret-host" not in result.model_dump_json()


def test_dlq_depth_a_breach_alarms_although_another_topic_is_unread() -> None:
    result = _Rig(InMemoryDlqTransport({_OTHER: (1, 1), _QUARANTINE: None})).run()
    assert result.outcome is EnumDlqDepthOutcome.ALARM


def test_dlq_depth_a_broker_that_answers_too_late_is_indeterminate() -> None:
    class _Slow(InMemoryDlqTransport):
        async def list_topics(self) -> Sequence[str]:
            await asyncio.sleep(5)
            return await super().list_topics()

    result = _Rig(_Slow({_OTHER: (1, 0)}), timeout_seconds=0.05).run()
    assert result.reasons == ("unreadable:TimeoutError",)


def test_dlq_depth_an_unread_run_does_not_clear_an_open_alarm() -> None:
    rig = _Rig(InMemoryDlqTransport({_OTHER: (2, 2)}))
    rig.run()
    rig.transport.error = ConnectionError("down")
    rig.run()
    assert len(rig.channel.posts) == 1


def test_dlq_depth_a_probe_delivers_nothing() -> None:
    rig = _Rig(InMemoryDlqTransport({_OTHER: (2, 2)}))
    assert rig.run(write=False).delivery == ()
    assert rig.channel.posts == []
    assert rig.ledger.rows == []


def _tick(rig: _Rig, verb: str = "dlq-depth") -> tuple[int, str]:
    lines: list[str] = []
    code = run_tick(verb, rig.handler, lines.append)
    return code, "".join(lines)


def test_dlq_depth_exit_codes_and_events() -> None:
    code, out = _tick(_Rig(InMemoryDlqTransport({_OTHER: (1, 0)})))
    assert code == 0
    assert "lab-alarm-dlq-depth-completed" in out
    code, out = _tick(_Rig(InMemoryDlqTransport({_OTHER: (2, 2)})))
    assert code == 2
    assert "lab-alarm-dlq-depth-failed" in out
    assert "ALARM " + _OTHER in out
    assert _tick(_Rig(InMemoryDlqTransport({})))[0] == 3


def test_dlq_depth_a_probe_verb_delivers_nothing() -> None:
    rig = _Rig(InMemoryDlqTransport({_OTHER: (2, 2)}))
    assert _tick(rig, "dlq-depth-probe")[0] == 2
    assert rig.channel.posts == []


def test_dlq_depth_a_failed_delivery_fails_the_run() -> None:
    rig = _Rig(InMemoryDlqTransport({_OTHER: (2, 2)}))
    rig.ledger.refuse = "ledger host unreachable"
    code, out = _tick(rig)
    assert code == 2
    assert "DLQ-DEPTH outcome=ALARM" in out
    assert "delivery-failed" in rig.run().failure


def test_dlq_depth_the_transport_follows_the_overlay_backend() -> None:
    calls: list[tuple[str, int]] = []

    def lane_kwargs(lane: str, timeout_ms: int) -> dict[str, object]:
        calls.append((lane, timeout_ms))
        return {"bootstrap_servers": "lane:9092"}

    memory = dlq_transport_for(
        ModelAlarmBackend(backend="inmemory", lane="dev"), lane_kwargs
    )
    assert isinstance(memory, InMemoryDlqTransport)
    live = dlq_transport_for(
        ModelAlarmBackend(backend="runtime", lane="dev"), lane_kwargs
    )
    assert isinstance(live, LaneDlqTransport)
    assert live.client_kwargs()["bootstrap_servers"] == "lane:9092"
    assert calls == [("dev", 60000)]
    admin = dlq_transport_for(
        ModelAlarmBackend(backend="runtime_admin", lane="dev", bootstrap_servers="b:1"),
        lane_kwargs,
    )
    assert isinstance(admin, LaneDlqTransport)
    assert admin.client_kwargs() == {
        "bootstrap_servers": "b:1",
        "request_timeout_ms": 60000,
    }


@pytest.mark.parametrize("verb", ["dlq-depth", "dlq-depth-probe"])
def test_dlq_depth_the_cli_verb_runs_over_the_example_overlay(
    verb: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    raw = yaml.safe_load(
        (_NODES / "node_lab_alarm" / "overlay.example.yaml").read_text(encoding="utf-8")
    )
    raw["alarm_delivery"] = {"enabled": False}
    overlay_dir = tmp_path / "node_lab_alarm"
    overlay_dir.mkdir()
    (overlay_dir / "overlay.yaml").write_text(yaml.safe_dump(raw), encoding="utf-8")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))
    assert main([verb]) == 3
    assert "DLQ-DEPTH outcome=INDETERMINATE" in capsys.readouterr().out


def test_dlq_depth_the_lane_transport_reads_without_a_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, object] = {}

    class _Admin:
        def __init__(self, **kwargs: object) -> None:
            seen["admin"] = kwargs

        async def start(self) -> None:
            return None

        async def close(self) -> None:
            seen["admin_closed"] = True

        async def describe_topics(self) -> list[dict[str, object]]:
            return [
                {"topic": _OTHER, "partitions": [{"partition": 1}, {"partition": 0}]}
            ]

    class _Offset:
        offset = 7

    class _Consumer:
        def __init__(self, **kwargs: object) -> None:
            seen["consumer"] = kwargs

        async def start(self) -> None:
            return None

        async def stop(self) -> None:
            seen["consumer_stopped"] = True

        async def beginning_offsets(self, parts: list[object]) -> dict[object, int]:
            return dict.fromkeys(parts, 2)

        async def end_offsets(self, parts: list[object]) -> dict[object, int]:
            return dict.fromkeys(parts, 10)

        async def offsets_for_times(
            self, wanted: dict[object, int]
        ) -> dict[object, object]:
            first, second = wanted
            return {first: _Offset(), second: None}

    monkeypatch.setattr("aiokafka.admin.AIOKafkaAdminClient", _Admin)
    monkeypatch.setattr("aiokafka.AIOKafkaConsumer", _Consumer)
    transport = LaneDlqTransport(lambda: {"bootstrap_servers": "b:1"})
    handler = HandlerDlqDepth(
        monitor=HandlerDlqDepthMonitor(transport=transport, kill_switch_disabled=False),
        transport=transport,
        bounds=load_bounds(),
        delivery=None,
    )
    result = handler.handle(ModelDlqDepthCommand(correlation_id="lane"))
    # Partition 0 took 10 - 7 = 3; partition 1 had no record in the window.
    assert result.alarms == (f"{_OTHER}: 3 record(s) in 1800s (bound 0), 16 retained",)
    assert seen["consumer"]["security_protocol"] == "PLAINTEXT"
    assert seen["admin"]["security_protocol"] == "PLAINTEXT"
    assert seen["consumer"]["group_id"] is None
    assert seen["consumer"]["enable_auto_commit"] is False
    assert seen["consumer_stopped"]
    assert seen["admin_closed"]


def test_dlq_depth_the_window_is_the_declared_one() -> None:
    result = _Rig(InMemoryDlqTransport({_OTHER: (2, 2)}), window_seconds=600).run()
    assert result.alarms == (f"{_OTHER}: 2 record(s) in 600s (bound 0), 2 retained",)


@pytest.mark.parametrize("error", [OSError("disk"), ValueError("bad")])
def test_dlq_depth_a_delivery_that_raises_fails_the_run(error: Exception) -> None:
    class _Broken:
        def handle(self, request: object) -> object:
            raise error

    transport = InMemoryDlqTransport({_OTHER: (1, 0)})
    handler = HandlerDlqDepth(
        monitor=HandlerDlqDepthMonitor(transport=transport, kill_switch_disabled=False),
        transport=transport,
        bounds=load_bounds(),
        delivery=_Broken(),
    )
    lines: list[str] = []
    assert run_tick("dlq-depth", handler, lines.append) == 2
    result = handler.handle(ModelDlqDepthCommand(correlation_id="c"))
    assert result.failure == f"delivery-unavailable:{type(error).__name__}"


def test_dlq_depth_the_cli_verb_hands_the_verdict_to_the_overlay_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []

    class _Spy:
        def handle(self, request: ModelLabAlarmDeliveryRequest) -> object:
            seen.append(f"{request.condition}:{request.outcome.value}")
            raise OSError("stop here")

    raw = yaml.safe_load(
        (_NODES / "node_lab_alarm" / "overlay.example.yaml").read_text(encoding="utf-8")
    )
    overlay_dir = tmp_path / "node_lab_alarm"
    overlay_dir.mkdir()
    (overlay_dir / "overlay.yaml").write_text(yaml.safe_dump(raw), encoding="utf-8")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))
    monkeypatch.setattr(runtime_lab_alarm_conditions, "_delivery_for", lambda _: _Spy())
    assert main(["dlq-depth"]) == 2
    assert seen == ["dlq_depth:INDETERMINATE"]
