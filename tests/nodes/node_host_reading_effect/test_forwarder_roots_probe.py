# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The forwarder-roots probe of the host reading (OMN-27791).

The probe resolves the forwarder's workspace roots from the host's own declaration on a copy of the host
environment with OMNIBASE_PATH, OMNI_HOME and ONEX_WORKSPACE_CONFIG_ROOT removed. WORKING only when both roots
were declared and nothing stayed unresolved. The controls: an environment that sets a root must not rescue a
host whose declaration lacks it, and a host with no declaration reads NOT_WORKING naming where it looked.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from omnimarket.models.model_host_reading import (
    EnumHostProbe,
    ModelHostReadingCommand,
)
from omnimarket.models.model_reading import EnumReadingOutcome, EnumReadingVerdict
from omnimarket.nodes.node_host_reading_effect.handlers.handler_host_reading import (
    HandlerHostReading,
)
from omnimarket.nodes.node_host_reading_effect.handlers.probe_forwarder_roots import (
    read_forwarder_roots,
)
from omnimarket.nodes.node_host_reading_effect.overlay import ModelHostReadingOverlay
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)
from tests.nodes.node_host_reading_effect.host_reading_support import EXAMPLE, World

pytestmark = pytest.mark.unit

HOST = "example-forwarder-host"


def _declare(config_home: Path, text: str) -> None:
    unit = config_home / "onex" / "forwarder.env"
    unit.parent.mkdir(parents=True)
    unit.write_text(text, encoding="utf-8")


BOTH = "OMNIBASE_PATH=/srv/omni\nONEX_WORKSPACE_CONFIG_ROOT=/srv/omni-config\n"


def test_both_roots_declared_reads_working(tmp_path: Path) -> None:
    _declare(tmp_path, BOTH)
    reading = read_forwarder_roots({"XDG_CONFIG_HOME": str(tmp_path)})
    assert reading.probe is EnumHostProbe.FORWARDER_ROOTS
    assert reading.verdict is EnumReadingVerdict.WORKING
    assert reading.outcome is EnumReadingOutcome.READ
    assert reading.cells["declared"] == "2"
    assert reading.cells["unresolved"] == "0"


def test_the_environment_roots_are_removed_before_the_read(tmp_path: Path) -> None:
    """Control: the host declares one root; an environment that sets the other must not rescue it."""
    _declare(tmp_path, "OMNIBASE_PATH=/srv/omni\n")
    reading = read_forwarder_roots(
        {
            "XDG_CONFIG_HOME": str(tmp_path),
            "ONEX_WORKSPACE_CONFIG_ROOT": "/from/the/environment",
            "OMNI_HOME": "/from/the/environment",
        }
    )
    assert reading.verdict is EnumReadingVerdict.NOT_WORKING
    assert reading.cells["declared"] == "1"
    assert reading.cells["unresolved"] == "1"
    assert any("onex-workspace-config-root" in reason for reason in reading.reasons)


def test_an_environment_root_alone_does_not_make_a_working_reading(
    tmp_path: Path,
) -> None:
    reading = read_forwarder_roots(
        {
            "XDG_CONFIG_HOME": str(tmp_path),
            "OMNIBASE_PATH": "/a",
            "ONEX_WORKSPACE_CONFIG_ROOT": "/b",
        }
    )
    assert reading.verdict is EnumReadingVerdict.NOT_WORKING
    assert reading.cells["declared"] == "0"
    assert reading.cells["unresolved"] == "2"


def test_a_host_with_no_declaration_names_where_it_looked(tmp_path: Path) -> None:
    reading = read_forwarder_roots({"XDG_CONFIG_HOME": str(tmp_path)})
    assert reading.verdict is EnumReadingVerdict.NOT_WORKING
    joined = " ".join(reading.reasons)
    assert "omnibase-path" in joined
    assert "looked-at" in joined
    assert all("|" not in reason for reason in reading.reasons)
    assert all(" " not in reason for reason in reading.reasons)


def test_the_input_environment_is_not_mutated(tmp_path: Path) -> None:
    environ = {"XDG_CONFIG_HOME": str(tmp_path), "OMNI_HOME": "/x"}
    read_forwarder_roots(environ)
    assert environ["OMNI_HOME"] == "/x"


def _handler(environ: dict[str, str], ledger: InMemoryLedger) -> HandlerHostReading:
    overlay = ModelHostReadingOverlay.model_validate(
        yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    )
    return HandlerHostReading(
        overlay=overlay,
        host=HOST,
        files=World("memory", Path("/unused")).files,
        appender=ledger,
        clock=lambda: datetime(2026, 12, 17, 12, 0, tzinfo=UTC),
        environ=environ,
    )


def test_the_handler_reads_the_forwarder_roots_and_writes_a_row(
    tmp_path: Path,
) -> None:
    _declare(tmp_path, BOTH)
    ledger = InMemoryLedger()
    result = _handler(
        {"XDG_CONFIG_HOME": str(tmp_path), "OMNI_HOME": "/set"}, ledger
    ).handle(
        ModelHostReadingCommand(
            correlation_id="c1", probes=(EnumHostProbe.FORWARDER_ROOTS,), write=True
        )
    )
    assert result.status == "completed"
    (outcome,) = result.probes
    assert outcome.probe is EnumHostProbe.FORWARDER_ROOTS
    assert outcome.verdict is EnumReadingVerdict.WORKING
    assert len(ledger.lines) == 1
