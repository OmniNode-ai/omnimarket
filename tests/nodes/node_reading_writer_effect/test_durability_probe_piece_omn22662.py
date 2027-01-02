# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Piece 6 reads the ledger-durability probe row, and the reading writer is a declared setting (OMN-22662).

The probe rows here are written by the real host reading handler on the in-memory ledger, so the
source the overlay declares is judged against the row the probe really writes.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from click.testing import CliRunner

import omnimarket
from omnimarket.handlers.settings.settings_cli import settings_group
from omnimarket.models.model_host_reading import (
    EnumHostProbe,
    ModelHostReadingCommand,
)
from omnimarket.models.model_reading import (
    EnumReadingVerdict,
    ModelReadingWindowCommand,
)
from omnimarket.nodes.node_host_reading_effect.handlers.handler_host_reading import (
    HandlerHostReading,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)
from omnimarket.nodes.node_reading_writer_effect.handlers.handler_reading_writer import (
    HandlerReadingWriter,
)
from omnimarket.nodes.node_reading_writer_effect.overlay import (
    ModelReadingOverlay,
    load_overlay,
)
from tests.nodes.node_host_reading_effect.host_reading_support import (
    LEDGER_HOST,
    RUN_AT,
    World,
)
from tests.nodes.node_host_reading_effect.test_ledger_durability_probe import (
    AcceptAndDrop,
    Clock,
    DownReader,
    LateStore,
    durability_overlay,
)
from tests.nodes.node_reading_writer_effect.reading_support import parity_row
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build, contract

pytestmark = pytest.mark.unit

NODE = "node_reading_writer_effect"
MODEL = f"omnimarket.nodes.{NODE}.overlay:{ModelReadingOverlay.__name__}"
EXAMPLE = Path(omnimarket.__file__).parent / "nodes" / NODE / "overlay.example.yaml"
WINDOW_START = RUN_AT.replace(minute=0)
WRITER_RUN_AT = WINDOW_START + timedelta(hours=1, minutes=15)


def _document() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    return loaded


def _probe_row(
    tmp_path: Path,
    *,
    case: str = "working",
    at: datetime = RUN_AT,
    drill: bool = False,
) -> list[str]:
    """The host reading rows one real probe run writes."""
    world = World("memory", tmp_path / f"{case}-{at.minute}")
    clock = Clock(at)
    # The bus stamps a req cell on a stored row; LateStore does the same, here with no lag.
    store = LateStore(clock, 0)
    readings = InMemoryLedger()
    HandlerHostReading(
        overlay=durability_overlay(drill=drill),
        host=LEDGER_HOST,
        files=world.files,
        appender=readings,
        clock=clock,
        environ=world.environ,
        probe_appender=AcceptAndDrop() if case == "dropped" else store,
        durable_reader=DownReader() if case == "read-down" else store,
        sleep=clock.sleep,
    ).handle(
        ModelHostReadingCommand(
            correlation_id="c", probes=(EnumHostProbe.LEDGER_DURABILITY,)
        )
    )
    return [line for line in readings.lines if "probe=ledger-durability" in line]


def _piece_six(rows: list[str]) -> EnumReadingVerdict:
    document = _document()
    document.pop("two_backend", None)
    ledger = InMemoryLedger()
    ledger.lines.extend(rows)
    result = HandlerReadingWriter(
        overlay=ModelReadingOverlay.model_validate(document),
        source=ledger,
        appender=ledger,
        clock=lambda: WRITER_RUN_AT,
    ).handle(
        ModelReadingWindowCommand(
            correlation_id="c", window_start=WINDOW_START, pieces=(6,), write=False
        )
    )
    (piece,) = result.pieces
    return piece.verdict


@pytest.mark.parametrize(
    ("case", "verdict"),
    [
        ("working", EnumReadingVerdict.WORKING),
        ("dropped", EnumReadingVerdict.NOT_WORKING),
        ("read-down", EnumReadingVerdict.UNKNOWN),
    ],
)
def test_piece_six_reads_the_verdict_of_the_probe_row(
    tmp_path: Path, case: str, verdict: EnumReadingVerdict
) -> None:
    rows = _probe_row(tmp_path, case=case)
    assert len(rows) == 1
    assert _piece_six(rows) is verdict


def test_piece_six_ignores_a_newer_drill_row(tmp_path: Path) -> None:
    working = _probe_row(tmp_path)
    drill = _probe_row(
        tmp_path, case="dropped", at=RUN_AT + timedelta(minutes=10), drill=True
    )
    assert "drill=yes" in drill[0]
    assert _piece_six(working + drill) is EnumReadingVerdict.WORKING


def test_piece_six_does_not_read_the_parity_row() -> None:
    parity = parity_row(RUN_AT - timedelta(minutes=5))
    assert _piece_six([parity]) is not EnumReadingVerdict.WORKING


def _request(key: str, value: Any) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": NODE, "key": key, "value": value, "actor": ACTOR}
    )


def test_reading_writer_record_is_declared_and_listed() -> None:
    rows = [r for r in contract()["settable_settings"] if r["overlay_id"] == NODE]
    assert rows == [
        {
            "overlay_id": NODE,
            "loader_asserted": False,
            "key": "document",
            "path": "document",
            "document_model": MODEL,
            "first_document": {},
            "whole_document": True,
        }
    ]
    _handler, _bus, loop = build({})
    listed = CliRunner().invoke(
        settings_group, ["list", "--overlay", NODE], obj={"table": loop}
    )
    assert listed.exit_code == 0, listed.output
    assert listed.output.splitlines() == [f"{NODE}\tdocument\t<unset>"]


async def test_a_stored_reading_writer_record_is_read_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    handler, _bus, loop = build({})
    monkeypatch.setattr(
        "omnimarket.handlers.overlay_store.declared_source.resolve_declared_overlay_store",
        lambda *_a, **_k: loop,
    )
    path = tmp_path / "roots" / NODE / "overlay.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(yaml.safe_dump(_document()), encoding="utf-8")
    env = {"HOME": str(tmp_path), "ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "roots")}
    assert load_overlay(env).publish.lane == "reading-writer"
    document = _document()
    document["publish"]["lane"] = "stored-lane"
    await handler.handle(_request("document", document))
    assert load_overlay(env).publish.lane == "stored-lane"


async def test_a_partial_reading_writer_record_is_refused() -> None:
    handler, bus, _loop = build({})
    document = _document()
    del document["ledger_read"]
    with pytest.raises(SettingValueInvalidError, match="ledger_read"):
        await handler.handle(_request("document", document))
    assert bus.published == []
