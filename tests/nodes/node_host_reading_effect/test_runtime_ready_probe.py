# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The runtime-ready probe of the hourly host reading.

The probe reads a host's /ready JSON body and checks that all required contracts
are attached, parse counts are present, and time-to-ready is readable. A scripted
source stands in for the HTTP call. The control shows the NOT_WORKING assertion
can fail: run against a probe that returns WORKING, it is red.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.models.model_host_reading import (
    EnumHostProbe,
    ModelHostReadingCommand,
    ModelProbeReading,
)
from omnimarket.models.model_reading import EnumReadingOutcome, EnumReadingVerdict
from omnimarket.nodes.node_host_reading_effect.adapters.runtime_ready import (
    HttpRuntimeReadySource,
)
from omnimarket.nodes.node_host_reading_effect.handlers.handler_host_reading import (
    HandlerHostReading,
)
from omnimarket.nodes.node_host_reading_effect.handlers.probe_runtime_ready import (
    read_runtime_ready,
)
from omnimarket.nodes.node_host_reading_effect.overlay import (
    ModelHostReadingOverlay,
    ModelRuntimeReadyProbeSettings,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)
from tests.nodes.node_host_reading_effect.host_reading_support import EXAMPLE, World

pytestmark = pytest.mark.unit

HOST = "example-runtime-host"

# -- scripted sources ---------------------------------------------------------------------------


class ScriptedSource:
    """A source whose read() returns a canned JSON body string."""

    def __init__(self, body: str) -> None:
        self._body = body

    def read(self) -> str:
        return self._body


class RaisingSource:
    """A source whose read() raises OSError, as an unreachable host does."""

    def __init__(self, error: Exception | None = None) -> None:
        self._error = error or OSError("connection refused")

    def read(self) -> str:
        raise self._error


# -- helpers ------------------------------------------------------------------------------------


def settings(**overrides: object) -> ModelRuntimeReadyProbeSettings:
    defaults: dict[str, object] = {
        "url_env": "READY_URL",
        "timeout_seconds": 5,
        "parse_counts_path": ("details", "supplemental_readiness", "parse_counts"),
        "time_to_ready_path": (
            "details",
            "supplemental_readiness",
            "time_to_ready_seconds",
        ),
        "injected_fault": "none",
    }
    defaults.update(overrides)
    return ModelRuntimeReadyProbeSettings(**defaults)


def healthy_body() -> str:
    return json.dumps(
        {
            "details": {
                "supplemental_readiness": {
                    "contract_attach": {
                        "required_contracts": ["alpha", "beta", "gamma"],
                        "attached_contracts": ["alpha", "beta", "gamma"],
                    },
                    "parse_counts": {
                        "boot_yaml_parses": 3,
                        "by_contract": {"alpha": 1, "beta": 1, "gamma": 1},
                    },
                    "time_to_ready_seconds": 12.5,
                }
            }
        }
    )


def host_overlay() -> ModelHostReadingOverlay:
    return ModelHostReadingOverlay.model_validate(
        yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    )


# -- golden WORKING ----------------------------------------------------------------------------


def test_golden_all_contracts_attached_parses_and_time_readable() -> None:
    reading = read_runtime_ready(ScriptedSource(healthy_body()), settings())
    assert reading.verdict is EnumReadingVerdict.WORKING
    assert reading.outcome is EnumReadingOutcome.READ
    assert reading.cells["wired"] == "3"
    assert reading.cells["required"] == "3"
    assert reading.cells["parse_boot"] == "3"
    assert reading.cells["parse_contracts"] == "3"
    assert reading.cells["parse_max"] == "1"
    assert reading.cells["time_to_ready_s"] == "12.5"
    assert reading.cells["drill"] == "no"


def test_golden_drill_cell_is_yes_when_drill_flag_set() -> None:
    reading = read_runtime_ready(ScriptedSource(healthy_body()), settings(), drill=True)
    assert reading.verdict is EnumReadingVerdict.WORKING
    assert reading.cells["drill"] == "yes"


# -- break: one contract not attached ---------------------------------------------------------


def test_break_one_of_five_attached_is_not_working() -> None:
    body = json.dumps(
        {
            "details": {
                "supplemental_readiness": {
                    "contract_attach": {
                        "required_contracts": ["a", "b", "c", "d", "e"],
                        "attached_contracts": ["a", "b", "c", "d"],
                    },
                    "parse_counts": {
                        "boot_yaml_parses": 5,
                        "by_contract": {"a": 1, "b": 1, "c": 1, "d": 1, "e": 1},
                    },
                    "time_to_ready_seconds": 8.0,
                }
            }
        }
    )
    reading = read_runtime_ready(ScriptedSource(body), settings())
    assert reading.verdict is EnumReadingVerdict.NOT_WORKING
    assert reading.outcome is EnumReadingOutcome.READ
    assert "boot-set-not-attached" in reading.reasons
    assert reading.cells["wired"] == "4"
    assert reading.cells["required"] == "5"


# -- break: parse counts absent ---------------------------------------------------------------


def test_break_parse_counts_absent_is_not_working() -> None:
    body = json.dumps(
        {
            "details": {
                "supplemental_readiness": {
                    "contract_attach": {
                        "required_contracts": ["alpha"],
                        "attached_contracts": ["alpha"],
                    },
                    "time_to_ready_seconds": 5.0,
                }
            }
        }
    )
    reading = read_runtime_ready(ScriptedSource(body), settings())
    assert reading.verdict is EnumReadingVerdict.NOT_WORKING
    assert reading.outcome is EnumReadingOutcome.READ
    assert "parse-counts-unread" in reading.reasons
    assert reading.cells["parse_boot"] == "unread"
    assert reading.cells["parse_contracts"] == "unread"


# -- break: time to ready absent --------------------------------------------------------------


def test_break_time_to_ready_absent_is_not_working() -> None:
    body = json.dumps(
        {
            "details": {
                "supplemental_readiness": {
                    "contract_attach": {
                        "required_contracts": ["alpha"],
                        "attached_contracts": ["alpha"],
                    },
                    "parse_counts": {
                        "boot_yaml_parses": 1,
                        "by_contract": {"alpha": 1},
                    },
                }
            }
        }
    )
    reading = read_runtime_ready(ScriptedSource(body), settings())
    assert reading.verdict is EnumReadingVerdict.NOT_WORKING
    assert reading.outcome is EnumReadingOutcome.READ
    assert "time-to-ready-unread" in reading.reasons
    assert reading.cells["time_to_ready_s"] == "unread"


# -- break: source raises OSError -------------------------------------------------------------


def test_break_oserror_is_unknown_source_unreadable() -> None:
    reading = read_runtime_ready(RaisingSource(), settings())
    assert reading.verdict is EnumReadingVerdict.UNKNOWN
    assert reading.outcome is EnumReadingOutcome.SOURCE_UNREADABLE
    assert "ready-body-unreadable" in reading.reasons


# -- break: non-JSON body ---------------------------------------------------------------------


def test_break_non_json_body_is_unknown_source_unreadable() -> None:
    reading = read_runtime_ready(ScriptedSource("not json at all"), settings())
    assert reading.verdict is EnumReadingVerdict.UNKNOWN
    assert reading.outcome is EnumReadingOutcome.SOURCE_UNREADABLE
    assert "ready-body-invalid" in reading.reasons


def test_break_json_without_contract_attach_block_is_unknown() -> None:
    body = json.dumps({"details": {"supplemental_readiness": {}}})
    reading = read_runtime_ready(ScriptedSource(body), settings())
    assert reading.verdict is EnumReadingVerdict.UNKNOWN
    assert reading.outcome is EnumReadingOutcome.SOURCE_UNREADABLE
    assert "ready-body-invalid" in reading.reasons


# -- control: the NOT_WORKING reading is not WORKING ------------------------------------------


def test_control_a_not_working_reading_is_not_working() -> None:
    """A deliberately wrong reading (WORKING) must fail the NOT_WORKING assertion."""
    broken_reading = ModelProbeReading(
        probe=EnumHostProbe.RUNTIME_READY,
        verdict=EnumReadingVerdict.WORKING,
        outcome=EnumReadingOutcome.READ,
        reasons=("all-contracts-attached",),
        cells={
            "wired": "5",
            "required": "5",
            "parse_boot": "5",
            "parse_contracts": "5",
            "parse_max": "1",
            "time_to_ready_s": "8.0",
            "drill": "no",
        },
    )
    with pytest.raises(AssertionError):
        assert broken_reading.verdict is EnumReadingVerdict.NOT_WORKING


# -- overlay tests ----------------------------------------------------------------------------


def test_overlay_example_declares_the_probe_on_a_host_with_its_settings() -> None:
    overlay = host_overlay()
    assert overlay.runtime_ready is not None
    assert any(EnumHostProbe.RUNTIME_READY in h.probes for h in overlay.hosts)


def test_overlay_refuses_runtime_ready_with_no_settings() -> None:
    document = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    document.pop("runtime_ready")
    with pytest.raises(ValidationError):
        ModelHostReadingOverlay.model_validate(document)


def test_overlay_hash_moves_with_runtime_ready_settings() -> None:
    document = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    changed = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    changed["runtime_ready"]["timeout_seconds"] += 1
    assert (
        ModelHostReadingOverlay.model_validate(document).overlay_hash()
        != ModelHostReadingOverlay.model_validate(changed).overlay_hash()
    )


# -- the handler wires the probe, and the HTTP adapter reads a real body ----------------------


def _serve(status: int, body: str) -> tuple[HTTPServer, str]:
    class Ready(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            data = body.encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), Ready)
    Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}/ready"


def _handler(
    environ: dict[str, str], ledger: InMemoryLedger | None
) -> HandlerHostReading:
    return HandlerHostReading(
        overlay=host_overlay(),
        host=HOST,
        files=World("memory", Path("/unused")).files,
        appender=ledger,
        clock=lambda: datetime(2026, 12, 17, 12, 0, tzinfo=UTC),
        environ=environ,
    )


def test_the_handler_reads_the_runtime_and_writes_a_row_with_the_numbers() -> None:
    server, url = _serve(503, healthy_body())
    ledger = InMemoryLedger()
    try:
        result = _handler({"EXAMPLE_RUNTIME_READY_URL": url}, ledger).handle(
            ModelHostReadingCommand(
                correlation_id="c1", probes=(EnumHostProbe.RUNTIME_READY,), write=True
            )
        )
    finally:
        server.shutdown()
    (probe,) = result.probes
    assert probe.verdict is EnumReadingVerdict.WORKING
    assert probe.cells["time_to_ready_s"] == "12.5"
    (row,) = ledger.lines
    assert "runtime-ready" in row


def test_the_handler_with_no_address_reads_unknown_not_a_crash() -> None:
    result = _handler({}, None).handle(
        ModelHostReadingCommand(
            correlation_id="c2", probes=(EnumHostProbe.RUNTIME_READY,), write=False
        )
    )
    (probe,) = result.probes
    assert probe.verdict is EnumReadingVerdict.UNKNOWN
    assert probe.reasons == ("ready-body-unreadable",)


def test_the_http_source_reads_the_body_of_a_503_not_ready_runtime() -> None:
    server, url = _serve(503, healthy_body())
    try:
        source = HttpRuntimeReadySource("READY_URL", 5, {"READY_URL": url})
        reading = read_runtime_ready(source, settings())
    finally:
        server.shutdown()
    assert reading.verdict is EnumReadingVerdict.WORKING


def test_the_http_source_with_no_address_or_a_dead_port_is_unknown() -> None:
    unset = HttpRuntimeReadySource("READY_URL", 1, {})
    assert read_runtime_ready(unset, settings()).reasons == ("ready-body-unreadable",)
    server, url = _serve(200, "{}")
    server.shutdown()
    server.server_close()
    dead = HttpRuntimeReadySource("READY_URL", 1, {"READY_URL": url})
    assert read_runtime_ready(dead, settings()).verdict is EnumReadingVerdict.UNKNOWN


def test_the_recorded_dev_body_reads_not_working_with_every_number_named() -> None:
    recorded = (
        Path(__file__).resolve().parents[1]
        / "node_boot_hotload_prove_running_compute/fixtures/dev_runtime_ready_2026-12-15.json"
    ).read_text(encoding="utf-8")
    reading = read_runtime_ready(ScriptedSource(recorded), settings())
    assert reading.verdict is EnumReadingVerdict.NOT_WORKING
    assert reading.reasons == (
        "boot-set-not-attached",
        "parse-counts-unread",
        "time-to-ready-unread",
    )
    assert reading.cells["wired"] == "1"
    assert reading.cells["required"] == "5"
