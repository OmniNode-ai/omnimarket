# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The runtime-ready probe of the hourly host reading (OMN-21592).

The probe fetches the dev runtime's /ready body and parse counts through a port, hands them to
node_boot_hotload_prove_running_compute and appends one reading row per open-work item (W138, W139,
W140, W141, W150): RUNNING or NOT_RUNNING with the number, and UNKNOWN for a runtime that cannot be
read. A scripted readout stands in for the runtime; the broken cases are named.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.boot_hotload.model_boot_hotload import (
    ModelBootHotloadRequest,
    ModelBootHotloadResult,
    ModelParseCounts,
)
from omnimarket.models.model_host_reading import (
    EnumHostProbe,
    ModelHostReadingCommand,
)
from omnimarket.models.model_reading import EnumReadingOutcome, EnumReadingVerdict
from omnimarket.nodes.node_boot_hotload_prove_running_compute.handlers.handler_boot_hotload_prove_running import (
    HandlerBootHotloadProveRunning,
)
from omnimarket.nodes.node_host_reading_effect.handlers.handler_host_reading import (
    HandlerHostReading,
)
from omnimarket.nodes.node_host_reading_effect.overlay import (
    ModelHostReadingOverlay,
    ModelRuntimeReadySettings,
)
from omnimarket.nodes.node_host_reading_effect.protocols import (
    ProtocolRuntimeReadout,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)
from tests.nodes.node_host_reading_effect.host_reading_support import (
    EXAMPLE,
    RUN_AT,
    World,
)

pytestmark = pytest.mark.unit

RUNTIME_HOST = "example-runtime-host"
ITEMS = ["W138", "W139", "W140", "W141", "W150"]


def ready_body(*, attached: int = 2, serving: bool = True) -> dict[str, Any]:
    required = ["contract_a", "contract_b"]
    lazy: dict[str, Any] = {
        "serving_count": 1 if serving else 0,
        "serving_contracts": ["contract_lazy"] if serving else [],
    }
    return {
        "details": {
            "supplemental_readiness": {
                "contract_attach": {
                    "required_contracts": required,
                    "attached_contracts": required[:attached],
                    "lazy_start": lazy,
                }
            }
        }
    }


def request(
    body: dict[str, Any], counts: ModelParseCounts | None
) -> ModelBootHotloadRequest:
    return ModelBootHotloadRequest(
        target="dev-runtime",
        read_at="2026-11-05T18:25:00Z",
        ready=body,
        parse_counts=counts,
    )


GOOD_COUNTS = ModelParseCounts(boot_yaml_parses=0, by_contract={"a": 1, "b": 1})


class ScriptedReadout:
    def __init__(
        self, result: ModelBootHotloadRequest | None, error: Exception | None = None
    ) -> None:
        self._result = result
        self._error = error
        self.settings: list[ModelRuntimeReadySettings] = []

    def read(self, settings: ModelRuntimeReadySettings) -> ModelBootHotloadResult:
        self.settings.append(settings)
        if self._error is not None:
            raise self._error
        assert self._result is not None
        return HandlerBootHotloadProveRunning().handle(self._result)


def handler(
    readout: ProtocolRuntimeReadout | None, tmp: Path, ledger: InMemoryLedger
) -> HandlerHostReading:
    wired = {} if readout is None else {"runtime_readout": readout}
    return HandlerHostReading(
        overlay=ModelHostReadingOverlay.model_validate(
            yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
        ),
        host=RUNTIME_HOST,
        files=World("memory", tmp).files,
        appender=ledger,
        clock=lambda: RUN_AT,
        environ={},
        **wired,
    )


def run(h: HandlerHostReading) -> Any:
    return h.handle(
        ModelHostReadingCommand(
            correlation_id="c1", probes=(EnumHostProbe.RUNTIME_READY,), write=True
        )
    )


def test_a_served_runtime_gives_one_running_row_per_item_with_its_number(
    tmp_path: Path,
) -> None:
    ledger = InMemoryLedger()
    readout = ScriptedReadout(request(ready_body(), GOOD_COUNTS))
    result = run(handler(readout, tmp_path, ledger))
    assert result.status == "completed"
    assert [p.cells["item"] for p in result.probes] == ITEMS
    assert {p.cells["state"] for p in result.probes} == {"RUNNING"}
    assert {p.verdict for p in result.probes} == {EnumReadingVerdict.WORKING}
    assert [p.cells["number"] for p in result.probes] == ["2", "0", "1", "1", "2"]
    assert len(ledger.lines) == 5
    assert len({p.row_key for p in result.probes}) == 5
    assert all("probe=runtime-ready" in line for line in ledger.lines)
    assert [s.injected_fault for s in readout.settings] == [
        readout.settings[0].injected_fault
    ]


def test_a_runtime_that_serves_no_parse_counts_reads_those_items_not_running(
    tmp_path: Path,
) -> None:
    result = run(
        handler(
            ScriptedReadout(request(ready_body(), None)), tmp_path, InMemoryLedger()
        )
    )
    by_item = {p.cells["item"]: p for p in result.probes}
    for item in ("W139", "W141"):
        assert by_item[item].cells["state"] == "NOT_RUNNING"
        assert by_item[item].cells["number"] == "-"
        assert by_item[item].verdict is EnumReadingVerdict.NOT_WORKING
    assert by_item["W138"].cells["state"] == "RUNNING"


def test_a_boot_set_not_fully_attached_reads_not_running_with_the_number(
    tmp_path: Path,
) -> None:
    result = run(
        handler(
            ScriptedReadout(request(ready_body(attached=1), GOOD_COUNTS)),
            tmp_path,
            InMemoryLedger(),
        )
    )
    by_item = {p.cells["item"]: p for p in result.probes}
    assert by_item["W138"].cells["state"] == "NOT_RUNNING"
    assert by_item["W138"].cells["number"] == "1"
    assert by_item["W150"].cells["number"] == "1"


@pytest.mark.parametrize(
    "readout",
    [
        ScriptedReadout(None, OSError("connection refused")),
        ScriptedReadout(None, ValueError("not json")),
        None,
    ],
    ids=["unreachable", "unparseable", "not-wired"],
)
def test_a_runtime_that_cannot_be_read_gives_unknown_never_a_guess(
    readout: ProtocolRuntimeReadout | None, tmp_path: Path
) -> None:
    ledger = InMemoryLedger()
    result = run(handler(readout, tmp_path, ledger))
    assert [p.cells["item"] for p in result.probes] == ITEMS
    for p in result.probes:
        assert p.verdict is EnumReadingVerdict.UNKNOWN
        assert p.outcome is EnumReadingOutcome.SOURCE_UNREADABLE
        assert p.cells["state"] == "UNKNOWN"
        assert p.cells["number"] == "-"
    assert len(ledger.lines) == 5
