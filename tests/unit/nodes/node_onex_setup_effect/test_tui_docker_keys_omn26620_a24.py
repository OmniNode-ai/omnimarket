# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""/docker runs every stack action through the same `onex stack` commands (OMN-26620 amendment 24).

Failure modes, written before the change (amendment 24):
  s_refuses_when_docker_off   with Docker not running, s only says "Open Docker Desktop" (AC159)
  quit_docker_unasked         the stop window quits Docker without the person choosing it (AC160)
  keys_differ_from_cli        a /docker key runs something other than the `onex stack` command (AC161)
  no_restart_logs_reset_keys  t, l and del do nothing on /docker (AC161, AC162, AC163)
  reset_without_word          del removes data without the exact typed word (AC163)
  docker_text_on_screen       a failed key shows docker's own text (AC164)
  too_many_hints              the hint line grows past five keys (AC29)
"""

from __future__ import annotations

import json

import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_stack
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    click_when_shown,
    command,
    offline,
    replies,
    screen_text,
    settle,
    start,
    until,
)

__all__ = ["offline", "pytestmark"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

RUNNING = {
    "stack": [
        {"name": "postgres", "state": "running"},
        {"name": "redpanda", "state": "running"},
    ]
}
OK = json.dumps(
    {
        "ok": True,
        "note": "The stack is starting.",
        "log": "Container onex-postgres Started",
    }
)


def _backend(status: dict[str, object], **extra: str) -> Backend:
    by = {**replies(), ("stack", "status"): json.dumps(status), ("stack", "start"): OK}
    by.update({tuple(k.split()): v for k, v in extra.items()})
    return Backend(by_command=by)


async def _open(pilot) -> None:
    await start(pilot)
    await command(pilot, "docker")
    await settle(pilot, 12)


def _stack_calls(backend: Backend) -> list[tuple[str, ...]]:
    return [c for c in backend.calls if c[:1] == ("stack",) and c[1:2] != ("status",)]


async def _click_until_stacked(pilot, backend: Backend, selector: str) -> None:
    """Click ``selector`` until the stack command it asks for has run.

    A button can show before its page is laid out on a loaded runner, and the
    first click then lands on nothing; click again while the button is there.
    """
    for _ in range(4):
        await click_when_shown(pilot, selector)
        if await until(pilot, lambda: bool(_stack_calls(backend)), 1.5):
            return
        if not pilot.app.screen.query(selector):
            return


# AC159 ----------------------------------------------------------------------


async def test_ac159_s_with_docker_off_starts_it_through_onex_stack_start() -> None:
    backend = _backend({"stack": [], "problem": "unavailable"})
    made = app(backend)
    async with made.run_test(size=(140, 40)) as pilot:
        await _open(pilot)
        await pilot.press("s")
        await until(pilot, lambda: bool(_stack_calls(backend)))
        await settle(pilot, 12)
    assert tuple(tui_design().docker.start) in _stack_calls(backend)


# AC160 ----------------------------------------------------------------------


async def test_ac160_plain_stop_never_quits_docker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_stack.sys, "platform", "darwin")
    backend = _backend(RUNNING)
    made = app(backend)
    async with made.run_test(size=(140, 40)) as pilot:
        await _open(pilot)
        await pilot.press("s")
        await settle(pilot)
        await _click_until_stacked(pilot, backend, "#stop-yes")
        await settle(pilot, 12)
    assert _stack_calls(backend) == [tuple(tui_design().docker.stop)]


async def test_ac160_also_quit_docker_is_a_choice_that_warns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_stack.sys, "platform", "darwin")
    monkeypatch.setattr(cli_stack, "other_containers", lambda: ["shop-web-1"])
    backend = _backend(RUNNING)
    made = app(backend)
    async with made.run_test(size=(140, 40)) as pilot:
        await _open(pilot)
        await pilot.press("s")
        await settle(pilot)
        # It names what quitting Docker stops (operator 2026-12-15: list them).
        assert "shop-web-1" in screen_text(made)
        await _click_until_stacked(pilot, backend, "#stop-docker")
        await settle(pilot, 12)
    assert _stack_calls(backend) == [tuple(tui_design().docker.stop_docker)]


async def test_ac160_linux_stop_window_shows_the_command_and_no_quit_choice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_stack.sys, "platform", "linux")
    backend = _backend(RUNNING)
    made = app(backend)
    async with made.run_test(size=(140, 40)) as pilot:
        await _open(pilot)
        await pilot.press("s")
        await settle(pilot)
        text = screen_text(made)
        found = made.screen.query("#stop-docker")
    assert "sudo systemctl stop docker" in text
    assert not found


# AC161 ----------------------------------------------------------------------


def test_ac161_every_docker_key_names_an_onex_stack_command() -> None:
    words = tui_design().docker
    commands = set(cli_stack.stack_group.commands)
    for argv in (
        words.start,
        words.stop,
        words.stop_docker,
        words.restart,
        words.logs,
        words.reset,
        words.status,
    ):
        assert argv[0] == "stack", argv
        assert argv[1] in commands, argv


async def test_ac161_ctrl_r_restarts_without_asking() -> None:
    backend = _backend(RUNNING, **{"stack restart": OK})
    made = app(backend)
    async with made.run_test(size=(140, 40)) as pilot:
        await _open(pilot)
        await pilot.press("ctrl+r")
        await until(pilot, lambda: bool(_stack_calls(backend)))
        await settle(pilot, 12)
        assert "Stop the stack?" not in screen_text(made)
    assert _stack_calls(backend) == [tuple(tui_design().docker.restart)]


@pytest.mark.parametrize("name", ["hint_docker_stopped", "hint_docker_running"])
def test_ac161_hint_line_keeps_its_five_keys(name: str) -> None:
    """Operator 2026-12-08: the hint line stays; the new keys are on the ? keys page."""
    hint = tui_design().words[name]
    assert len(hint.split(" · ")) <= 5, hint
    assert "r refresh" in hint, hint
    assert hint.endswith("esc back · ? keys"), hint


def test_ac161_keys_page_lists_restart_logs_and_reset() -> None:
    (group,) = [g for g in tui_design().keys if g.page == "docker"]
    keys = [str(row[0]) for row in group.rows]
    for key in ("s", "ctrl+r", "l", "delete"):
        assert key in keys, keys


# AC162 ----------------------------------------------------------------------


async def test_ac162_l_shows_each_service_log_under_onex_names() -> None:
    backend = _backend(
        RUNNING,
        **{
            "stack logs": "Database\ndatabase system is ready to accept connections"
            "\n\nMessage server\nredpanda started"
        },
    )
    made = app(backend)
    async with made.run_test(size=(140, 40)) as pilot:
        await _open(pilot)
        await pilot.press("l")
        await until(pilot, lambda: bool(_stack_calls(backend)))
        await settle(pilot, 12)
        text = screen_text(made)
    # One `onex stack logs`: the onex CLI names both services itself (AC162).
    assert _stack_calls(backend).count(tuple(tui_design().docker.logs)) == 1
    assert "Database" in text
    assert "Message server" in text
    assert "ready to accept connections" in text


# AC163 ----------------------------------------------------------------------


@pytest.mark.parametrize("typed", ["Reset", "", "reset now"])
async def test_ac163_del_without_the_exact_word_removes_nothing(typed: str) -> None:
    backend = _backend(RUNNING)
    made = app(backend)
    async with made.run_test(size=(140, 40)) as pilot:
        await _open(pilot)
        await pilot.press("delete")
        await settle(pilot)
        assert "cannot be undone" in screen_text(made)
        for char in typed:
            await pilot.press("space" if char == " " else char)
        await pilot.press("enter")
        await settle(pilot, 12)
    assert tuple(tui_design().docker.reset) not in _stack_calls(backend)


async def test_ac163_del_with_reset_typed_runs_onex_stack_reset() -> None:
    backend = _backend(
        RUNNING,
        **{
            "stack reset": json.dumps(
                {"ok": True, "note": "The stack's data is removed."}
            )
        },
    )
    made = app(backend)
    async with made.run_test(size=(140, 40)) as pilot:
        await _open(pilot)
        await pilot.press("delete")
        await settle(pilot)
        await pilot.press(*"reset")
        await pilot.press("enter")
        await until(pilot, lambda: bool(_stack_calls(backend)))
        await settle(pilot, 12)
    assert _stack_calls(backend) == [tuple(tui_design().docker.reset)]


# AC164 ----------------------------------------------------------------------


async def test_ac164_a_failed_key_shows_a_plain_line_not_docker_text() -> None:
    backend = _backend(RUNNING)
    backend.fail = (("stack", "restart"),)
    made = app(backend)
    async with made.run_test(size=(140, 40)) as pilot:
        await _open(pilot)
        await pilot.press("ctrl+r")
        await settle(pilot, 12)
        text = screen_text(made)
    assert "the provider refused it" not in text
    # The sentence may wrap inside the panel: compare words, not lines.
    flat = " ".join(text.replace("│", " ").split())
    assert tui_design().words["docker_restart_failed"] in flat
