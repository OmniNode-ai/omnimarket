# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26451: a check that calls ``onex`` runs where no ``onex`` script is installed.

The packages the verifier and a checkout are built from declare no ``onex``
script, so a check that called it did not run. The collector rewrites the word
to run the command line module in the environment the check set up.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from omnimarket.nodes.node_dod_verify.handlers.handler_onex_command import (
    HandlerOnexCommand,
)
from omnimarket.nodes.node_dod_verify.models.model_onex_command import (
    ModelOnexCommandRequest,
    ModelOnexCommandResult,
)
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)
from omnimarket.nodes.node_dod_verify.services.integration_proof_budget import (
    integration_proof_ceiling_s,
)

pytestmark = pytest.mark.unit

_COLLECTOR = "omnimarket.nodes.node_dod_verify.services.evidence_collector"
_CLI = "-m omnibase_core.cli.cli_commands"
_VERIFIER = "/verifier env/bin/python"
_QUOTED = f"'{_VERIFIER}'"


def _script(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def _handled(
    command: str,
    search_path: str = "/nonexistent",
    *,
    interpreter: str = _VERIFIER,
    cwd: str = "/nonexistent",
) -> ModelOnexCommandResult:
    return HandlerOnexCommand.handle(
        ModelOnexCommandRequest(
            command=command,
            staged_path=search_path,
            interpreter=interpreter,
            cwd=cwd,
        )
    )


def _rewritten(command: str, search_path: str = "/nonexistent") -> str:
    return _handled(command, search_path).command


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("onex --help", f"{_QUOTED} {_CLI} --help"),
        ("true && onex node n", f"true && {_QUOTED} {_CLI} node n"),
        ("set -eu\nonex node n", f"set -eu\n{_QUOTED} {_CLI} node n"),
        ('x="$(onex node n)"', f'x="$({_QUOTED} {_CLI} node n)"'),
        ("A='b c' onex node n", f"A='b c' {_QUOTED} {_CLI} node n"),
        ("env -u X timeout=1 onex q", f"env -u X timeout=1 {_QUOTED} {_CLI} q"),
        ("timeout 60 onex q", f"timeout 60 {_QUOTED} {_CLI} q"),
        ("if true; then onex q; fi", f"if true; then {_QUOTED} {_CLI} q; fi"),
        ("bash -o pipefail -c 'onex q'", f"bash -o pipefail -c '{_QUOTED} {_CLI} q'"),
        (
            "env -i HOME=/h PATH=.venv/bin:/bin onex setup",
            f"env -i HOME=/h PATH=.venv/bin:/bin python {_CLI} setup",
        ),
        (
            'export PATH="$d:$PATH"; onex q',
            f'export PATH="$d:$PATH"; python {_CLI} q',
        ),
        (
            "env A=1 uv run --locked onex node n",
            f"env A=1 uv run --locked python {_CLI} node n",
        ),
        ("uv run -- onex q", f"uv run -- python {_CLI} q"),
        ("uv run bash -c 'onex q'", f"uv run bash -c 'python {_CLI} q'"),
        (
            "onex lab-work run -- uv run pytest x",
            f"{_QUOTED} {_CLI} lab-work run -- uv run pytest x",
        ),
    ],
)
def test_onex_in_command_position_runs_the_module(command: str, expected: str) -> None:
    assert _rewritten(command) == expected


@pytest.mark.parametrize(
    "command",
    [
        "grep -F 'onex run-node' notes.md",
        "cat docs/scripts/onex.md",
        ".venv/bin/onex setup",
        "onex-ledger --help",
        "echo onex",
    ],
)
def test_other_words_are_left_as_written(command: str) -> None:
    assert _rewritten(command) == command


def test_an_installed_onex_keeps_its_command(tmp_path: Path) -> None:
    installed = _script(tmp_path / "bin" / "onex", "true")
    assert _rewritten("onex q", str(installed.parent)) == "onex q"
    assert _rewritten("uv run --frozen onex q", str(installed.parent)) == (
        f"uv run --frozen python {_CLI} q"
    )


@pytest.mark.parametrize(
    "command",
    [
        "env -i PATH=.venv/bin:/bin onex setup",
        'env -i HOME=/h PATH="$prefix/bin:/bin" onex setup',
        "PATH=/nonexistent onex q",
    ],
)
def test_a_command_that_names_its_path_is_judged_on_that_path(
    tmp_path: Path, command: str
) -> None:
    """A host's own ``onex`` is out of reach of a command that replaces PATH."""
    host = _script(tmp_path / "host" / "onex", "true")
    assert _rewritten(command, str(host.parent)).endswith(
        f"python {_CLI} {command.split(' onex ')[1]}"
    )


@pytest.mark.parametrize(
    "command",
    [
        'env PATH="$PATH" onex q',
        'env PATH="${PATH}" onex q',
        "env -i PATH=tools onex q",
        'env -i PATH="$PWD/tools" onex q',
    ],
)
def test_a_path_that_holds_onex_keeps_the_command(tmp_path: Path, command: str) -> None:
    tools = _script(tmp_path / "tools" / "onex", "true").parent
    assert _handled(command, str(tools), cwd=str(tmp_path)).command == command


def test_the_console_script_beside_the_interpreter_is_put_on_the_path(
    tmp_path: Path,
) -> None:
    beside = _script(tmp_path / "venv" / "onex", "true").parent
    result = _handled("onex q", interpreter=str(beside / "python3"))
    assert result.command == "onex q"
    assert result.staged_path == os.pathsep.join([str(beside), "/nonexistent"])


def test_the_search_path_is_the_process_one_when_nothing_is_staged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installed = _script(tmp_path / "bin" / "onex", "true")
    monkeypatch.setenv("PATH", str(installed.parent))
    result = HandlerOnexCommand.handle(
        ModelOnexCommandRequest(
            command="onex q", staged_path=None, interpreter=_VERIFIER
        )
    )
    assert result.command == "onex q"
    assert result.staged_path is None


def _run(command: str) -> tuple[bool, str]:
    return EvidenceCollector()._run_command_check(
        {"check_type": "command", "check_value": command}, "OMN-26451"
    )


@pytest.fixture
def no_onex_anywhere(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A PATH with no ``onex``, and a verifier interpreter with none beside it."""
    verifier = _script(
        tmp_path / "verifier" / "python", f'exec "{sys.executable}" "$@"'
    )
    monkeypatch.setattr(f"{_COLLECTOR}.sys.executable", str(verifier))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")


@pytest.mark.usefixtures("no_onex_anywhere")
def test_bare_onex_runs_the_command_line_of_the_verifier() -> None:
    ok, message = _run("onex --help | grep -F -q 'Usage:'")
    assert ok, message


@pytest.mark.usefixtures("no_onex_anywhere")
def test_an_environment_the_check_puts_first_runs_its_own_code(tmp_path: Path) -> None:
    bin_dir = tmp_path / "head" / "bin"
    _script(bin_dir / "python", 'echo "head-env $*"')
    ok, message = _run(
        f'env PATH="{bin_dir}:$PATH" onex node probe '
        f"| grep -x 'head-env {_CLI} node probe'"
    )
    assert ok, message


def test_uv_run_onex_does_not_fall_through_to_a_host_onex(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``uv run`` asks for the project's command line, not the one the host holds."""
    installed = _script(tmp_path / "installed" / "onex", 'echo "installed $*"')
    project = tmp_path / "project" / "bin"
    _script(project / "python", 'echo "project-env $*"')
    _script(tmp_path / "tools" / "uv", f'shift 2\nPATH="{project}:$PATH" exec "$@"')
    monkeypatch.setenv(
        "PATH",
        os.pathsep.join(
            [str(tmp_path / "tools"), str(installed.parent), "/usr/bin:/bin"]
        ),
    )
    ok, message = _run(
        f"env X=1 uv run --locked onex probe | grep -x 'project-env {_CLI} probe'"
    )
    assert ok, message


@pytest.mark.usefixtures("no_onex_anywhere")
def test_a_command_that_is_not_installed_still_fails() -> None:
    ok, message = _run("onex --help && omn26451-command-that-is-not-installed")
    assert not ok, message
    assert "omn26451-command-that-is-not-installed" in message


def test_a_rewritten_lab_work_check_still_gets_the_bus_lane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rewritten command is still read as an ``onex lab-work`` check."""
    verifier = _script(
        tmp_path / "verifier" / "python", 'echo "$ONEX_LAB_WORK_BUS_LANE $*"'
    )
    monkeypatch.setattr(f"{_COLLECTOR}.sys.executable", str(verifier))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.delenv("ONEX_LAB_WORK_BUS_LANE", raising=False)
    monkeypatch.delenv("ONEX_DOD_VERIFY_SCM_BUS_LANE", raising=False)
    ok, message = _run(f"onex lab-work run | grep -x 'dev {_CLI} lab-work run'")
    assert ok, message


def test_a_relative_path_is_read_from_the_directory_of_the_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNI_HOME", str(tmp_path))
    _script(tmp_path / "tools" / "onex", 'echo "tools $*"')
    ok, message = EvidenceCollector()._run_command_check(
        {
            "check_type": "command",
            "check_value": "env -i PATH=tools:/usr/bin:/bin onex q | grep -x 'tools q'",
            "cwd": str(tmp_path),
        },
        "OMN-26451",
    )
    assert ok, message


def test_no_directory_is_added_where_no_script_is_beside_the_interpreter() -> None:
    assert _handled("onex q").staged_path == "/nonexistent"


def test_an_installed_onex_is_not_overtaken_by_the_one_beside_the_interpreter(
    tmp_path: Path,
) -> None:
    installed = _script(tmp_path / "installed" / "onex", "true").parent
    beside = _script(tmp_path / "venv" / "onex", "true").parent
    result = _handled("onex q", str(installed), interpreter=str(beside / "python3"))
    assert result.staged_path == str(installed)


@pytest.mark.parametrize(
    "command",
    [
        "onex lab-work run --timeout 600 -- true",
        "env X=1 onex lab-work run --timeout 600 -- true",
        "uv run onex lab-work run --timeout 600 -- true",
        "uv run --frozen onex lab-work run --timeout 600 -- true",
        'env PATH="/usr/bin:$PATH" onex lab-work run --timeout 600 -- true',
    ],
)
@pytest.mark.parametrize(
    "interpreter", ["/v/bin/python", "/v/bin/python3.12", _VERIFIER]
)
def test_the_rewritten_form_keeps_the_declared_wait(
    command: str, interpreter: str
) -> None:
    rewritten = _handled(command, interpreter=interpreter).command
    assert _CLI in rewritten
    assert integration_proof_ceiling_s(rewritten) == 630.0


@pytest.mark.parametrize(
    "command",
    [
        f"echo python {_CLI} lab-work run --timeout 600",
        f"env true {_CLI} lab-work run --timeout 600",
        f"python {_CLI} node x --timeout 600",
        "python -m other.cli_commands lab-work run --timeout 600",
        "python -m omnibase_core_cli.cli_commands lab-work run --timeout 600",
        "python -m omnibase_core.cli_cli_commands lab-work run --timeout 600",
    ],
)
def test_no_other_command_declares_a_wait_by_looking_like_the_module_form(
    command: str,
) -> None:
    assert integration_proof_ceiling_s(command) is None


@pytest.mark.usefixtures("no_onex_anywhere")
def test_a_lab_work_check_waits_as_long_as_it_declares_where_no_onex_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, float]] = []

    def record(
        self: EvidenceCollector,
        cmd_str: str,
        run_cwd: str | None,
        run_env: dict[str, str] | None,
        timeout_s: float,
        interpreter_routed: bool,
    ) -> tuple[bool, str]:
        seen.append((cmd_str, timeout_s))
        return True, "recorded"

    monkeypatch.setattr(EvidenceCollector, "_execute_command_check", record)
    ok, message = _run("onex lab-work run --timeout 870 -- true")
    assert ok, message
    ((command, timeout_s),) = seen
    assert _CLI in command
    assert timeout_s == 900.0
