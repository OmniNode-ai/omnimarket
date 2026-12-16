# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Review round 2 of OMN-26620 amendments 24 and 26: `onex stack` and the /docker keys (findings 4, 6, 7, 9, 10, 11).

Failure modes, written before the change:
  logs_needs_a_service     `onex stack logs` fails without database or events, and prints no onex heading (AC162)
  reset_json_not_json      `onex stack reset --json` without --yes prints sentences, not one JSON object (AC163)
  stop_skips_ready         `onex stack stop` says "off" or "did not stop" where Docker is missing, denied or has no compose (AC164)
  stop_not_json            the /docker stop reads onex's own sentence through engine_problem, so a failed quit says "did not stop" (AC164)
  key_shows_cli_sentence   a failed ctrl+r or delete shows the CLI's retry-less sentence, not the key's own (AC164)
  open_app_untested        Docker Desktop without `docker desktop` is opened with `open -a Docker`, and no test runs it (AC159)
  step_bar_untested        s with Docker off shows no steps and no Linux, timeout or unavailable outcome in a test (AC159)
  cli_tui_differ           a /docker key runs other compose arguments than the onex CLI command (AC161)
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from omnimarket.nodes.node_docker_engine_effect.handlers import (
    handler_docker_engine as docker_engine,
)
from omnimarket.nodes.node_onex_setup_effect import cli_stack
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    ExitsBackend,
    StackCliBackend,
    app,
    command,
    offline,
    panels,
    replies,
    screen_text,
    settle,
    start,
    text_in,
    until,
)
from tests.unit.nodes.node_onex_setup_effect.test_stack_commands_omn26620_a24 import (
    DOCKER_TEXT,
    LEAKS,
    FakeDocker,
    _invoke,
    _record,
    docker,
    engine_up,
)

__all__ = ["docker", "engine_up", "offline", "pytestmark"]
pytestmark = pytest.mark.unit

WORDS = tui_design().words
DOCKER_OFF = "Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?"


def _json(args: list[str]) -> dict[str, Any]:
    result = _invoke(args)
    parsed = json.loads(result.output)
    assert isinstance(parsed, dict), result.output
    return parsed


# F7: `onex stack logs [database|events]` ------------------------------------


def test_f7_logs_without_a_service_shows_both_under_onex_names(
    docker: FakeDocker, engine_up: None
) -> None:
    docker.answers["postgres"] = (0, "", "database system is ready")
    docker.answers["redpanda"] = (0, "", "started the event bus")
    result = _invoke(["logs"])
    assert result.exit_code == 0, result.output
    assert docker.compose_verbs() == [
        ["logs", "--no-color", "--tail", "200", "postgres"],
        ["logs", "--no-color", "--tail", "200", "redpanda"],
    ]
    names = tui_design().docker.names
    text = result.output
    assert text.index(names["postgres"]) < text.index("database system is ready")
    assert text.index("database system is ready") < text.index(names["redpanda"])
    assert text.index(names["redpanda"]) < text.index("started the event bus")


def test_f7_one_service_gets_its_heading_and_only_its_lines(
    docker: FakeDocker, engine_up: None
) -> None:
    docker.answers["redpanda"] = (0, "", "started the event bus")
    result = _invoke(["logs", "events", "--lines", "7"])
    assert result.exit_code == 0, result.output
    assert docker.compose_verbs() == [["logs", "--no-color", "--tail", "7", "redpanda"]]
    names = tui_design().docker.names
    assert names["redpanda"] in result.output
    assert names["postgres"] not in result.output


# F9: reset --json is always one JSON object -----------------------------------


@pytest.mark.parametrize("stdin", ["no\n", "\n", ""])
def test_f9_reset_json_without_yes_that_is_declined_prints_one_json_object(
    docker: FakeDocker, engine_up: None, stdin: str
) -> None:
    result = _invoke(["reset", "--json"], stdin)
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["ok"] is False
    assert report["note"] == WORDS["stack_reset_kept"]
    assert docker.compose_verbs() == []


# F10: stop goes through _ready, logs err or out, and has --json -------------


def test_f10_stop_json_has_the_same_fields_as_start(
    docker: FakeDocker, engine_up: None
) -> None:
    report = _json(["stop", "--json"])
    assert set(report) == {"ok", "note", "log", "problem", "cause"}
    assert report["ok"] is True
    assert report["note"] == tui_design().docker.stopped
    assert docker.compose_verbs() == [["down"]]


@pytest.mark.parametrize(
    ("engine", "sentence", "problem"),
    [
        ((127, "", ""), "stack_docker_missing", "unavailable"),
        (
            (1, "permission denied while trying to connect", ""),
            "stack_docker_permission",
            "permission",
        ),
        ((1, DOCKER_OFF, ""), "stack_docker_off", "unavailable"),
    ],
    ids=["missing", "permission", "off"],
)
def test_f10_stop_says_why_docker_cannot_be_used(
    docker: FakeDocker,
    monkeypatch: pytest.MonkeyPatch,
    engine: tuple[int, str, str],
    sentence: str,
    problem: str,
) -> None:
    monkeypatch.setattr(docker_engine, "_run", lambda *_, **__: engine)
    report_run = _invoke(["stop", "--json"])
    assert report_run.exit_code == 1
    report = json.loads(report_run.output)
    assert report["note"] == WORDS[sentence]
    assert report["problem"] == problem
    plain = _invoke(["stop"])
    assert WORDS[sentence] in plain.output
    assert docker.compose_verbs() == []


def test_f10_stop_without_compose_says_so(
    docker: FakeDocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        docker_engine,
        "_run",
        lambda cmd, **_: (
            (0, "", "27.3.1")
            if cmd[:2] == ["docker", "info"]
            else (1, "docker: 'compose' is not a docker command.", "")
        ),
    )
    result = _invoke(["stop"])
    assert WORDS["stack_no_compose"] in result.output
    assert "is not a docker command" not in result.output


def test_f10_stop_keeps_docker_text_from_stdout_when_stderr_is_empty(
    docker: FakeDocker, engine_up: None, tmp_path: Path
) -> None:
    docker.answers[" down"] = (1, "", DOCKER_TEXT)
    result = _invoke(["stop"])
    assert result.exit_code != 0
    assert not any(leak in result.output for leak in LEAKS), result.output
    assert "EADDRINUSE" in (tmp_path / ".onex" / "logs" / "stack.log").read_text()


def test_f10_quitting_docker_failing_after_the_stack_stopped_says_quit_failed(
    docker: FakeDocker, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli_stack.sys, "platform", "darwin")

    def engine(cmd: list[str]) -> tuple[int, str, str]:
        if cmd[:3] == ["docker", "desktop", "stop"]:
            return 1, "quit failed at /var/run/docker.sock errno 5", ""
        return 0, "", ""

    monkeypatch.setattr(
        docker_engine, "_run", lambda cmd, **_: _record(docker.calls, cmd, engine(cmd))
    )
    run = _invoke(["stop", "--docker", "--yes", "--json"])
    assert run.exit_code == 1
    report = json.loads(run.output)
    assert report["ok"] is False
    assert report["note"] == WORDS["stack_docker_quit_failed"]
    assert docker.compose_verbs() == [["down"]]
    assert not any(leak in run.output for leak in LEAKS)
    assert "errno 5" in (tmp_path / ".onex" / "logs" / "stack.log").read_text()


# F4: `open -a Docker` when Docker Desktop has no `docker desktop` command ----


def test_f4_without_the_desktop_cli_start_opens_the_docker_app(
    docker: FakeDocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_stack.sys, "platform", "darwin")
    state = {"up": False}

    def engine(cmd: list[str]) -> tuple[int, str, str]:
        joined = " ".join(cmd)
        if joined == "open -a Docker":
            state["up"] = True
            return 0, "", ""
        if joined.startswith("docker desktop --help"):
            return 1, "docker: 'desktop' is not a docker command.", ""
        if joined.startswith("docker info"):
            return (0, "", "27.3.1") if state["up"] else (1, DOCKER_OFF, "")
        return 0, "", ""

    monkeypatch.setattr(
        docker_engine, "_run", lambda cmd, **_: _record(docker.calls, cmd, engine(cmd))
    )
    result = _invoke(["start"])
    assert result.exit_code == 0, result.output
    joined = [" ".join(c) for c in docker.calls]
    assert "open -a Docker" in joined
    assert "docker desktop start" not in joined
    assert joined.index("open -a Docker") < next(
        i for i, c in enumerate(joined) if c.endswith("up -d")
    )


# F4 / F11 on the /docker page -------------------------------------------------

RUNNING = {
    "stack": [
        {"name": "postgres", "state": "running"},
        {"name": "redpanda", "state": "running"},
    ]
}
DOWN = {"stack": [], "problem": "unavailable"}


def _flat(text: str) -> str:
    return " ".join(text.replace("│", " ").split())


def _stack_panel(made: Any) -> str:
    """What the Self-hosted stack panel says, its own words only (the page has a second panel)."""
    return _flat(text_in(made, panels(made)["Self-hosted stack"]))


def _report(note: str, *, problem: str | None = None, cause: str | None = None) -> str:
    return json.dumps(
        {"ok": False, "note": note, "log": "", "problem": problem, "cause": cause}
    )


async def _open(pilot: Any) -> None:
    await start(pilot)
    await command(pilot, "docker")
    await settle(pilot, 12)


async def test_f4_the_step_bar_shows_while_docker_starts_and_then_goes() -> None:
    gate: dict[str, Any] = {}

    class Gated(Backend):
        async def capture(
            self, argv: tuple[str, ...], stdin: str | None = None
        ) -> tuple[int, str, str]:
            if argv[:2] == ("stack", "start"):
                self.calls.append(argv)
                await gate["open"].wait()
                return 0, json.dumps({"ok": True, "note": "ok", "log": ""}), ""
            return await super().capture(argv, stdin)

    gate["open"] = asyncio.Event()
    backend = Gated(by_command={**replies(), ("stack", "status"): json.dumps(DOWN)})
    made = app(backend)
    async with made.run_test(size=(140, 40)) as pilot:
        await _open(pilot)
        await pilot.press("s")
        await settle(pilot, 12)
        steps = made.screen.query_one("#docker-steps")
        assert steps.display is True
        assert WORDS["docker_step_start"] in screen_text(made)
        gate["open"].set()
        await settle(pilot, 16)
        assert steps.display is False


@pytest.mark.parametrize(
    ("sentence", "problem"),
    [
        ("stack_docker_start_linux", None),
        ("stack_docker_timeout", None),
        ("docker_unavailable", "unavailable"),
    ],
    ids=["linux", "timeout", "unavailable"],
)
async def test_f4_s_with_docker_off_shows_each_outcome_in_onex_words(
    sentence: str, problem: str | None
) -> None:
    note = WORDS[sentence]
    body = (
        _report(note, problem="unavailable") if problem else _report(note, cause=note)
    )
    backend = ExitsBackend(
        {("stack", "start"): (1, body)},
        by_command={**replies(), ("stack", "status"): json.dumps(DOWN)},
    )
    made = app(backend)
    async with made.run_test(size=(140, 40)) as pilot:
        await _open(pilot)
        await pilot.press("s")
        await settle(pilot, 16)
        text = _stack_panel(made)
    assert _flat(note) in text, text


# F10 on the page: stop reads note and problem from the JSON ------------------


async def _stop(backend: Backend, *, quit_docker: bool) -> str:
    made = app(backend)
    async with made.run_test(size=(140, 40)) as pilot:
        await _open(pilot)
        await pilot.press("s")
        await settle(pilot)
        target = "#stop-docker" if quit_docker else "#stop-yes"
        # The stop window opens after the page has asked which containers run; a
        # fixed pause clicks the page behind it on a loaded runner.
        assert await until(pilot, lambda: bool(made.screen.query(target))), target
        await pilot.click(target)
        await settle(pilot, 16)
        # The page redraws its panels once the stop reply has come back.
        assert await until(pilot, lambda: "Self-hosted stack" in panels(made))
        return _stack_panel(made)


async def test_f10_stop_json_is_what_the_page_runs_and_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_stack.sys, "platform", "darwin")
    monkeypatch.setattr(cli_stack, "other_containers", lambda: [])
    assert "--json" in tui_design().docker.stop
    assert "--json" in tui_design().docker.stop_docker
    quit_failed = WORDS["stack_docker_quit_failed"]
    backend = ExitsBackend(
        {("stack", "stop"): (1, _report(quit_failed))},
        by_command={**replies(), ("stack", "status"): json.dumps(RUNNING)},
    )
    text = await _stop(backend, quit_docker=True)
    assert _flat(quit_failed) in text, text
    assert _flat(WORDS["docker_stop_failed"]) not in text


async def test_f10_stop_with_docker_refusing_access_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_stack.sys, "platform", "darwin")
    monkeypatch.setattr(cli_stack, "other_containers", lambda: [])
    refused = WORDS["stack_docker_permission"]
    backend = ExitsBackend(
        {("stack", "stop"): (1, _report(refused, problem="permission"))},
        by_command={**replies(), ("stack", "status"): json.dumps(RUNNING)},
    )
    text = await _stop(backend, quit_docker=False)
    assert _flat(WORDS["docker_permission"]) in text, text


# F11: ctrl+r and delete show the key's own sentence on a real CLI failure ---


async def _key(backend: Backend, name: str) -> str:
    made = app(backend)
    async with made.run_test(size=(140, 40)) as pilot:
        await _open(pilot)
        if name == "restart":
            await pilot.press("ctrl+r")
        else:
            await pilot.press("delete")
            await settle(pilot)
            await pilot.press(*"reset")
            await pilot.press("enter")
        await settle(pilot, 16)
        return _stack_panel(made)


@pytest.mark.parametrize("name", ["restart", "reset"])
async def test_f11_a_failed_key_shows_the_page_sentence_with_its_own_key(
    name: str,
) -> None:
    cli_sentence = WORDS[f"stack_{name}_failed"]
    backend = ExitsBackend(
        {("stack", name): (1, _report(cli_sentence))},
        by_command={**replies(), ("stack", "status"): json.dumps(RUNNING)},
    )
    text = await _key(backend, name)
    assert _flat(WORDS[f"docker_{name}_failed"]) in text, text


@pytest.mark.parametrize("name", ["restart", "reset"])
async def test_f11_a_known_problem_or_cause_is_said_instead(name: str) -> None:
    backend = ExitsBackend(
        {
            ("stack", name): (
                1,
                _report(WORDS["stack_docker_off"], problem="unavailable"),
            )
        },
        by_command={**replies(), ("stack", "status"): json.dumps(RUNNING)},
    )
    text = await _key(backend, name)
    assert _flat(WORDS["docker_unavailable"]) in text, text


# F6 (AC161): the onex CLI and the /docker keys run the same compose arguments -

_PS = " ps "
_ROWS = "\n".join(
    json.dumps({"Service": s, "State": "running"}) for s in ("postgres", "redpanda")
)
#: name -> (the onex CLI command, whether the stack runs when the key is pressed)
_CLI = {
    "start": (["start"], False),
    "stop": (["stop"], True),
    "restart": (["restart"], True),
    "logs": (["logs"], True),
    "reset": (["reset", "--yes"], True),
    "status": (["status", "--json"], True),
}


def _verbs(fake: FakeDocker, name: str) -> list[list[str]]:
    verbs = fake.compose_verbs()
    if name == "status":
        return [v for v in verbs if v[0] == "ps"][:1]
    return [v for v in verbs if v[0] != "ps"]


@pytest.mark.parametrize("name", list(_CLI))
async def test_f6_each_docker_key_runs_the_compose_arguments_of_its_cli_command(
    name: str, docker: FakeDocker, engine_up: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    args, running = _CLI[name]
    if running:
        docker.answers[_PS] = (0, "", _ROWS)
    monkeypatch.setattr(cli_stack.sys, "platform", "linux")
    # The command runs its own event loop, so not on this one.
    ran = await asyncio.to_thread(CliRunner().invoke, cli_stack.stack_group, args)
    assert ran.exit_code == 0, ran.output
    from_cli = _verbs(docker, name)
    assert from_cli, f"onex stack {name} ran no compose command"

    docker.calls.clear()
    backend = StackCliBackend(by_command=replies())
    made = app(backend)
    async with made.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "docker")
        await until(pilot, lambda: bool(backend.calls), seconds=10.0)
        await settle(pilot, 12)
        docker.calls.clear()
        if name in ("start",):
            await pilot.press("s")
        elif name == "stop":
            await pilot.press("s")
            await settle(pilot, 12)
            await pilot.click("#stop-yes")
        elif name == "restart":
            await pilot.press("ctrl+r")
        elif name == "logs":
            await pilot.press("l")
        elif name == "reset":
            await pilot.press("delete")
            await settle(pilot, 12)
            await pilot.press(*"reset")
            await pilot.press("enter")
        else:
            await pilot.press("r")
        await until(pilot, lambda: bool(_verbs(docker, name)), seconds=6.0)
        await settle(pilot, 12)
    assert _verbs(docker, name) == from_cli


@pytest.mark.parametrize("desktop_cli", [True, False])
def test_ac175_failed_macos_launcher_never_polls(
    docker: FakeDocker,
    monkeypatch: pytest.MonkeyPatch,
    desktop_cli: bool,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(cli_stack.sys, "platform", "darwin")
    clock = {"t": 0.0}
    monkeypatch.setattr(cli_stack, "_now", lambda: clock["t"])
    monkeypatch.setattr(
        cli_stack, "_sleep", lambda s: clock.__setitem__("t", clock["t"] + s)
    )

    def run(cmd: list[str], **_: Any) -> tuple[int, str, str]:
        docker.calls.append(cmd)
        if cmd[:2] == ["docker", "info"]:
            return 1, DOCKER_OFF, ""
        if cmd[:3] == ["docker", "desktop", "--help"]:
            return (0, "", "") if desktop_cli else (1, "unknown command", "")
        return 1, "", "launcher detail for log only"

    monkeypatch.setattr(docker_engine, "_run", run)
    result = _invoke(["start"])
    assert result.exit_code == 1
    launch = ["docker", "desktop", "start"] if desktop_cli else ["open", "-a", "Docker"]
    assert launch in docker.calls
    assert clock["t"] == 0.0
    assert sum(cmd[:2] == ["docker", "info"] for cmd in docker.calls) == 1
    assert "OrbStack" in result.output
    assert "Colima" in result.output
    assert "onex stack start" in result.output
    assert "launcher detail" not in result.output
    log = (tmp_path / ".onex" / "logs" / "stack.log").read_text()
    assert "launcher detail" in log
    assert "Cannot connect to the Docker daemon" in log
    assert "press s" in _json(["start", "--json"])["cause"].lower()


def test_ac176_recovery_advice_does_not_assume_docker_desktop() -> None:
    design = Path(cli_stack.__file__).with_name("tui_design.yaml").read_text()
    assert "Open Docker Desktop" not in design


def test_ac177_missing_helper_keeps_docker_output_out_of_the_message(
    docker: FakeDocker, engine_up: None, tmp_path: Path
) -> None:
    raw = (
        'error getting credentials - err: exec: "docker-credential-osxkeychain": '
        "executable file not found in $PATH"
    )
    docker.answers[" up"] = (1, raw, "")
    result = _invoke(["start"])
    assert result.exit_code == 1
    assert "sign-in helper" in result.output
    assert "PATH" in result.output
    assert "docker-credential" not in result.output
    assert raw in (tmp_path / ".onex" / "logs" / "stack.log").read_text()
    report = _json(["start", "--json"])
    assert "press s" in report["cause"].lower()
    assert "onex stack start" in report["note"]
    assert "press s" not in report["note"].lower()
    assert cli_stack.start_cause("error getting status") is None


@pytest.mark.parametrize("reason", ["stack_docker_timeout", "stack_no_compose"])
async def test_ac178_start_reason_supersedes_only_the_failed_status_read(
    reason: str,
) -> None:
    note = WORDS[reason]
    backend = ExitsBackend(
        {
            ("stack", "status"): (
                0,
                json.dumps({"stack": [], "problem": "unreadable"}),
            ),
            ("stack", "start"): (1, _report(note, cause=note)),
        },
        by_command=replies(),
    )
    made = app(backend)
    async with made.run_test(size=(140, 40)) as pilot:
        await _open(pilot)
        assert "Couldn't read the stack" in _stack_panel(made)
        await pilot.press("s")
        await settle(pilot, 16)
        panel = _stack_panel(made)
        assert panel.count(_flat(note)) == 1, panel
        assert "Couldn't read the stack" not in panel
        await pilot.press("r")
        await settle(pilot, 12)
        refreshed = _stack_panel(made)
        assert refreshed.count(_flat(note)) == 1, refreshed
        assert "Couldn't read the stack" not in refreshed
        # The first Escape dismisses a visible error toast before leaving the tab.
        await pilot.press("escape")
        await settle(pilot)
        if "Self-hosted stack" in panels(made):
            await pilot.press("escape")
            await settle(pilot)
        assert "Self-hosted stack" not in panels(made)
        await command(pilot, "docker")
        assert await until(pilot, lambda: "Self-hosted stack" in panels(made))
        reopened = _stack_panel(made)
        assert reopened.count(_flat(note)) == 1, reopened
        assert "Couldn't read the stack" not in reopened
        backend.exits[("stack", "start")] = (0, json.dumps({"ok": True}))
        await pilot.press("s")
        await settle(pilot, 16)
        assert "Couldn't read the stack" in _stack_panel(made)
