# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The census node's reader run: every listed reader command, started with no ledger file (OMN-27896, AC14).

The census counts files that name or open the ledger file; it never runs one. The reader run starts every command
the overlay lists with the ledger path variable naming a file that does not exist, and is red when one ends with a
file or attribute error, answers no row (or none of the last day), or when a counted opener has no listed command.
The commands here are real processes.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_core.container import ModelONEXContainer
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.handlers.emission_sink import (
    InMemoryEmissionSink,
    ProtocolEmissionSink,
)
from omnimarket.nodes.node_work_ledger_file_census_effect.adapters import (
    InMemoryRepositorySource,
    SubprocessReaderProcess,
)
from omnimarket.nodes.node_work_ledger_file_census_effect.handlers.handler_reader_run import (
    HandlerReaderRun,
)
from omnimarket.nodes.node_work_ledger_file_census_effect.models import (
    ModelCensusOverlay,
    ModelReaderRunRequest,
    ModelReaderRunResult,
)
from omnimarket.nodes.node_work_ledger_file_census_effect.protocols import (
    ProtocolReaderClock,
    ProtocolReaderProcess,
    ProtocolRepositorySource,
)
from omnimarket.nodes.node_work_ledger_file_census_effect.runtime_file_census import (
    main,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4]
PACKAGE = ROOT / "src/omnimarket/nodes/node_work_ledger_file_census_effect"
NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
# read from the overlay, so this file is itself no reader the census counts
VARIABLE = yaml.safe_load((PACKAGE / "overlay.example.yaml").read_text())[
    "path_variables"
][0]
OPENER = {"src/a.py": f"import os\np = open(os.environ[{VARIABLE!r}])\n"}

FRESH = 'print("HOLD 1: 2026-12-26T11:00:00Z | HOLD | x")'
STALE = 'print("2026-12-13T11:00:00Z | STATUS | x")'
OPENS_FILE = f"import os; open(os.environ[{VARIABLE!r}]).read()"
SEES_MISSING = (
    f"import os, pathlib; p = pathlib.Path(os.environ[{VARIABLE!r}]); "
    "assert not p.exists(); " + FRESH
)
ATTRIBUTE = "None.rows"


def _command(
    name: str, script: str, *, placement: bool = False, covers: tuple[str, ...] = ()
) -> dict[str, object]:
    return {
        "name": name,
        "argv": [sys.executable, "-c", script],
        "covers": list(covers),
        "placement": placement,
        "timeout_seconds": 30,
    }


def _overlay(*commands: dict[str, object]) -> ModelCensusOverlay:
    data = yaml.safe_load((PACKAGE / "overlay.example.yaml").read_text())
    data["repositories"] = [
        {"name": "demo", "own_line": False, "reader_commands": list(commands)}
    ]
    return ModelCensusOverlay.model_validate(data)


class _Clock:
    def now(self) -> datetime:
        return NOW


def _handler(
    tmp_path: Path, overlay: ModelCensusOverlay, files: dict[str, dict[str, str]]
) -> HandlerReaderRun:
    container = ModelONEXContainer()
    ports: tuple[tuple[type[Any], object], ...] = (
        (ModelCensusOverlay, overlay),
        (ProtocolRepositorySource, InMemoryRepositorySource(files)),
        (ProtocolReaderProcess, SubprocessReaderProcess(tmp_path)),
        (ProtocolEmissionSink, InMemoryEmissionSink()),
        (ProtocolReaderClock, _Clock()),
    )
    for key, instance in ports:
        asyncio.run(container.service_registry.register_instance(key, instance))
    return HandlerReaderRun(container)


def _run(
    tmp_path: Path, overlay: ModelCensusOverlay, files: dict[str, str] | None = None
) -> ModelReaderRunResult:
    (tmp_path / "demo").mkdir(exist_ok=True)
    handler = _handler(tmp_path, overlay, {"demo": OPENER if files is None else files})
    return handler.handle(ModelReaderRunRequest(correlation_id="c"))


def test_covered_readers_that_answer_fresh_rows_pass(tmp_path: Path) -> None:
    result = _run(
        tmp_path,
        _overlay(
            _command("inbox", SEES_MISSING, covers=("src/a.py",)),
            _command("placement", FRESH, placement=True),
        ),
    )
    assert result.passed, (result.failure_code, result.failure_detail)
    assert [(c.name, c.state, c.rows) for c in result.commands] == [
        ("inbox", "ok", 1),
        ("placement", "ok", 1),
    ]
    assert result.commands[0].newest_row == "2026-12-26T11:00:00Z"


@pytest.mark.parametrize(
    ("script", "state", "code"),
    [
        (OPENS_FILE, "file-error", "reader-file-error"),
        (ATTRIBUTE, "attribute-error", "reader-attribute-error"),
        # a reader that swallows the error, answers and exits 0 is still red
        (
            f"import sys; print('FileNotFoundError: x', file=sys.stderr); {FRESH}",
            "file-error",
            "reader-file-error",
        ),
        ('print("nothing to say")', "no-row", "reader-no-row"),
        (STALE, "stale-row", "reader-stale-row"),
        (f"{FRESH}; raise SystemExit(7)", "failed-exit", "reader-failed"),
    ],
)
def test_a_red_reader_fails_the_run(
    tmp_path: Path, script: str, state: str, code: str
) -> None:
    result = _run(
        tmp_path,
        _overlay(_command("placement", script, placement=True, covers=("src/a.py",))),
    )
    assert not result.passed
    assert result.failure_code == code
    assert result.commands[0].state == state


def test_a_reader_past_its_time_is_red(tmp_path: Path) -> None:
    command = _command("placement", "import time; time.sleep(5)", placement=True)
    command["timeout_seconds"] = 0.5
    result = _run(tmp_path, _overlay(command), files={})
    assert result.failure_code == "reader-timeout"


def test_a_command_that_cannot_start_is_red(tmp_path: Path) -> None:
    command = _command("placement", FRESH, placement=True)
    command["argv"] = ["no-such-program-omn27896"]
    result = _run(tmp_path, _overlay(command), files={})
    assert result.failure_code == "reader-not-started"


def test_a_counted_opener_with_no_listed_command_is_red(tmp_path: Path) -> None:
    result = _run(
        tmp_path,
        _overlay(_command("placement", FRESH, placement=True)),
        files={**OPENER, "tests/test_a.py": OPENER["src/a.py"]},
    )
    assert result.failure_code == "uncovered-opener"
    # runtime code only: a test is counted by the census but is not a reader to start
    assert result.uncovered == ("demo:src/a.py",)


def test_no_listed_placement_is_red(tmp_path: Path) -> None:
    result = _run(tmp_path, _overlay(_command("inbox", FRESH, covers=("src/a.py",))))
    assert result.failure_code == "placement-missing"


def test_no_listed_command_is_red(tmp_path: Path) -> None:
    result = _run(tmp_path, _overlay(), files={})
    assert result.failure_code == "no-reader-command"


def test_the_commands_of_an_absent_repository_are_red(tmp_path: Path) -> None:
    overlay = _overlay(_command("placement", FRESH, placement=True))
    handler = _handler(tmp_path, overlay, {})
    result = handler.handle(ModelReaderRunRequest(correlation_id="c"))
    assert result.failure_code == "repo-absent"
    assert result.absent_repositories == ("demo",)


@pytest.mark.parametrize(
    ("script", "expected"), [(FRESH, 0), (OPENS_FILE, 1)], ids=["green", "red"]
)
def test_the_node_command_has_the_run_mode(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    script: str,
    expected: int,
) -> None:
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    repository = tmp_path / "demo"
    repository.mkdir()
    (repository / "a.py").write_text(OPENER["src/a.py"], encoding="utf-8")
    for arguments in (("init", "-q"), ("add", "a.py")):
        subprocess.run(
            ["git", "-C", str(repository), *arguments],
            check=True,
            env=scrub_git_location_env(os.environ),
        )
    command = _command(
        "placement", script.replace("2026-12-26T11:00:00Z", now), placement=True
    )
    data = yaml.safe_load((PACKAGE / "overlay.example.yaml").read_text())
    data["repositories"] = [
        {"name": "demo", "own_line": False, "reader_commands": [command]}
    ]
    overlay_file = tmp_path / "overlay.yaml"
    overlay_file.write_text(yaml.safe_dump(data), encoding="utf-8")
    code = main(
        ["--run-readers"],
        environ={
            "ONEX_LEDGER_CENSUS_OVERLAY": str(overlay_file),
            "ONEX_LEDGER_CENSUS_ROOT": str(tmp_path),
        },
    )
    out = capsys.readouterr().out
    assert code == expected, out
    assert "READER-RUN demo placement" in out
