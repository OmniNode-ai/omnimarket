"""The /docker tab's criteria the 2026-12-09 closer found unchecked (OMN-26689).

AC1: no Python code in the setup node lists the Docker tab; only tui_design.yaml does.
AC2: a missing Docker and a stopped Docker each get their own cause and fix.
AC3: Start on a stopped stack runs ``onex stack start --json`` once.
AC4: the tab reads the stack status again after Start.
"""

from __future__ import annotations

import ast
import asyncio
import re
from pathlib import Path

import pytest
from click.testing import CliRunner

from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _app,
    _Runner,
    _type,
)

pytestmark = pytest.mark.unit

_NODE = (
    Path(__file__).resolve().parents[4] / "src/omnimarket/nodes/node_onex_setup_effect"
)
_STATUS = ("stack", "status")
_START = ("stack", "start", "--json")
_STOPPED = (
    '{"stack": [{"name": "postgres", "state": "exited"},'
    ' {"name": "redpanda", "state": "exited"}]}'
)
# A literal that would list the tab from code: its slash command, its widget id
# or its label.
_TAB_LITERALS = frozenset({"/docker", "tab-docker", "Docker"})


def _literals_listing_the_tab(source: str) -> list[tuple[int, str]]:
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Constant) and node.value in _TAB_LITERALS:
            found.append((node.lineno, node.value))
    return found


def test_ac1_no_python_code_in_the_node_lists_the_docker_tab() -> None:
    """AC1: '... with no other code listing it'. The design lists it."""
    design = tui_design()
    assert "Docker" in [spec.label.strip() for spec in design.tabs]
    offenders = {
        str(path.relative_to(_NODE)): hits
        for path in sorted(_NODE.rglob("*.py"))
        if (hits := _literals_listing_the_tab(path.read_text(encoding="utf-8")))
    }
    assert not offenders, offenders


def test_ac1_the_scan_finds_a_hard_coded_entry() -> None:
    """Positive control: the scan sees the entry it exists to forbid."""
    planted = 'PALETTE = ["/model", "/docker"]\nTAB = "tab-docker"\n'
    assert sorted(value for _, value in _literals_listing_the_tab(planted)) == [
        "/docker",
        "tab-docker",
    ]


class _RealStartRunner(_Runner):
    """Runs the real ``onex stack start --json`` in-process, Docker probe included.

    The shared helper skips ensure_docker; AC2 is about what it says. The test
    fakes the engine probe and makes compose fail loudly, so no real Docker is
    ever reached."""

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:2] != ("stack", "start"):
            return await super().capture(argv, stdin)
        self.calls.append(argv)
        self.stdins.append(stdin)
        from click.testing import CliRunner

        from omnimarket.nodes.node_onex_setup_effect import cli_stack

        def invoke() -> tuple[int, str, str]:
            result = CliRunner().invoke(cli_stack.stack_group, list(argv[1:]))
            return result.exit_code, result.stdout, ""

        return await asyncio.to_thread(invoke)


async def _press_start(runner: _Runner):
    app = _app(runner)
    async with app.run_test(size=(120, 40)) as pilot:
        await _type(pilot, "/docker")
        await pilot.press("enter")
        for _ in range(8):
            await pilot.pause()
        before = sum(1 for call in runner.calls if call[:2] == _STATUS)
        await pilot.press("s")
        starting = tui_design().docker.started
        note = ""
        # Start runs in a worker: wait until its own sentence replaces "starting".
        for _ in range(200):
            await pilot.pause()
            note = str(app.screen.query_one("#xnote").render())
            if note.strip() and starting not in note:
                break
        for _ in range(8):
            await pilot.pause()
        after = sum(1 for call in runner.calls if call[:2] == _STATUS)
    return before, after, note


@pytest.mark.parametrize(
    ("code", "said", "cause", "fix"),
    [
        (127, "docker: command not found", "Docker isn't installed,", "docker.com"),
        (
            1,
            "Cannot connect to the Docker daemon at unix:///var/run/docker.sock."
            " Is the docker daemon running?",
            "Docker isn't running,",
            "systemctl start docker",
        ),
    ],
    ids=["not-installed", "daemon-down"],
)
async def test_ac2_start_names_its_own_cause_and_fix(
    code: int, said: str, cause: str, fix: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC2: a missing Docker is named as not installed, a stopped one as not
    running, and each sentence says what to do; Docker's own text is not shown."""
    from omnimarket.nodes.node_onex_setup_effect import cli_stack

    def engine(operation: str, timeout: int = 30) -> tuple[int, str, str]:
        return code, said, ""

    async def compose_reached(cmd):
        raise AssertionError(f"compose was reached: {cmd}")

    monkeypatch.setattr(cli_stack, "_engine", engine)
    monkeypatch.setattr(cli_stack, "docker_can_quit", lambda: False)
    monkeypatch.setattr(cli_stack, "run_compose", compose_reached)
    runner = _RealStartRunner([], by_command={_STATUS: '{"stack": []}'})
    _, _, note = await _press_start(runner)
    assert cause in note
    assert fix in note
    assert said not in note
    assert "\n" not in note.strip()
    # "one plain sentence": exactly one sentence end in the note.
    assert len(re.findall(r"[.!?](?:\s|$)", note.strip())) == 1, note


async def test_ac3_start_on_a_stopped_stack_runs_onex_stack_start_once() -> None:
    """AC3: Start sends exactly ``stack start --json`` once and asks for no path."""
    runner = _Runner(
        [],
        by_command={_STATUS: _STOPPED, ("stack", "start"): '{"ok": true}'},
    )
    await _press_start(runner)
    stack = [c for c in runner.calls if c[0] in ("stack", "setup") and c[:2] != _STATUS]
    assert stack == [_START], stack


async def test_ac4_the_tab_reads_the_status_again_after_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC4: '... refreshes it after Start'. The Stop half is in
    test_tab_shows_each_services_state_and_refreshes_after_start_and_stop.
    The page's 5-second poll (OMN-27473) is held off, so the read counted here
    is the one Start itself makes, not the next poll."""
    from omnimarket.nodes.node_onex_setup_effect import cli_tui

    monkeypatch.setattr(cli_tui, "_DOCKER_POLL_S", 3600.0)
    runner = _Runner(
        [],
        by_command={_STATUS: _STOPPED, ("stack", "start"): '{"ok": true}'},
    )
    before, after, _ = await _press_start(runner)
    assert before >= 1
    assert _START in runner.calls
    start_at = runner.calls.index(_START)
    assert any(call[:2] == _STATUS for call in runner.calls[start_at + 1 :])
    assert after > before


def test_ac3_stack_start_runs_compose_up_on_the_packaged_file_and_asks_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC3, second half: the stack start --json that Start sends brings up the
    packaged stack/compose.yaml and no other file, and reads no input. Docker
    readiness is stubbed and compose is captured, so no real Docker is reached."""
    from omnimarket.nodes.node_onex_setup_effect import cli_stack

    packaged = Path(cli_stack.__file__).parent / "stack" / "compose.yaml"
    assert packaged.is_file(), packaged
    calls: list[list[str]] = []

    async def _compose(argv: list[str]) -> tuple[int, str, str]:
        calls.append(list(argv))
        return 0, "", ""

    monkeypatch.setattr(cli_stack, "_ready", lambda *_a, **_k: True)
    monkeypatch.setattr(cli_stack, "run_compose", _compose)

    result = CliRunner().invoke(cli_stack.stack_group, list(_START[1:]), input=None)

    assert result.exit_code == 0, result.output
    assert len(calls) == 1, calls
    (argv,) = calls
    assert argv[-2:] == ["up", "-d"], argv
    assert str(packaged) in argv, argv
    files = [arg for arg in argv if arg.endswith((".yaml", ".yml"))]
    assert files == [str(packaged)], files
