# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex doctor`` says what to fix, and ``onex health`` agrees (OMN-26620 AC195).

Every case runs the customer's launcher, the function the ``onex`` script calls.

Failure modes, listed before the code:

H1  a check that needs fixing, or one that works, is left out or under the other heading
H2  the skipped checks fill the page, or nothing says how many and how to see them
H3  ``--verbose`` does not list every check
H4  ``--json`` or the exit code of ``onex doctor`` is no longer omnibase_core's own
H5  ``onex health`` says all is well while ``onex doctor`` says no model is set up
H6  ``onex health --json`` says something else than its page
H7  ``onex health --component core`` is judged by the models too
H8  a person is told to make an identity by hand, though adding a model makes it
H9  the command group that other programs share is changed
H10 a line that a check prints ends the page in an error
H11 a check that failed, or that could not tell, is said to be skipped
"""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from click.testing import CliRunner
from omnibase_core.enums.enum_doctor_category import EnumDoctorCategory
from omnibase_core.enums.enum_health_status_value import EnumHealthStatusValue
from omnibase_core.models.doctor.model_doctor_check_result import (
    ModelDoctorCheckResult,
)

import omnimarket

pytestmark = pytest.mark.unit

LAUNCHER = "omnimarket.nodes.node_onex_sign_in_effect.launcher"
NO_MODEL = "No model is set up"
MODEL_CHECK = "Delegation local model"

OK, BAD, POOR, SKIPPED = (
    EnumHealthStatusValue.HEALTHY,
    EnumHealthStatusValue.UNHEALTHY,
    EnumHealthStatusValue.DEGRADED,
    EnumHealthStatusValue.UNKNOWN,
)
Row = tuple[str, EnumHealthStatusValue, str]

WORKS: list[Row] = [("Python version", OK, "3.13"), ("Cloud gateway", OK, "Answering.")]
LEFT: list[Row] = [
    ("PostgreSQL", SKIPPED, "Skipped: no address"),
    ("Cloud key", SKIPPED, "None."),
]
BROKEN: list[Row] = [
    ("Dashboard", BAD, "It stopped. Fix: onex dashboard start"),
    ("Sign-in", POOR, "It ends today. Fix: onex login"),
]


@pytest.fixture
def found(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[Row]:
    """What the checks of this computer answer; omnibase_core reports it as always."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("ONEX_ENV", raising=False)
    rows: list[Row] = []
    registry = importlib.import_module("omnibase_core.doctor.doctor_registry")
    monkeypatch.setattr(
        registry.DoctorRegistry,
        "run_all",
        lambda _self: [
            ModelDoctorCheckResult(
                name=name,
                category=EnumDoctorCategory.SERVICES,
                status=status,
                message=message,
                duration_ms=7,
            )
            for name, status, message in rows
        ],
    )
    return rows


def _run(typed: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    code = 0
    try:
        importlib.import_module(LAUNCHER).main(typed)
    except SystemExit as ended:
        code = int(ended.code or 0)
    return code, capsys.readouterr().out


def _core(*args: str) -> tuple[int, str]:
    """What omnibase_core's own ``doctor`` prints."""
    module = importlib.import_module("omnibase_core.cli.cli_doctor")
    said = CliRunner().invoke(module.doctor, list(args))
    return said.exit_code, said.stdout


def test_ac195_what_needs_fixing_comes_first_then_what_works(
    found: list[Row], capsys: pytest.CaptureFixture[str]
) -> None:
    """H1, H2."""
    found += [*LEFT[:1], *WORKS, *BROKEN, *LEFT[1:]]
    code, said = _run(["doctor"], capsys)
    lines = [line.strip() for line in said.splitlines() if line.strip()]
    assert lines == [
        "Needs fixing (2)",
        "✗ Dashboard — It stopped. Fix: onex dashboard start",
        "✗ Sign-in — It ends today. Fix: onex login",
        "Working (2)",
        "✓ Python version — 3.13",
        "✓ Cloud gateway — Answering.",
        "2 checks have no result. See why: onex doctor --verbose",
    ]
    assert code == 1


def test_ac195_nothing_to_fix_is_said_first(
    found: list[Row], capsys: pytest.CaptureFixture[str]
) -> None:
    """H1, H2: and no line about skipped checks when none was."""
    found += WORKS
    code, said = _run(["doctor"], capsys)
    assert said.splitlines()[0] == "Nothing needs fixing."
    assert "--verbose" not in said
    assert code == 0


def test_ac195_a_failed_check_that_a_model_repairs_is_named(
    found: list[Row], capsys: pytest.CaptureFixture[str]
) -> None:
    """H8, H11: it needs no work of its own, and it is not one of the others."""
    found += [
        *WORKS,
        (MODEL_CHECK, BAD, f"{NO_MODEL}. Fix: onex models add"),
        ("Delegation identity", BAD, "None yet. Fix: onex local init"),
        *LEFT[:1],
    ]
    code, said = _run(["doctor"], capsys)
    lines = [line.strip() for line in said.splitlines() if line.strip()]
    assert lines[:2] == [
        "Needs fixing (1)",
        f"✗ {MODEL_CHECK} — {NO_MODEL}. Fix: onex models add",
    ]
    assert lines[-2:] == [
        "Adding a model also settles: Delegation identity",
        "1 check has no result. See why: onex doctor --verbose",
    ]
    assert "onex local init" not in said
    assert code == 1


@pytest.mark.parametrize(
    "typed", [["doctor", "--verbose"], ["doctor", "-v"], ["--verbose", "doctor"]]
)
def test_ac195_verbose_is_the_whole_list(
    found: list[Row], capsys: pytest.CaptureFixture[str], typed: list[str]
) -> None:
    """H3."""
    found += [*WORKS, *BROKEN, *LEFT]
    code, said = _run(typed, capsys)
    assert all(name in said for name, _, _ in [*WORKS, *BROKEN, *LEFT])
    assert (code, said) == _core()


@pytest.mark.parametrize("rows", [WORKS, [*WORKS, *BROKEN, *LEFT]], ids=["ok", "bad"])
def test_ac195_the_json_and_the_exit_code_stay_as_they_are(
    found: list[Row], capsys: pytest.CaptureFixture[str], rows: list[Row]
) -> None:
    """H4."""
    found += rows
    assert _run(["doctor", "--json"], capsys) == _core("--json")
    assert _run(["doctor"], capsys)[0] == _core()[0]


def test_ac195_a_line_a_check_prints_does_not_end_it(
    found: list[Row],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """H10: the whole list is shown instead."""
    found += [*WORKS, *BROKEN]
    registry = importlib.import_module("omnibase_core.doctor.doctor_registry")
    answers = registry.DoctorRegistry.run_all
    monkeypatch.setattr(
        registry.DoctorRegistry,
        "run_all",
        lambda self: print("a note") or answers(self),
    )
    code, said = _run(["doctor"], capsys)
    assert code == 1
    assert all(name in said for name, _, _ in [*WORKS, *BROKEN])


# -- the real checks, in a program of its own -------------------------------------


def _onex(home: Path, *typed: str) -> tuple[int, str]:
    here = str(Path(omnimarket.__file__).parents[1])  # the code under test
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            f"import sys; from {LAUNCHER} import main; main(sys.argv[1:])",
            *typed,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=240,
        stdin=subprocess.DEVNULL,
        env={"HOME": str(home), "PATH": "/usr/bin:/bin", "PYTHONPATH": here},
    )
    assert "Traceback" not in done.stderr, done.stderr
    return done.returncode, done.stdout


def test_ac195_health_agrees_that_no_model_is_set_up(tmp_path: Path) -> None:
    """H5, H6, H7, H8, on a computer where onex was just installed."""
    code, said = _onex(tmp_path, "doctor")
    fixing, _, works = said.partition("Working (")
    assert code == 1
    assert NO_MODEL in fixing
    assert NO_MODEL not in works
    assert "onex local init" not in said

    code, said = _onex(tmp_path, "health")
    assert code == 1
    assert NO_MODEL in said
    assert "All health checks passed" not in said

    code, said = _onex(tmp_path, "health", "--json")
    report = json.loads(said)
    [row] = [row for row in report["checks"] if row["name"] == MODEL_CHECK]
    assert (code, report["overall"], row["healthy"]) == (1, "unhealthy", False)
    assert NO_MODEL in row["message"]

    code, said = _onex(tmp_path, "health", "--component", "core")
    assert (code, NO_MODEL in said) == (0, False)
    assert "Core imports" in said


@pytest.fixture
def model_server() -> Iterator[str]:
    class Answers(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = json.dumps({"object": "list", "data": [{"id": "m"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Answers)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def test_ac195_both_are_content_with_a_model(tmp_path: Path, model_server: str) -> None:
    """H5 control: a model that answers is a pass for both."""
    settings = tmp_path / ".omninode" / "delegation" / "bifrost_overrides.yaml"
    settings.parent.mkdir(parents=True)
    settings.write_text(
        "backends:\n"
        "  - backend_id: local-url\n"
        f'    endpoint_url: "{model_server}/v1/chat/completions"\n'
        '    model_name: "m"\n'
        "    tier: local\n",
        encoding="utf-8",
    )
    _, said = _onex(tmp_path, "doctor")
    assert f"✓ {MODEL_CHECK}" in said, said
    code, said = _onex(tmp_path, "health")
    assert code == 0, said
    assert MODEL_CHECK in said
    assert "All health checks passed" in said


def test_ac195_the_shared_command_group_is_left_alone() -> None:
    """H9: and it can still load what the launcher loaded."""
    here = str(Path(omnimarket.__file__).parents[1])
    program = (
        "import click\n"
        f"from {LAUNCHER} import _core_cli\n"
        "from omnibase_core.cli.cli_commands import cli\n"
        "ctx = click.Context(cli)\n"
        "assert _core_cli().get_command(ctx, 'delegate') is not None\n"
        "assert _core_cli().get_command(ctx, 'delegate') is not None\n"
        "assert cli.get_command(ctx, 'delegate') is not None\n"
        "print(cli.get_command(ctx, 'doctor').callback.__module__)\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", program],
        capture_output=True,
        text=True,
        check=False,
        timeout=240,
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": here},
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "omnibase_core.cli.cli_doctor"
