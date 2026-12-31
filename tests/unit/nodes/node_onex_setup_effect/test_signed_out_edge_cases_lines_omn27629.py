# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27629 AC13: the words of a sign-out in the onex TUI, at 80x24 and 140x40.

The world is that of test_signed_out_edge_cases_omn27629.py: the real files, the real
rules and the sign-in node's own commands. Each case saves its picture there too.

Failures these catch:
  L1   a sign-out in another window shows no line: on the start screen, over the prompt,
       or when a status read sees it first
  L2   /logout in this window says "in another window", because a timed look sees the
       sign-out before the command ends or after it was stopped
  L3   a sign-in that the server ended, short or long-lived, or one in a file that cannot
       be read, says that the person signed out. onex cannot tell why a long-lived one
       went, so a sign-out elsewhere and a refusal get the same words, once
  L4   a switch elsewhere to an environment with nobody signed in says so, also when a
       status read sees it during a task
  L5   one look that finds nobody, while the file is being saved, says so
  L6   the line shows again at every look, or at the next start of onex
  L7   the line is lost because the start screen is still opening
  L8   the line stays after the next sign-in, or hides that the server did not confirm a
       sign-out, or the next sign-out elsewhere shows none
  L9   a sign-out during a task shows no line until it ends, or stops the task
  L10  the start screen does not say that nobody is signed in
  L11  a notice is cut, with DEV, STAGING or OmniNode, or names another environment
  L12  the line shows at every look, or never, when a status read during a task saw another
       environment, and the sign-out comes after the switch back
  L13  a sign-out elsewhere shows none when /logout in this window has not ended yet and
       somebody has signed in again since
  L14  a long-lived sign-in that goes in the middle of a look says that the person signed out
  L15  onex is stopped while it notes that the server ended a sign-in, and that says that
       the person signed out
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from omnibase_core.models.errors.model_onex_error import ModelOnexError
from omnibase_infra.gateway.client.store_gateway_credential import (
    StoreGatewayCredential,
)
from textual.pilot import Pilot
from textual.widgets import Static

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui, SignInScreen
from omnimarket.nodes.node_onex_sign_in_effect import cli as sign_in_cli
from omnimarket.nodes.node_onex_sign_in_effect.handlers.handler_onex_sign_in import (
    HandlerOnexSignIn,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
    load_sign_in_environments,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
    StoreSignInSession,
)
from omnimarket.nodes.node_onex_sign_in_effect.models.model_sign_in_session import (
    ModelSignInSession,
)
from tests.unit.nodes.node_onex_setup_effect import tabs_redesign_support as sup
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _type
from tests.unit.nodes.node_onex_setup_effect.test_signed_out_edge_cases_omn27629 import (
    CLOUD_ANSWER,
    NAME,
    NOBODY,
    NOT_SIGNED_IN,
    _one_bad_look,
    _ready,
    _says_cloud_went_off,
    _toasts,
    _until,
    _who,
    _World,
    at_both_sizes,
    world,
)

__all__ = ["world"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

ELSEWHERE = "You signed out in another window."
NO_MORE = "You are no longer signed in. Type /login to sign in again."
NOBODY_HERE = "Not signed in. Your work stays here until you add a model or sign in."

#: Whether the person chose to work on this computer without an account.
start_screen_or_prompt = pytest.mark.parametrize(
    "local", [False, True], ids=["start_screen", "prompt"]
)


@pytest.fixture
def notices(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every notice in the order it was raised, those that have gone too."""
    raised: list[str] = []
    toast = OnexTui.toast

    def noted(app: OnexTui, words: str, kind: str, **more: object) -> None:
        raised.append(words)
        toast(app, words, kind, **more)

    monkeypatch.setattr(OnexTui, "toast", noted)
    monkeypatch.setattr(cli_tui, "_GATE_SECONDS", 0.2)
    return raised


def _screen(app: OnexTui) -> str:
    return " ".join(sup.screen_text(app).replace("▌", " ").split())


def _start_screen(app: OnexTui) -> bool:
    return isinstance(app.screen, SignInScreen) and app.screen.is_mounted


async def _nobody(pilot: Pilot[int], app: OnexTui, local: bool) -> None:
    """This window has seen that nobody is signed in, and has looked many times more."""
    await _until(pilot, lambda: _who(app).split()[-3:] == NOBODY)
    if not local:
        await _until(pilot, lambda: _start_screen(app))
    await pilot.pause(1.5)


@start_screen_or_prompt
@at_both_sizes
async def test_other_window_says_so_once_for_each_sign_out(
    size: tuple[int, int], local: bool, world: _World, notices: list[str]
) -> None:
    """L1, L6, L7, L8."""
    if local:
        world.work_locally()
    world.sign_in()
    app = world.app()
    async with app.run_test(size=size, notifications=True) as pilot:
        await _ready(pilot, app)
        assert ELSEWHERE not in _screen(app)
        for time in (1, 2):
            world.sign_out_elsewhere()
            await _until(pilot, lambda: ELSEWHERE in _screen(app))
            world.shoot(app, f"line_other_window_{'prompt' if local else 'start'}")
            await _nobody(pilot, app, local)
            assert app.gated() is not local
            assert notices.count(ELSEWHERE) == (time if local else 0), notices
            if not local:  # on the start screen it stays, in the place of the other
                assert ELSEWHERE in _screen(app)
                assert NOBODY_HERE not in _screen(app)
            world.sign_in()
            await _until(pilot, lambda: NAME in _who(app) and not app.gated())
            assert local or ELSEWHERE not in _screen(app)
    if local:
        return
    world.sign_out_elsewhere()  # while onex is closed: the next start says who is here
    app = world.app()
    async with app.run_test(size=size, notifications=True) as pilot:
        await _ready(pilot, app)
        await _nobody(pilot, app, local)
        assert NOBODY_HERE in _screen(app), _screen(app)
        assert ELSEWHERE not in _screen(app)


@start_screen_or_prompt
@at_both_sizes
async def test_other_window_seen_by_a_status_read_first(
    size: tuple[int, int],
    local: bool,
    world: _World,
    notices: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """L1."""
    monkeypatch.setattr(cli_tui, "_GATE_SECONDS", 600)
    if local:
        world.work_locally()
    world.sign_in()
    app = world.app()
    async with app.run_test(size=size, notifications=True) as pilot:
        await _ready(pilot, app)
        world.sign_out_elsewhere()
        await app._refresh_status()
        await _until(pilot, lambda: ELSEWHERE in _screen(app))
        world.shoot(app, f"line_status_first_{'prompt' if local else 'start'}")
        assert app.gated() is not local


@pytest.mark.parametrize("how", ["ends_late", "stopped", "offline"])
@start_screen_or_prompt
@at_both_sizes
async def test_own_sign_out_is_not_from_another_window(
    size: tuple[int, int],
    local: bool,
    how: str,
    world: _World,
    notices: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """L2, L8."""
    if local:
        world.work_locally()
    world.sign_in()
    world.realm.reachable = how != "offline"
    done, may_end, stream = asyncio.Event(), asyncio.Event(), world.onex.stream

    async def slow(
        argv: tuple[str, ...], emit: Callable[[str], None], stdin: str | None = None
    ) -> int:
        code = await stream(argv, emit, stdin)
        done.set()
        await may_end.wait()
        return code

    monkeypatch.setattr(world.onex, "stream", slow)
    app = world.app()
    async with app.run_test(size=size, notifications=True) as pilot:
        await _ready(pilot, app)
        await _type(pilot, "/logout")
        await pilot.press("enter")
        await _until(pilot, done.is_set)
        await _nobody(pilot, app, local)
        if how == "stopped":
            app.cancel_task()
        else:
            may_end.set()
        await _until(pilot, lambda: not app.busy())
        await _nobody(pilot, app, local)
        world.shoot(app, f"line_own_{how}_{'prompt' if local else 'start'}")
        assert ELSEWHERE not in _screen(app), _screen(app)
        assert ELSEWHERE not in notices, notices
        if how == "offline" and not local:
            # Its own line: at 80x24 the notice of the same words lies over it.
            said = str(app.screen.query_one("#gate-said", Static).render())
            assert "the sign-in server did not confirm it" in said, said
        # The next one, made elsewhere, is said.
        world.sign_in()
        await _until(pilot, lambda: NAME in _who(app) and not app.gated())
        world.sign_out_elsewhere()
        await _until(pilot, lambda: ELSEWHERE in _screen(app))


def _keep_signed_in(world: _World) -> None:
    session = world.store.load("dev")
    assert session is not None
    world.store.save(session.model_copy(update={"long_lived": True}))


def _server_refuses_the_long_lived(world: _World) -> None:
    world.realm.refresh_refused = True
    ended = world.store.load("dev")
    assert ended is not None
    ended = ended.model_copy(
        update={"access_expires_at": ended.access_expires_at.replace(year=2020)}
    )
    service = HandlerOnexSignIn(
        environment=load_sign_in_environments()[1]["dev"], http=world.realm.client()
    )
    with pytest.raises(ModelOnexError):
        sign_in_cli._refreshed(world.store, service, ended)


def _damage_the_file(world: _World) -> None:
    world.store.credentials_path.write_text("not json")


def _switch_to_nobody(world: _World) -> None:
    world.store.choose_environment("staging")


@pytest.mark.parametrize(
    "ends",
    [
        _World.server_ends_the_sign_in,
        _damage_the_file,
        _switch_to_nobody,
    ],
    ids=["server_short", "unreadable", "switch"],
)
@start_screen_or_prompt
@at_both_sizes
async def test_what_no_person_did_is_not_a_sign_out(
    size: tuple[int, int],
    local: bool,
    ends: Callable[[_World], None],
    world: _World,
    notices: list[str],
) -> None:
    """L3, L4."""
    if local:
        world.work_locally()
    world.sign_in()
    app = world.app()
    async with app.run_test(size=size, notifications=True) as pilot:
        await _ready(pilot, app)
        ends(world)
        await _nobody(pilot, app, local)
        name = ends.__name__.strip("_")
        world.shoot(app, f"line_none_{name}_{'prompt' if local else 'start'}")
        assert ELSEWHERE not in _screen(app), _screen(app)
        assert not {ELSEWHERE, NO_MORE} & set(notices), notices
        assert local or NOBODY_HERE in _screen(app), _screen(app)


@pytest.mark.parametrize("staging", ["nobody", "somebody"])
@start_screen_or_prompt
@at_both_sizes
async def test_other_window_switches_back_and_signs_out_in_one_task(
    size: tuple[int, int],
    local: bool,
    staging: str,
    world: _World,
    notices: list[str],
) -> None:
    """L12: once for each sign-out, though the task keeps the look it began with."""
    if local:
        world.work_locally()
    if staging == "somebody":
        world.sign_in("staging", name="somebody")
    world.sign_in()
    app = world.app()
    may_end = asyncio.Event()

    async def other_task() -> None:
        await may_end.wait()

    async with app.run_test(size=size, notifications=True) as pilot:
        await _ready(pilot, app)
        app._start_task(other_task, verb="Working")
        world.store.choose_environment("staging")
        app.refresh_status_soon()
        there = NOBODY if staging == "nobody" else ["somebody"]
        await _until(pilot, lambda: _who(app).split() == ["STAGING", *there])
        if staging == "nobody" and not local:
            await _until(pilot, lambda: _start_screen(app))
        world.store.choose_environment("dev")
        for time in (1, 2):
            app.sync_gate(glance=True)  # a timed look finds the person of dev
            await _until(pilot, lambda: not app.gated())
            world.sign_out_elsewhere()
            if local:
                await _until(pilot, lambda n=time: notices.count(ELSEWHERE) >= n)
            else:
                await _until(pilot, lambda: ELSEWHERE in _screen(app))
            await pilot.pause(1.5)  # many looks
            assert app.busy()
            assert notices.count(ELSEWHERE) == (time if local else 0), notices
            if time == 1:
                name = f"line_switch_back_{staging}_{'prompt' if local else 'start'}"
                world.shoot(app, name)
                world.sign_in()
        may_end.set()
        await _until(pilot, lambda: not app.busy())
        await _nobody(pilot, app, local)
        assert notices.count(ELSEWHERE) == (2 if local else 0), notices
        assert local or ELSEWHERE in _screen(app), _screen(app)


@start_screen_or_prompt
@at_both_sizes
async def test_other_window_signs_out_before_our_own_logout_ends(
    size: tuple[int, int],
    local: bool,
    world: _World,
    notices: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """L13."""
    if local:
        world.work_locally()
    world.sign_in()
    may_end, stream = asyncio.Event(), world.onex.stream

    async def slow(
        argv: tuple[str, ...], emit: Callable[[str], None], stdin: str | None = None
    ) -> int:
        code = await stream(argv, emit, stdin)
        await may_end.wait()
        return code

    monkeypatch.setattr(world.onex, "stream", slow)
    app = world.app()
    async with app.run_test(size=size, notifications=True) as pilot:
        await _ready(pilot, app)
        await _type(pilot, "/logout")
        await pilot.press("enter")
        await _nobody(pilot, app, local)
        assert ELSEWHERE not in _screen(app), _screen(app)
        world.sign_in()
        await _until(pilot, lambda: NAME in _who(app) and not app.gated())
        world.sign_out_elsewhere()
        await _until(pilot, lambda: ELSEWHERE in _screen(app))
        world.shoot(app, f"line_before_own_ends_{'prompt' if local else 'start'}")
        assert app.busy()
        may_end.set()
        await _until(pilot, lambda: not app.busy())
        await _nobody(pilot, app, local)
        assert notices.count(ELSEWHERE) == (1 if local else 0), notices


@start_screen_or_prompt
@at_both_sizes
async def test_a_long_lived_sign_in_that_goes_during_a_look(
    size: tuple[int, int],
    local: bool,
    world: _World,
    notices: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """L14: it goes right after a look has read it."""
    if local:
        world.work_locally()
    world.sign_in()
    _keep_signed_in(world)
    load, goes = StoreSignInSession.load, []

    def read(store: StoreSignInSession, environment: str) -> ModelSignInSession | None:
        found = load(store, environment)
        if goes and found is not None:
            goes.clear()
            store.clear(environment)
        return found

    app = world.app()
    async with app.run_test(size=size, notifications=True) as pilot:
        await _ready(pilot, app)
        monkeypatch.setattr(StoreSignInSession, "load", read)
        goes.append(True)
        app.sync_gate(glance=True)
        assert not goes  # that look has read it, and now it is gone
        assert world.store.load("dev") is None
        await _nobody(pilot, app, local)
        world.shoot(app, f"line_goes_in_a_look_{'prompt' if local else 'start'}")
        assert ELSEWHERE not in _screen(app), _screen(app)
        assert ELSEWHERE not in notices, notices
        assert notices.count(NO_MORE) == (1 if local else 0), notices


class _Stopped(BaseException):
    """onex was killed."""


@start_screen_or_prompt
@at_both_sizes
async def test_onex_stopped_while_the_server_ends_a_sign_in(
    size: tuple[int, int],
    local: bool,
    world: _World,
    notices: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """L15: stopped after the first of its two writes; the next onex does the rest."""
    if local:
        world.work_locally()
    world.sign_in()
    written: list[str] = []

    def once(name: str) -> Callable[[str], None]:
        write = getattr(world.store, name)

        def wrapped(environment: str) -> None:
            if written:
                raise _Stopped
            written.append(name)
            write(environment)

        return wrapped

    app = world.app()
    async with app.run_test(size=size, notifications=True) as pilot:
        await _ready(pilot, app)
        with monkeypatch.context() as stopping:
            for name in ("clear", "note_ended"):
                stopping.setattr(world.store, name, once(name))
            with pytest.raises(_Stopped):
                world.server_ends_the_sign_in()
        assert len(written) == 1
        await pilot.pause(1.5)  # many looks
        world.shoot(app, f"line_none_stopped_{'prompt' if local else 'start'}")
        assert ELSEWHERE not in _screen(app), _screen(app)
        if world.store.load("dev") is not None:
            world.server_ends_the_sign_in()
        await _nobody(pilot, app, local)
        assert ELSEWHERE not in _screen(app), _screen(app)
        assert not {ELSEWHERE, NO_MORE} & set(notices), notices


@start_screen_or_prompt
@at_both_sizes
async def test_a_switch_during_a_task_is_not_a_sign_out(
    size: tuple[int, int], local: bool, world: _World, notices: list[str]
) -> None:
    """L4: the task keeps the last look on the environment it was sent to."""
    if local:
        world.work_locally()
    world.sign_in()
    app = world.app()
    may_end = asyncio.Event()

    async def other_task() -> None:
        await may_end.wait()

    async with app.run_test(size=size, notifications=True) as pilot:
        await _ready(pilot, app)
        app._start_task(other_task, verb="Working")
        _switch_to_nobody(world)
        app.refresh_status_soon()
        await _until(pilot, lambda: _who(app).split() == ["STAGING", *NOBODY])
        await _nobody(pilot, app, local)
        assert app.busy()
        world.shoot(app, f"line_none_switch_in_task_{'prompt' if local else 'start'}")
        assert ELSEWHERE not in _screen(app), _screen(app)
        may_end.set()
        await _until(pilot, lambda: not app.busy())
        await _nobody(pilot, app, local)
        assert ELSEWHERE not in _screen(app), _screen(app)
        assert not {ELSEWHERE, NO_MORE} & set(notices), notices


@pytest.mark.parametrize(
    "ends",
    [_World.sign_out_elsewhere, _server_refuses_the_long_lived],
    ids=["signed_out", "refused"],
)
@start_screen_or_prompt
@at_both_sizes
async def test_a_long_lived_sign_in_that_is_gone_says_only_what_is_sure(
    size: tuple[int, int],
    local: bool,
    ends: Callable[[_World], None],
    world: _World,
    notices: list[str],
) -> None:
    """L3, L6."""
    if local:
        world.work_locally()
    world.sign_in()
    _keep_signed_in(world)
    app = world.app()
    async with app.run_test(size=size, notifications=True) as pilot:
        await _ready(pilot, app)
        ends(world)
        if local:
            await _until(pilot, lambda: NO_MORE in _toasts(app))
        else:
            await _until(pilot, lambda: NOBODY_HERE in _screen(app))
        name = ends.__name__.strip("_")
        world.shoot(app, f"line_long_lived_{name}_{'prompt' if local else 'start'}")
        await _nobody(pilot, app, local)
        assert notices.count(NO_MORE) == (1 if local else 0), notices
        assert ELSEWHERE not in notices, notices
        assert ELSEWHERE not in _screen(app), _screen(app)


@at_both_sizes
async def test_other_window_that_saves_its_sign_in_is_not_a_sign_out(
    size: tuple[int, int],
    world: _World,
    notices: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """L5."""
    world.work_locally()
    world.sign_in()
    looks = _one_bad_look(monkeypatch)
    app = world.app()
    async with app.run_test(size=size, notifications=True) as pilot:
        await _ready(pilot, app)
        seen = len(looks)
        await _until(pilot, lambda: len(looks) > seen + 5)
        world.shoot(app, "line_one_bad_look")
        assert NAME in _who(app)
        assert ELSEWHERE not in notices, notices


@at_both_sizes
async def test_other_window_signs_out_during_a_task(
    size: tuple[int, int], world: _World, notices: list[str]
) -> None:
    """L9, L11."""
    world.work_locally()
    world.save_cloud_key()
    world.sign_in()
    world.onex.cloud_may_end.clear()
    app = world.app()
    async with app.run_test(size=size, notifications=True) as pilot:
        await _ready(pilot, app)
        await pilot.press("shift+tab")
        await _type(pilot, "a long task")
        await pilot.press("enter")
        await _until(pilot, world.onex.cloud_started.is_set)
        world.sign_out_elsewhere()
        await _until(pilot, lambda: ELSEWHERE in _toasts(app))
        world.shoot(app, "line_during_a_task")
        assert app.busy()
        assert not _says_cloud_went_off(app)
        world.onex.cloud_may_end.set()
        await _until(pilot, lambda: _says_cloud_went_off(app))
        assert CLOUD_ANSWER in _screen(app), _screen(app)
        assert notices.count(ELSEWHERE) == 1, notices


@pytest.mark.parametrize("before", ["never", "signed_out"])
@at_both_sizes
async def test_start_screen_says_that_nobody_is_signed_in(
    size: tuple[int, int], before: str, world: _World
) -> None:
    """L10."""
    if before == "signed_out":
        world.sign_in()
        world.sign_out_elsewhere()
    app = world.app()
    async with app.run_test(size=size) as pilot:
        await _ready(pilot, app)
        world.shoot(app, f"line_nobody_{before}")
        assert _start_screen(app)
        assert NOBODY_HERE in _screen(app), _screen(app)
        assert _who(app).split()[-3:] == NOT_SIGNED_IN.split()


@pytest.mark.parametrize(
    ("environment", "shown"),
    [("dev", "DEV"), ("staging", "STAGING"), ("prod", "OmniNode")],
)
@at_both_sizes
async def test_other_window_with_cloud_on_shows_both_notices_whole(
    size: tuple[int, int],
    environment: str,
    shown: str,
    world: _World,
    notices: list[str],
) -> None:
    """L1, L11."""
    listed = Path(os.environ["ONEX_ENVIRONMENTS_FILE"])
    known = yaml.safe_load(listed.read_text("utf-8"))
    known["environments"]["prod"] = {
        **known["environments"]["dev"],
        "dashboard": "https://dashboard.prod.test",
        "gateway": "https://gateway.prod.test",
    }
    listed.write_text(yaml.safe_dump(known), encoding="utf-8")
    world.work_locally()
    world.store.choose_environment(environment)
    StoreGatewayCredential(onex_home=world.home / ".onex").save_api_key(
        tenant_slug="team",
        api_key="onxk_test_0000000000000000",
        base_url=f"https://gateway.{environment}.test",
    )
    world.sign_in(environment)
    app = world.app()
    async with app.run_test(size=size, notifications=True) as pilot:
        await _ready(pilot, app)
        await pilot.press("shift+tab")
        await pilot.pause()
        assert app._cloud
        world.store.clear(environment)
        off = f"Cloud is off: not signed in to {shown}. Type /login."
        await _until(pilot, lambda: off in _toasts(app) and ELSEWHERE in _toasts(app))
        world.shoot(app, f"line_cloud_was_on_{environment}")
        assert notices.count(off) == 1, notices
