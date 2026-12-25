# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The check-change scan's ledger read, from the error recorded on the dev lane host (integration pass 623).

The scan's ledger reader was the omnibase_infra ``ledger query`` command, which hides the process's own
``KAFKA_SASL_*`` login and wants a stored lane identity the runtime container does not hold. Every tick ended
``ledger read: read-command-exit-1:ProtocolConfigurationError``. The scan reads through the bus with the login the
process holds, and a reader that cannot be configured refuses by naming the setting it lacks.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_delegation_check_transition_effect.adapters.change_sources import (
    LedgerMarkerChangeSource,
)
from omnimarket.nodes.node_delegation_check_transition_effect.adapters.claims import (
    LedgerClaimHolders,
)
from omnimarket.nodes.node_delegation_check_transition_effect.adapters.ledger_rows import (
    resolve_row_source,
)
from omnimarket.nodes.node_delegation_check_transition_effect.models.model_regression import (
    EnumChangeKind,
    ModelChangeMarker,
    ModelRegressionSettings,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    LedgerRouteError,
)
from omnimarket.nodes.node_reading_writer_effect.overlay import (
    ModelCommandLedgerReadRoute,
)

NODE_DIR = (
    Path(__file__).resolve().parents[2]
    / "src/omnimarket/nodes/node_delegation_check_transition_effect"
)
RECORDED = json.loads(
    (
        Path(__file__).parent / "fixtures/check_change_scan/ledger_read_refused.json"
    ).read_text(encoding="utf-8")
)
NOW = datetime(2026, 12, 9, 10, 5, tzinfo=UTC)
CLAIM = "2026-12-09T09:30:00Z | CLAIM | lane=fix-lane-1 | check=C11 | ticket=OMN-27072 | text"


def _defaults() -> ModelRegressionSettings:
    document = yaml.safe_load(
        (NODE_DIR / "overlay.defaults.yaml").read_text(encoding="utf-8")
    )
    return ModelRegressionSettings.model_validate(
        {**document, "registry_root": "/registry"}
    )


COMMAND_ROUTE = ModelCommandLedgerReadRoute(
    route="command",
    command_env="ONEX_LEDGER_BUS_READ_COMMAND",
    timeout_seconds=30,
    row_limit=100,
)


def _answer(*lines: str) -> dict[str, object]:
    return {
        "status": "ok",
        "rows": [{"raw_row": line} for line in lines],
        "matched": len(lines),
    }


def _refusing_reader(tmp_path: Path) -> str:
    """A read command that exits as the dev lane host's did: the recorded stderr, exit 1."""
    script = tmp_path / "reader.py"
    script.write_text(
        "import sys\n"
        f"sys.stderr.write({RECORDED['reader_stderr']!r} + '\\n')\n"
        "sys.exit(1)\n",
        encoding="utf-8",
    )
    return f"{sys.executable} {script}"


def test_check_change_scan_ledger_read_recorded_command_refusal_names_the_setting(
    tmp_path: Path,
) -> None:
    """The recorded refusal, from a read command the scan is pointed at, never reaches the log bare."""
    rows = resolve_row_source(
        COMMAND_ROUTE,
        {"ONEX_LEDGER_BUS_READ_COMMAND": _refusing_reader(tmp_path)},
    )
    with pytest.raises(OSError, match="ONEX_LEDGER_BUS_READ_COMMAND") as raised:
        LedgerClaimHolders(rows, NOW).holder("C11")
    text = str(raised.value)
    assert "ProtocolConfigurationError" in text
    assert text != RECORDED["scan_error"]


def test_check_change_scan_ledger_read_names_the_setting_for_the_change_markers_too(
    tmp_path: Path,
) -> None:
    """The change marker read goes through the same reader, so its refusal names the setting as well."""
    rows = resolve_row_source(
        COMMAND_ROUTE,
        {"ONEX_LEDGER_BUS_READ_COMMAND": _refusing_reader(tmp_path)},
    )
    source = LedgerMarkerChangeSource(
        rows,
        [
            ModelChangeMarker(
                kind=EnumChangeKind.HOST_CHANGE,
                row_type="RULING",
                contains_all=("5090",),
            )
        ],
    )
    with pytest.raises(OSError, match="ONEX_LEDGER_BUS_READ_COMMAND"):
        source.between(NOW - timedelta(hours=1), NOW)


def test_check_change_scan_ledger_read_leaves_other_read_errors_as_read(
    tmp_path: Path,
) -> None:
    """A read command that fails for another reason keeps its own error text."""
    script = tmp_path / "other.py"
    script.write_text("import sys\nsys.exit(7)\n", encoding="utf-8")
    rows = resolve_row_source(
        COMMAND_ROUTE, {"ONEX_LEDGER_BUS_READ_COMMAND": f"{sys.executable} {script}"}
    )
    with pytest.raises(OSError, match="read-command-exit-7") as raised:
        LedgerClaimHolders(rows, NOW).holder("C11")
    assert "ONEX_LEDGER_BUS_READ_COMMAND" not in str(raised.value)


def test_check_change_scan_ledger_read_defaults_read_through_the_process_login() -> (
    None
):
    """The default route reads the CLAIM rows through the bus with the login the runtime holds."""
    asked: list[dict[str, object]] = []

    def query(request: dict[str, object], timeout_s: float) -> dict[str, object]:
        if "kinds" not in request:
            return _answer()  # the watermark read: no freshness, so the window is read
        asked.append(request)
        kinds = request["kinds"]
        assert isinstance(kinds, list)
        return _answer(CLAIM) if kinds == ["CLAIM"] else _answer()

    settings = _defaults()
    assert settings.ledger_read.route == "bus"
    rows = resolve_row_source(
        settings.ledger_read, RECORDED["runtime_login_env"], query=query
    )
    assert LedgerClaimHolders(rows, NOW).holder("C11") == "fix-lane-1"
    assert [r["kinds"] for r in asked] == [["CLAIM"], ["TERMINAL"]]


def test_check_change_scan_ledger_read_bus_failure_is_an_error_never_an_empty_answer() -> (
    None
):
    def query(request: dict[str, object], timeout_s: float) -> dict[str, object]:
        raise TimeoutError

    rows = resolve_row_source(
        _defaults().ledger_read, RECORDED["runtime_login_env"], query=query
    )
    with pytest.raises(OSError, match="bus-read-failed:TimeoutError"):
        LedgerClaimHolders(rows, NOW).holder("C11")


def test_check_change_scan_missing_ledger_setting_names_the_login_it_lacks() -> None:
    """A runtime with a SASL mechanism and no login refuses naming KAFKA_SASL_USERNAME and KAFKA_SASL_PASSWORD."""
    environ = {
        k: v
        for k, v in RECORDED["runtime_login_env"].items()
        if k not in ("KAFKA_SASL_USERNAME", "KAFKA_SASL_PASSWORD")
    }
    with pytest.raises(LedgerRouteError) as raised:
        resolve_row_source(_defaults().ledger_read, environ, query=None)
    text = str(raised.value)
    assert "KAFKA_SASL_USERNAME" in text
    assert "KAFKA_SASL_PASSWORD" in text
    assert text != "ProtocolConfigurationError"


def test_check_change_scan_missing_ledger_setting_names_an_unset_read_command() -> None:
    with pytest.raises(LedgerRouteError, match="ONEX_LEDGER_BUS_READ_COMMAND"):
        resolve_row_source(COMMAND_ROUTE, {})
