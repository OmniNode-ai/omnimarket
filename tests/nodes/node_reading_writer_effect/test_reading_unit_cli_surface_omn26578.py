# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reading writer's unit reaches ``onex ledger`` and says so when it cannot (OMN-26578).

Since 2026-11-26 every hourly reading ended ``failed=18``: the unit's read command runs ``onex ledger query --stdin``,
and the omnibase_core in that venv hides INTERNAL command groups unless ``ONEX_CLI_SHOW_ALL_COMMANDS`` is on, so the
command exited 2 with ``Error: No such command 'ledger'``. The census of the host installer registry units did not cover
this unit. Three controls, each red on the render and the code before the change:

- the rendered unit carries the switch when its read or append command runs ``onex``, and only then;
- the click usage error line of a non-zero exit is kept in the read error;
- a window in which every piece fails on one read error appends one FRICTION row.
"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

from omnimarket.models.model_reading import (
    EnumReadingOutcome,
    ModelReadingWindowCommand,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    CommandLedgerRowSource,
    InMemoryLedger,
)
from omnimarket.nodes.node_reading_writer_effect.handlers.handler_reading_writer import (
    HandlerReadingWriter,
)
from omnimarket.nodes.node_reading_writer_effect.handlers.schedule import (
    ReadingScheduler,
    load_schedule,
    render_units,
)
from omnimarket.nodes.node_reading_writer_effect.overlay import ModelReadingOverlay
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ModelLedgerQuery,
    ModelLedgerRead,
)
from tests.nodes.node_reading_writer_effect.reading_support import (
    RUN_AT,
    START,
    healthy_ledger,
    overlay_document,
)

pytestmark = pytest.mark.unit

SWITCH = "ONEX_CLI_SHOW_ALL_COMMANDS"
ONEX_READ = "/srv/omni/omnibase_infra/.venv/bin/onex ledger query --stdin"
PYTHON_APPEND = (
    "/srv/omni/omnimarket/.venv/bin/python -m omnimarket.work_ledger_bus.cli append"
)


def _overlay(read: str, append: str) -> ModelReadingOverlay:
    document = overlay_document()
    document["ledger_read"] = {
        "route": "command",
        "command_env": "READING_TEST_READ",
        "timeout_seconds": 30,
        "row_limit": 1000,
    }
    document["unit_environment"] = {
        "READING_TEST_READ": read,
        "READING_TEST_APPEND": append,
    }
    return ModelReadingOverlay.model_validate(document)


def _service(overlay: ModelReadingOverlay, tmp_path: Path) -> str:
    root = tmp_path / "root"
    service, _timer = render_units(
        load_schedule(),
        overlay,
        omni_root=root,
        venv=root / "venv-readings",
        home=tmp_path / "home",
        overlay_root=tmp_path / "unit-roots",
    )
    return service


def test_a_unit_whose_read_command_runs_onex_turns_the_command_surface_on(
    tmp_path: Path,
) -> None:
    service = _service(_overlay(ONEX_READ, PYTHON_APPEND), tmp_path)
    assert f'Environment="{SWITCH}=1"' in service


def test_a_unit_whose_append_command_runs_onex_turns_the_command_surface_on(
    tmp_path: Path,
) -> None:
    service = _service(
        _overlay("/bin/true", "/srv/omni/.venv/bin/onex ledger append-rows"), tmp_path
    )
    assert f'Environment="{SWITCH}=1"' in service


def test_a_unit_that_runs_no_onex_declares_no_switch(tmp_path: Path) -> None:
    service = _service(_overlay("/bin/true", PYTHON_APPEND), tmp_path)
    assert SWITCH not in service


def test_the_switch_comes_before_the_overlay_environment_so_the_overlay_may_set_it(
    tmp_path: Path,
) -> None:
    overlay = _overlay(ONEX_READ, PYTHON_APPEND)
    document = overlay.model_dump()
    document["unit_environment"][SWITCH] = "0"
    service = _service(ModelReadingOverlay.model_validate(document), tmp_path)
    assert f'Environment="{SWITCH}=1"' not in service
    assert f'Environment="{SWITCH}=0"' in service


def _source(stderr: str, code: int = 2) -> CommandLedgerRowSource:
    script = f"import sys\nsys.stderr.write({stderr!r})\nsys.exit({code})\n"
    return CommandLedgerRowSource([sys.executable, "-c", script], 30, 1000)


QUERY = ModelLedgerQuery(since=START, until=RUN_AT, row_type="STATUS")
CLICK = (
    "Usage: onex [OPTIONS] COMMAND [ARGS]...\n"
    "Try 'onex --help' for help.\n"
    "\n"
    "Error: No such command 'ledger'.\n"
)


def test_the_click_usage_error_line_of_a_non_zero_exit_is_kept() -> None:
    read = _source(CLICK).read(QUERY)
    assert read.error is not None
    assert read.error.startswith("read-command-exit-2")
    assert "No such command 'ledger'" in read.error


def test_a_refusal_class_is_still_kept_ahead_of_any_usage_line() -> None:
    read = _source("Work-ledger read refused (ProjectionUnavailable)\n", 1).read(QUERY)
    assert read.error == "read-command-exit-1:ProjectionUnavailable"


def test_a_failing_command_with_no_error_line_names_the_exit_alone() -> None:
    assert _source("", 7).read(QUERY).error == "read-command-exit-7"


def _run(ledger: InMemoryLedger) -> tuple[list[str], list[str]]:
    writer = HandlerReadingWriter(
        overlay=ModelReadingOverlay.model_validate(overlay_document()),
        source=ledger,
        appender=ledger,
        clock=lambda: RUN_AT,
        pause=lambda _seconds: None,
    )
    result = writer.handle(
        ModelReadingWindowCommand(
            correlation_id="c-friction", window_start=START, pieces=(), write=True
        )
    )
    assert result.status == "completed"
    friction = [line for line in ledger.lines if " | FRICTION | " in line]
    return [str(o.outcome.value) for o in result.pieces], friction


def test_a_window_where_every_piece_fails_on_one_read_error_appends_one_friction_row() -> (
    None
):
    ledger = InMemoryLedger(healthy_ledger())
    ledger.read_error = "read-command-exit-2:Error: No such command 'ledger'."
    outcomes, friction = _run(ledger)
    assert EnumReadingOutcome.SOURCE_UNREADABLE.value in outcomes
    assert len(friction) == 1
    assert "existing=OMN-26578" in friction[0]
    assert "lane=reading-writer" in friction[0]
    assert "cost=" in friction[0]
    assert "read-command-exit-2" in friction[0]


def test_a_window_whose_pieces_read_appends_no_friction_row() -> None:
    _outcomes, friction = _run(InMemoryLedger(healthy_ledger()))
    assert friction == []


def test_a_window_with_one_failing_piece_appends_no_friction_row() -> None:
    class OneLaneFails(InMemoryLedger):
        def read(self, query: ModelLedgerQuery) -> ModelLedgerRead:
            if query.lane == "work-ledger-parity":
                self.read_error = "read-command-exit-2"
                try:
                    return super().read(query)
                finally:
                    self.read_error = None
            return super().read(query)

    _outcomes, friction = _run(OneLaneFails(healthy_ledger()))
    assert friction == []


def test_the_contract_binds_the_reading_unit_evidence_to_a_criterion() -> None:
    """The hosted receipt gate controls only bound items; an unbound item leaves every bound one carried unchanged."""
    import yaml

    contract = yaml.safe_load(
        (Path(__file__).parents[3] / "contracts" / "OMN-26578.yaml").read_text()
    )
    item = next(
        i
        for i in contract["dod_evidence"]
        if i["id"] == "dod-omn26578-reading-writer-unit-surface"
    )
    declared = {
        ac["id"] for req in contract["requirements"] for ac in req["acceptance"]
    }
    assert item["binds_ac"]
    assert set(item["binds_ac"]) <= declared


BUS_READ = "ONEX_LEDGER_BUS_READ_COMMAND"
BUS_APPEND = "ONEX_LEDGER_BUS_APPEND_COMMAND"


def _scheduler(
    overlay: ModelReadingOverlay, tmp_path: Path, calls: list[list[str]]
) -> ReadingScheduler:
    def run(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        calls.append(list(command))
        return subprocess.CompletedProcess(list(command), 0, "", "")

    return ReadingScheduler(
        schedule=load_schedule(),
        overlay=overlay,
        home=tmp_path / "home",
        run=run,
    )


def _with_bus(overlay: ModelReadingOverlay, **bus: str) -> ModelReadingOverlay:
    document = overlay.model_dump()
    document["unit_environment"].update(bus)
    return ModelReadingOverlay.model_validate(document)


def _host(overlay: ModelReadingOverlay) -> str:
    return overlay.schedule_hosts[0].name


def test_install_refuses_a_unit_whose_bus_command_executable_is_absent(
    tmp_path: Path,
) -> None:
    missing = str(tmp_path / "nowhere" / "bin" / "python")
    overlay = _with_bus(
        _overlay("/bin/true", PYTHON_APPEND),
        **{
            BUS_READ: f"{missing} -m omnibase_core.cli.cli_commands ledger query --stdin"
        },
    )
    calls: list[list[str]] = []
    result = _scheduler(overlay, tmp_path, calls).install(
        _host(overlay),
        omni_root=tmp_path / "root",
        overlay_root=tmp_path / "unit-roots",
        dry_run=True,
    )
    assert result.exit_code == 1
    assert BUS_READ in result.stderr
    assert missing in result.stderr
    assert calls == []
    assert not (tmp_path / "home" / ".config/systemd/user").exists()


def test_install_accepts_a_unit_whose_bus_commands_are_executable(
    tmp_path: Path,
) -> None:
    overlay = _with_bus(
        _overlay("/bin/true", PYTHON_APPEND),
        **{
            BUS_READ: "/usr/bin/python3 -m omnibase_core.cli.cli_commands ledger query --stdin",
            BUS_APPEND: "/usr/bin/python3 -m omnimarket.work_ledger_bus.cli append",
        },
    )
    result = _scheduler(overlay, tmp_path, []).install(
        _host(overlay),
        omni_root=tmp_path / "root",
        overlay_root=tmp_path / "unit-roots",
        dry_run=True,
    )
    assert result.exit_code == 0, result.stderr


def test_the_census_renders_no_unit_family_with_a_bin_onex_ledger_command(
    tmp_path: Path,
) -> None:
    """Every unit family (registry units and the reading writer) renders its ledger bus commands as python -m, never bin/onex."""
    from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
        load_units,
    )

    families: dict[str, str] = {}
    for name, unit in load_units().items():
        for key, value in (unit.get("environment") or {}).items():
            if key.startswith("ONEX_LEDGER_BUS_") and key.endswith("_COMMAND"):
                families[f"{name}:{key}"] = str(value)
    overlay = _overlay(
        ONEX_READ.replace("bin/onex", "bin/python -m omnibase_core.cli.cli_commands"),
        PYTHON_APPEND,
    )
    service = _service(overlay, tmp_path)
    assert len(families) >= 8
    for label, command in families.items():
        assert command.split()[0].rsplit("/", 1)[-1] != "onex", label
    assert "bin/onex" not in service
