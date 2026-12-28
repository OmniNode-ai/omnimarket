# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-20867 AC5: every reading the hourly tick cannot take is named and queued for one repair worker."""

from __future__ import annotations

import asyncio
import importlib
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.event_bus.mixin_kafka_broadcast import MixinKafkaBroadcast
from pydantic import ValidationError

import omnimarket.nodes.node_hourly_tick_decision_compute as node_package

pytestmark = pytest.mark.unit

NOW = "2026-09-16T21:40:57Z"
CONTRACT = yaml.safe_load(
    (Path(node_package.__file__).parent / "contract.yaml").read_text()
)
SETTINGS = CONTRACT["config"]["hourly_tick_decision"]["unread_repair"]
PREFIX = SETTINGS["lane_prefix"]


def run(**payload: Any) -> Any:
    """Decide through the handler and input model the contract declares, from a bus payload."""
    binding = CONTRACT["handler"]
    handler = getattr(importlib.import_module(binding["module"]), binding["class"])()
    module, _, name = binding["input_model"].rpartition(".")
    model = getattr(importlib.import_module(module), name)
    return handler.handle(
        model.model_validate(
            {"kind": "unread", "now": NOW, "unreadRepair": SETTINGS, **payload}
        )
    )


def test_unread_reading_named_and_queued_each_with_its_cause_in_one_line() -> None:
    result = run(
        checkpoint_text="no checkpoint here",
        sweep_pointer_text="bad",
        ledger_text="no timestamps",
        unreadReadings=[
            {"name": "dispatch receipts", "cause": "read ran past\nits share\tof time"},
            {"name": "running lanes", "cause": "host probe timed out"},
        ],
    )
    named = {r.name: r.cause for r in result.unread_readings}
    assert set(named) == {
        "checkpoint window start",
        "sweep pointer",
        "ledger rows",
        "dispatch receipts",
        "running lanes",
    }
    assert "PREV is not an ISO-Z" in named["checkpoint window start"]
    assert "SWEEP_SINCE is not an ISO-Z" in named["sweep pointer"]
    assert "no timestamped rows" in named["ledger rows"]
    assert named["dispatch receipts"] == "read ran past its share of time"
    assert result.unread_lines == tuple(
        f"unread {name}: {cause}" for name, cause in named.items()
    )
    line = result.repair_line
    assert line is not None
    assert line.lane.startswith(f"{PREFIX}-")
    assert line.ticket == "OMN-20867"
    assert line.repo == "omnimarket"
    assert line.brief[:2] == [f"Read at: {NOW}", line.text]
    assert line.brief[2 : 2 + len(result.unread_lines)] == list(result.unread_lines)
    assert line.brief[-1].startswith("appends-criterion: AC")
    assert len(line.tsv.split("\t")) == 7
    assert "\n" not in line.tsv
    assert result.phase == "degraded"
    assert result.degraded is True


def test_unread_reading_named_and_queued_once_while_a_repair_worker_is_open() -> None:
    result = run(
        unreadReadings=[{"name": "running lanes", "cause": "host probe timed out"}],
        openLanes=["other-lane", f"{PREFIX}-20260916T204057Z"],
    )
    assert result.unread_lines == ("unread running lanes: host probe timed out",)
    assert result.repair_line is None
    assert result.degraded is True


def test_unread_reading_named_and_queued_nothing_when_every_reading_is_taken() -> None:
    result = run(
        checkpoint_text="- 2026-09-16T21:27:48Z 60m checkpoint: earlier\n",
        sweep_pointer_text="2026-09-16T21:20:00Z\n",
        ledger_text="2026-09-16T21:30:00Z | CLAIM | lane=a | b\n",
    )
    assert result.unread_readings == ()
    assert result.unread_lines == ()
    assert result.repair_line is None
    assert result.degraded is False


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({}, "unread requires"),
        ({"now": None, "ledger_text": "x"}, "unread requires"),
        ({"unreadRepair": None, "ledger_text": "x"}, "requires unread_repair"),
        ({"unreadReadings": [{"name": "a", "cause": " "}]}, "cause"),
        ({"unreadReadings": [{"name": "a|b", "cause": "c"}]}, "name"),
    ],
)
def test_unread_reading_named_and_queued_refuses_a_reading_without_name_or_cause(
    payload: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        run(**payload)


TICKET_CONTRACT = yaml.safe_load(
    (Path(__file__).parents[3] / "contracts" / "OMN-20867.yaml").read_text()
)
(PROOF_COMMAND,) = (
    check["check_value"]
    for item in TICKET_CONTRACT["dod_evidence"]
    if item["id"] == "dod-omn20867-unread-integration-proof"
    for check in item["checks"]
)


class _CapturingBus:
    """Stand-in transport that keeps the bytes the runtime publish method sends."""

    _environment = "test"
    value = b""

    async def publish(
        self, topic: str, key: bytes | None, value: bytes, headers: object
    ) -> None:
        self.value = value


@pytest.mark.parametrize(
    ("payload", "found"),
    [
        (
            {"unreadReadings": [{"name": "running lanes", "cause": "timed out"}]},
            True,
        ),
        (
            {
                "checkpoint_text": "- 2026-09-16T21:27:48Z 60m checkpoint: earlier\n",
                "sweep_pointer_text": "2026-09-16T21:20:00Z\n",
                "ledger_text": "2026-09-16T21:30:00Z | CLAIM | lane=a | b\n",
            },
            False,
        ),
    ],
)
def test_unread_reading_named_and_queued_record_check_reads_the_published_bytes(
    tmp_path: Path, payload: dict[str, Any], found: bool
) -> None:
    bus = _CapturingBus()
    envelope = ModelEventEnvelope[Any](payload=run(**payload))
    asyncio.run(MixinKafkaBroadcast.publish_envelope(bus, envelope, "completed"))
    record = tmp_path / "record.json"
    record.write_bytes(bus.value + b"\n")
    stub = tmp_path / "kubectl"
    stub.write_text(f"#!/bin/sh\nexec cat '{record}'\n")
    stub.chmod(0o755)

    completed = subprocess.run(
        ["bash", "-o", "pipefail", "-c", PROOF_COMMAND],
        env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
        check=False,
    )

    assert completed.returncode == (0 if found else 1)
