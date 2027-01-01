# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27629 AC13: every signed-out case of the onex TUI, at 80x24 and 140x40.

Each case uses the real files of a person's ``~/.onex`` (sign-in, chosen environment,
cloud key, "continue without signing in"), the real rules that read them and the real
``load_status``; ``onex login`` and ``onex logout`` run the sign-in node's own commands.
Stood in for: the sign-in server's HTTP, its addresses (a file with dev and staging
only), the browser, what every other ``onex`` command answers, and the read of a local
server. A sign-in ends by the node's own refresh, which a running ``onex`` would call;
the other task of ``other_window_busy`` is an empty one.
Each case saves at least one picture of the screen, and a picture that is blank, or nearly, fails it.

Failures these catch, one test each:
  header            the header still names the person after a sign-out
  first_look        the header names nobody until the first, slow status read ends
  first_read_late   that read ends after a sign-in elsewhere and says nobody; the next
                    change elsewhere is not followed either
  first_read_meanwhile  the same sign-in, or a switch, with no change after it: the
                    header goes back to nobody, or the earlier person, and stays there
  settings          Settings > Account still names the person after a sign-out
  dashboard         the Dashboard tab still names the person after a sign-out
  next_start        onex starts at the prompt, or takes a task, with nobody signed in
  cloud_refused     a cloud task is sent after the sign-in went
  local_runs        a local task needs an account
  other_window      a sign-out in another window leaves this one signed in, or a sign-in
                    there afterwards leaves this one signed out
  other_window_local_work  the same with local work chosen: the header keeps the name
                    and the footer keeps saying Cloud
  other_window_open_page   the same with Settings or Dashboard open: the page keeps it,
                    or keeps "Not signed in" after the next sign-in
  other_window_status_first  the same when a status read sees the sign-out first
  other_window_other_person  somebody else signed in there with no sign-out seen: the
                    header names one person and Settings the other
  other_window_environment  another window switched environment too: the header names
                    the person of one environment beside the badge of the other
  other_window_environment_nobody  the same to an environment with nobody signed in:
                    the old person and badge stay
  other_window_same_switch_twice  Settings shows that switch once; after this window
                    switched back, the same switch again is not shown
  other_window_switch_waits  the same while a task runs: the badge changes under the
                    task, which still runs where it was sent
  other_window_settings_line  Settings opened during that task names the other person
                    than the header and does not say why, or still says it once the
                    header has followed: at the task's end, or by a status read
  other_window_settings_catches_up  a status read moved the header during that task, and
                    an open Settings page keeps the earlier person until the task ends
  other_window_settings_no_line  Settings says so with no task, after its own switch,
                    for another person in the same environment, or when it cannot be read
  other_window_one_bad_look  one look that finds nobody, because the file is being
                    saved, takes the name and Cloud away
  other_window_mid_task_read  a status read during that task moved the badge, and a
                    sign-out there is not shown until the task ends
  other_window_mid_task_switch_back  a status read during that task saw the other
                    environment, and after the switch back its person, or nobody, stays
  other_window_late_read  a status read that began before a switch ends after it, and
                    puts back who, or that nobody, was signed in before the switch
  other_window_start_signed_out  after a sign-in there, this one still says to sign in
  other_window_read_fails  Settings cannot be read after that sign-out, and stays blank
                    once it can
  other_window_busy  the same while a task that is not a cloud task runs: Cloud stays on
  offline           a sign-out with no network keeps the sign-in, or hides that the
                    server did not confirm it
  locked_keychain   signing in, starting signed in or signing out begins to need the
                    macOS keychain, so a locked one stops it. onex uses none today; a
                    native call (Security.framework) would not be seen here
  expires_mid_task  a sign-in the server ends during a cloud task loses the answer,
                    turns Cloud off before the task is done, or lets the next task go
  read_mid_task     a status read after the sign-in went turns Cloud off under a cloud
                    task that still runs
  no_saved_name     a switch during a task, seen by a status read under way, names the
                    earlier person beside the new badge when the new one has no saved name
  task_end_bad_look  a task ends in the moment one look finds nobody, and the sign-in
                    screen opens over a signed-in person
  status_read_bad_look  the same when a status read lands in that moment
  environment       after a switch the other environment's person is still named, Cloud
                    stays on, or that person's sign-in is dropped

Every case saves what it drew as ``<case>-<columns>x<rows>.svg`` in the folder
``signed-out-edge-cases`` of the run's base folder (``pytest --basetemp=<folder>``).
"""

from __future__ import annotations

import asyncio
import html
import importlib
import json
import os
import re
import subprocess
import sys
import threading
import types
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from click.testing import CliRunner
from omnibase_core.cli.cli_commands import cli
from omnibase_core.models.errors.model_onex_error import ModelOnexError
from omnibase_infra.gateway.client.store_gateway_credential import (
    StoreGatewayCredential,
)
from pydantic import SecretStr
from textual.pilot import Pilot
from textual.widgets import Button

from omnimarket.nodes.node_onex_setup_effect import cli_tui, tui_settings
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    DashboardScreen,
    OnexTui,
    SettingsScreen,
    SignInScreen,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_status import (
    ModelTuiStatus,
)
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
from tests.nodes.node_onex_sign_in_effect.fake_sign_in_realm import (
    CLIENT_ID,
    EMAIL,
    ISSUER,
    FakeRealm,
)
from tests.unit.nodes.node_onex_setup_effect import tabs_redesign_support as sup
from tests.unit.nodes.node_onex_setup_effect.dplus_support import choose, toasts
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _Runner, _type
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui_delegation_state import (
    _FailingRead,
    _status_doc,
)

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

at_both_sizes = pytest.mark.parametrize("size", sup.SIZES, ids=["80x24", "140x40"])

#: The real rules, taken before the folder's conftest stands a signed-in person in.
STORED_ACCOUNT = cli_tui.signed_in_account
WHO_AND_HOW = cli_tui.who_and_how
SIGN_IN_REQUIRED = cli_tui.sign_in_required

NAME = "person"
NOT_SIGNED_IN = "Not signed in"
NOBODY = NOT_SIGNED_IN.split()
CHANGED_ELSEWHERE = "Changed in another window. This window follows when the task ends."
CLOUD_ANSWER = "The cloud answered."
_CLOUD_RUN = json.dumps(
    {
        "workflow_id": "7f3c9a11-0000-4000-8000-000000000001",
        "status": "completed",
        "task_type": "summarization",
        "response": CLOUD_ANSWER,
        "model": "cloud-model-q",
        "total_tokens": 412,
        "latency_ms": 4100,
        "run_dir": "/tmp/runs/7f3c9a11",
        "environment": "dev",
        "dashboard": "https://dashboard.dev.test",
        "remediation": None,
    }
)
LOCAL_ANSWER = "This computer answered."
_LOCAL_RUN = json.dumps(
    {
        "status": "success",
        "result": {
            "status": "completed",
            "response": LOCAL_ANSWER,
            "model_name": "local-model",
            "attempts": [{"host": "127.0.0.1"}],
        },
    }
)


class _LockedKeychain:
    """A macOS login keychain that is locked.

    Both ways a Python program reaches it refuse as macOS does, and are recorded: the
    ``security`` command, here and in child processes, and the ``keyring`` package, here.
    """

    def __init__(self, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        folder.mkdir()
        self._log = folder / "security.calls"
        self._python: list[str] = []
        script = folder / "security"
        script.write_text(
            "#!/bin/sh\n"
            f'printf "security %s\\n" "$1" >> "{self._log}"\n'
            'echo "security: SecKeychainItemCopyContent: User interaction is not '
            'allowed." >&2\n'
            "exit 36\n",
            encoding="utf-8",
        )
        script.chmod(0o755)
        monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
        package = types.ModuleType("keyring")
        for name in ("get_password", "set_password", "delete_password"):
            setattr(package, name, self._refuse(name))
        package.__path__ = []  # a package, so its submodules are asked for below
        monkeypatch.setitem(sys.modules, "keyring", package)
        monkeypatch.setattr(sys, "meta_path", [self, *sys.meta_path])
        monkeypatch.setattr(subprocess, "Popen", self._popen(script))

    def find_spec(self, name: str, *_rest: object) -> None:
        """An import of a keychain module is recorded, then fails as not installed."""
        if name == "Security" or name.startswith("keyring."):
            self._python.append(f"import {name}")

    def _popen(self, script: Path) -> type[subprocess.Popen[bytes]]:
        """``/usr/bin/security`` by its full path is the locked one too."""

        class Popen(subprocess.Popen[bytes]):
            def __init__(self, args: Any, *rest: Any, **options: Any) -> None:
                listed = isinstance(args, list | tuple) and bool(args)
                if listed and os.path.basename(os.fspath(args[0])) == "security":
                    args = [str(script), *args[1:]]
                super().__init__(args, *rest, **options)

        return Popen

    def _refuse(self, name: str) -> Callable[..., None]:
        def refuse(*_values: object) -> None:  # the values are never kept
            self._python.append(f"keyring {name}")
            raise RuntimeError("Keychain is locked")

        return refuse

    @property
    def asked(self) -> list[str]:
        written = self._log.read_text().splitlines() if self._log.exists() else []
        return [*self._python, *written]


class _Onex(_Runner):
    """The ``onex`` program: sign-in commands are the real ones, tasks are answered."""

    def __init__(self) -> None:
        super().__init__([])
        self.cloud_started = asyncio.Event()
        self.cloud_may_end = asyncio.Event()
        self.cloud_may_end.set()

    async def stream(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
    ) -> int:
        self.calls.append(argv)
        command = {
            "login": sign_in_cli.login_command,
            "logout": sign_in_cli.logout_command,
        }[argv[0]]
        result = await asyncio.to_thread(CliRunner().invoke, command, list(argv[1:]))
        for line in result.output.splitlines():
            emit(line)
        return result.exit_code

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:2] == ("cloud", "delegate"):
            self.calls.append(argv)
            self.cloud_started.set()
            await self.cloud_may_end.wait()
            return 0, _CLOUD_RUN + "\n", ""
        if argv[:1] == ("delegate",):
            self.calls.append(argv)
            return 0, _LOCAL_RUN + "\n", ""
        return await super().capture(argv, stdin)

    def sent(self, *first: str) -> list[tuple[str, ...]]:
        return [call for call in self.calls if call[: len(first)] == first]


class _World:
    """One person's computer: its ``~/.onex``, its sign-in server and its onex."""

    def __init__(self, home: Path, realm: FakeRealm, screens: Path) -> None:
        self.home, self.realm, self.screens = home, realm, screens
        self.store = StoreSignInSession(onex_home=home / ".onex")
        self.onex = _Onex()
        self.pictures: list[Path] = []

    def sign_in(self, environment: str = "dev", name: str = NAME) -> None:
        self.store.save(
            ModelSignInSession(
                environment=environment,
                issuer=ISSUER,
                client_id=CLIENT_ID,
                email=f"{name}@example.test",
                name=name,
                subject="subject",
                token_endpoint=f"{ISSUER}/protocol/openid-connect/token",
                revocation_endpoint=f"{ISSUER}/protocol/openid-connect/revoke",
                access_token=SecretStr("access-value"),
                refresh_token=SecretStr("refresh-value"),
                access_expires_at=datetime.now(UTC) + timedelta(hours=1),
            )
        )

    def sign_out_elsewhere(self) -> None:
        """What another window's sign-out leaves on this computer."""
        self.store.clear("dev")

    def server_ends_the_sign_in(self) -> None:
        """The short sign-in ran out and the server refuses to renew it."""
        self.realm.refresh_refused = True
        session = self.store.load("dev")
        assert session is not None
        ended = session.model_copy(
            update={"access_expires_at": datetime.now(UTC) - timedelta(minutes=1)}
        )
        service = HandlerOnexSignIn(
            environment=load_sign_in_environments()[1]["dev"], http=self.realm.client()
        )
        with pytest.raises(ModelOnexError):
            sign_in_cli._refreshed(self.store, service, ended)

    def work_locally(self) -> None:
        """The person chose "Continue without signing in" before."""
        sign_in_cli.choose_local_only()

    def save_cloud_key(self) -> None:
        StoreGatewayCredential(onex_home=self.home / ".onex").save_api_key(
            tenant_slug="team",
            api_key="onxk_test_0000000000000000",
            base_url="https://gateway.dev.test",
        )

    def app(self) -> OnexTui:
        return OnexTui(root=cli, runner=self.onex, load_status=cli_tui.load_status)

    def shoot(self, app: OnexTui, case: str) -> str:
        """Save the screen as a picture and return its words on one line."""
        size = app.size
        picture = self.screens / f"{case}-{size.width}x{size.height}.svg"
        picture.write_text(app.export_screenshot(), encoding="utf-8")
        self.pictures.append(picture)
        return " ".join(sup.screen_text(app).split())

    def check_pictures(self) -> None:
        """AC13 asks for a picture of every case, and a blank one shows nothing."""
        assert self.pictures, "this case saved no picture"
        for picture in self.pictures:
            # The window's title is there on a blank screen too.
            drawn = re.findall(
                r'<text(?![^>]*-title")[^>]*>([^<]*)', picture.read_text("utf-8")
            )
            words = "".join(html.unescape("".join(drawn)).split())
            # The emptiest real screen, the prompt at 80x24, has about 200 characters.
            assert len(words) > 100, f"{picture.name} is blank, or nearly: {words}"


@pytest.fixture
def world(
    tmp_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[_World]:
    home = tmp_path / "home"
    (home / ".onex").mkdir(parents=True)
    environments = tmp_path / "environments.yaml"
    environments.write_text(
        yaml.safe_dump(
            {
                "default_environment": "dev",
                "environments": {
                    name: {
                        "issuer": ISSUER,
                        "client_id": CLIENT_ID,
                        "dashboard": f"https://dashboard.{name}.test",
                        "gateway": f"https://gateway.{name}.test",
                    }
                    for name in ("dev", "staging")
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("ONEX_ENVIRONMENTS_FILE", str(environments))
    for name in (
        "ONEX_ENV",
        "ONEX_API_KEY",
        "ONEX_API_BASE_URL",
        "ONEX_API_KEY_FILE",
        "OMNI_HOME",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(cli_tui, "signed_in_account", STORED_ACCOUNT)
    monkeypatch.setattr(cli_tui, "who_and_how", WHO_AND_HOW)
    monkeypatch.setattr(cli_tui, "sign_in_required", SIGN_IN_REQUIRED)
    monkeypatch.setattr(
        cli_tui, "HandlerOnexCommand", lambda: _FailingRead([_status_doc("off")], 0)
    )
    monkeypatch.setattr(cli_tui, "_default_read_server", lambda *_: {})
    # Only a case that sets this lower lets onex look again by itself.
    monkeypatch.setattr(cli_tui, "_GATE_SECONDS", 600)
    realm = FakeRealm(device_answers=["ok"])
    monkeypatch.setattr(sign_in_cli, "_http", realm.client)
    monkeypatch.setattr(sign_in_cli.webbrowser, "open", lambda *_a, **_k: False)
    base = tmp_path_factory.getbasetemp()
    if "PYTEST_XDIST_WORKER" in os.environ:  # one folder for every worker
        base = base.parent
    screens = base / "signed-out-edge-cases"
    screens.mkdir(exist_ok=True)
    made = _World(home, realm, screens)
    yield made
    made.check_pictures()


async def _ready(pilot: Pilot[int], app: OnexTui) -> None:
    await sup.settle(pilot, 10)
    await app.workers.wait_for_complete()
    await sup.settle(pilot, 10)


async def _enter(pilot: Pilot[int], app: OnexTui, text: str) -> None:
    await _type(pilot, text)
    await pilot.press("enter")
    await _ready(pilot, app)


async def _until(pilot: Pilot[int], seen: Callable[[], bool]) -> None:
    for _ in range(300):  # a busy computer looks a little later
        if seen():
            return
        await pilot.pause(0.05)
    shown = sup.screen_text(cast(OnexTui, pilot.app))
    raise AssertionError(f"not seen within 15 seconds, but:\n{shown}")


def _who(app: OnexTui) -> str:
    return str(app.screen_stack[0].query_one("#who").render())


def _tab_who(app: OnexTui) -> str:
    return str(app.screen.query_one("#tab-who").render()).strip()


def _signed_out_tab(size: tuple[int, int]) -> str:
    """At 80 columns the tabs leave room for the account's empty dot only."""
    return "○" if size[0] == 80 else "○ not signed in"


def _toasts(app: OnexTui) -> str:
    return " ".join(" ".join(toasts(app)).replace("▌", " ").split())


def _says_cloud_went_off(app: OnexTui, where: str = "DEV") -> bool:
    """The one line that says why tasks no longer go to the cloud."""
    line = f"Cloud is off: not signed in to {where}. Type /login."
    return line in _toasts(app)


def _says_no_key_for_staging(app: OnexTui) -> bool:
    """The same line for a person who is signed in there."""
    return "Your cloud key is for another environment, not STAGING" in _toasts(app)


async def _settled(pilot: Pilot[int], app: OnexTui) -> None:
    """The page has stopped changing: its parts are drawn one after the other."""
    before, same = "", 0
    for _ in range(150):
        await pilot.pause(0.1)
        now = sup.screen_text(app)
        same = same + 1 if now == before else 0
        if same == 5:
            return
        before = now
    raise AssertionError("still changing after 15 seconds")


def _account(app: OnexTui) -> str:
    assert isinstance(app.screen, SettingsScreen)
    return str(app.screen.query_one("#saccount").render()).strip()


def _waiting(app: OnexTui) -> bool:
    """Settings says, on the screen, that this window follows another one later."""
    return CHANGED_ELSEWHERE in " ".join(sup.screen_text(app).split())


def _runs(app: OnexTui, group: str) -> bool:
    """Whether a read of the status or of the Settings page is still under way."""
    return any(w.group == group and not w.is_finished for w in app.workers)


def _one_bad_look(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """From now on a first look finds nobody, as while the file is being saved; a second
    one reads the file. Returns, for each first look, whether the sign-in screen was up
    right after it: no wait lies between, so a busy computer changes nothing."""
    look, opened = OnexTui.sync_gate, []

    def misread(app: OnexTui, *, again: bool = False, glance: bool = False) -> None:
        with monkeypatch.context() as saving:
            if glance:
                saving.setattr(cli_tui, "signed_in_account", lambda: None)
                saving.setattr(cli_tui, "who_and_how", lambda _node: (None, "left"))
            look(app, again=again, glance=glance)
        if glance:
            opened.append(app.gated())

    monkeypatch.setattr(OnexTui, "sync_gate", misread)
    return opened


async def _open_settings(pilot: Pilot[int], app: OnexTui) -> None:
    app.open_section("settings")
    await _until(pilot, lambda: bool(app.screen.query("#saccount")))


def _mode(app: OnexTui) -> str:
    return str(app.screen_stack[0].query_one("#status").render())


@at_both_sizes
async def test_signed_out_edge_cases_header(
    size: tuple[int, int], world: _World
) -> None:
    world.work_locally()
    world.sign_in()
    app = world.app()
    async with app.run_test(size=size) as pilot:
        await _ready(pilot, app)
        assert NAME in _who(app)
        await _enter(pilot, app, "/logout")
        await _until(pilot, lambda: NOT_SIGNED_IN in _who(app))
        assert NOT_SIGNED_IN in world.shoot(app, "header")
        assert NAME not in _who(app)


@at_both_sizes
async def test_signed_out_edge_cases_first_look(
    size: tuple[int, int], world: _World
) -> None:
    """The first status read takes seconds; the stored name does not wait for it."""
    world.sign_in()
    may_read = asyncio.Event()

    async def slow_status() -> ModelTuiStatus:
        await may_read.wait()
        return await cli_tui.load_status()

    app = OnexTui(root=cli, runner=world.onex, load_status=slow_status)
    async with app.run_test(size=size) as pilot:
        await _until(pilot, lambda: NAME in _who(app))
        world.shoot(app, "first_look")
        assert not app._status_read
        may_read.set()
        await _ready(pilot, app)
        assert NAME in _who(app)


@pytest.mark.parametrize("then", ["other_person", "environment"])
@at_both_sizes
async def test_signed_out_edge_cases_first_read_late(
    size: tuple[int, int], then: str, world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Somebody signs in elsewhere while the very first read is under way. That read
    still says nobody; the next change is followed all the same."""
    monkeypatch.setattr(cli_tui, "_GATE_SECONDS", 0.2)
    world.work_locally()
    world.sign_in("staging")  # the same person in both
    may_end, began = asyncio.Event(), asyncio.Event()

    async def slow_status() -> ModelTuiStatus:
        status = await cli_tui.load_status()
        began.set()
        await may_end.wait()
        return status

    app = OnexTui(root=cli, runner=world.onex, load_status=slow_status)
    async with app.run_test(size=size) as pilot:
        await _until(pilot, began.is_set)
        world.sign_in("dev")
        await _until(pilot, lambda: _who(app).split() == ["DEV", NAME])
        may_end.set()
        await _ready(pilot, app)
        if then == "environment":
            world.store.choose_environment("staging")
        else:
            world.sign_in("dev", name="somebody")
        shown = ["STAGING", NAME] if then == "environment" else ["DEV", "somebody"]
        await _until(pilot, lambda: _who(app).split() == shown)
        world.shoot(app, f"first_read_late_{then}")


@at_both_sizes
async def test_signed_out_edge_cases_settings(
    size: tuple[int, int], world: _World
) -> None:
    world.work_locally()
    world.sign_in()
    app = world.app()
    async with app.run_test(size=size) as pilot:
        await _ready(pilot, app)
        await _enter(pilot, app, "/settings")
        assert _account(app) == EMAIL
        await pilot.press("escape")
        await _enter(pilot, app, "/logout")
        await _enter(pilot, app, "/settings")
        world.shoot(app, "settings")
        assert _account(app) == NOT_SIGNED_IN


@at_both_sizes
async def test_signed_out_edge_cases_dashboard(
    size: tuple[int, int], world: _World
) -> None:
    world.work_locally()
    world.sign_in()
    app = world.app()
    async with app.run_test(size=size) as pilot:
        await _ready(pilot, app)
        await _enter(pilot, app, "/dashboard")
        assert "●" in _tab_who(app), _tab_who(app)
        await pilot.press("escape")
        await _enter(pilot, app, "/logout")
        await _enter(pilot, app, "/dashboard")
        await _until(pilot, lambda: _tab_who(app) == _signed_out_tab(size))
        world.shoot(app, "dashboard")
        assert isinstance(app.screen, DashboardScreen)  # this computer's own numbers


@at_both_sizes
async def test_signed_out_edge_cases_next_start(
    size: tuple[int, int], world: _World
) -> None:
    world.sign_in()
    first = world.app()
    async with first.run_test(size=size) as pilot:
        await _ready(pilot, first)
        assert not first.gated()  # control: signed in, onex starts at the prompt
        await _enter(pilot, first, "/logout")
        assert STORED_ACCOUNT() is None
    second = world.app()
    async with second.run_test(size=size) as pilot:
        await _ready(pilot, second)
        text = world.shoot(second, "next_start")
        assert isinstance(second.screen, SignInScreen)
        assert "How do you want to start?" in text, text
        await _enter(pilot, second, "summarize this")
        assert isinstance(second.screen, SignInScreen)
        assert not world.onex.sent("delegate"), world.onex.calls


@at_both_sizes
async def test_signed_out_edge_cases_cloud_refused(
    size: tuple[int, int], world: _World
) -> None:
    world.work_locally()
    world.save_cloud_key()
    world.sign_in()
    app = world.app()
    async with app.run_test(size=size) as pilot:
        await _ready(pilot, app)
        await pilot.press("shift+tab")
        await pilot.pause()
        assert _mode(app).startswith("Cloud (DEV)"), _mode(app)
        world.sign_out_elsewhere()
        await _enter(pilot, app, "summarize this")
        text = world.shoot(app, "cloud_refused")
        assert "Cloud needs you to sign in to DEV first" in text, text
        assert _mode(app).startswith("Local"), _mode(app)
        assert not world.onex.sent("cloud"), world.onex.calls


@at_both_sizes
async def test_signed_out_edge_cases_local_runs(
    size: tuple[int, int], world: _World
) -> None:
    world.work_locally()
    app = world.app()
    async with app.run_test(size=size) as pilot:
        await _ready(pilot, app)
        await _enter(pilot, app, "summarize this")
        text = world.shoot(app, "local_runs")
        assert LOCAL_ANSWER in text, text
        assert len(world.onex.sent("delegate")) == 1, world.onex.calls
        assert not world.onex.sent("cloud"), world.onex.calls


@at_both_sizes
async def test_signed_out_edge_cases_other_window(
    size: tuple[int, int], world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_tui, "_GATE_SECONDS", 0.2)
    world.sign_in()
    app = world.app()
    async with app.run_test(size=size) as pilot:
        await _ready(pilot, app)
        assert not app.gated()
        world.sign_out_elsewhere()
        await _until(pilot, app.gated)
        await sup.settle(pilot)
        text = world.shoot(app, "other_window")
        assert "How do you want to start?" in text, text
        assert NAME not in _who(app)
        world.sign_in()  # and back in, in that other window
        await _until(pilot, lambda: not app.gated())
        await _until(pilot, lambda: NAME in _who(app))
        assert not app.must_sign_in()  # /dashboard opens again


@at_both_sizes
async def test_signed_out_edge_cases_other_window_local_work(
    size: tuple[int, int], world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_tui, "_GATE_SECONDS", 0.2)
    world.work_locally()
    world.save_cloud_key()
    world.sign_in()
    app = world.app()
    async with app.run_test(size=size, notifications=True) as pilot:
        await _ready(pilot, app)
        await pilot.press("shift+tab")
        await pilot.pause()
        assert NAME in _who(app)
        assert _mode(app).startswith("Cloud (DEV)"), _mode(app)
        world.sign_out_elsewhere()
        await _until(pilot, lambda: NOT_SIGNED_IN in _who(app))
        await _until(pilot, lambda: _says_cloud_went_off(app))
        world.shoot(app, "other_window_local_work")
        assert _mode(app).startswith("Local"), _mode(app)
        assert not app.gated()  # local work was chosen: no sign-in screen


@pytest.mark.parametrize("page", ["settings", "dashboard"])
@at_both_sizes
async def test_signed_out_edge_cases_other_window_open_page(
    size: tuple[int, int], page: str, world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_tui, "_GATE_SECONDS", 0.2)
    world.work_locally()
    world.sign_in()
    app = world.app()
    async with app.run_test(size=size) as pilot:
        await _ready(pilot, app)
        await _enter(pilot, app, f"/{page}")
        assert "●" in _tab_who(app), _tab_who(app)
        world.sign_out_elsewhere()
        await _until(pilot, lambda: NOT_SIGNED_IN in _who(app))
        await _ready(pilot, app)
        world.shoot(app, f"other_window_open_{page}")
        assert _tab_who(app) == _signed_out_tab(size)
        if page == "settings":
            assert _account(app) == NOT_SIGNED_IN
        world.sign_in()
        await _until(pilot, lambda: NAME in _who(app))
        await _ready(pilot, app)
        assert "●" in _tab_who(app), _tab_who(app)
        if page == "settings":
            assert _account(app) == EMAIL


@at_both_sizes
async def test_signed_out_edge_cases_other_window_status_first(
    size: tuple[int, int], world: _World
) -> None:
    world.work_locally()
    world.sign_in()
    app = world.app()
    async with app.run_test(size=size) as pilot:
        await _ready(pilot, app)
        await _enter(pilot, app, "/settings")
        assert _account(app) == EMAIL
        world.sign_out_elsewhere()
        await app._refresh_status()
        await _ready(pilot, app)
        world.shoot(app, "other_window_status_first")
        assert _account(app) == NOT_SIGNED_IN


@at_both_sizes
async def test_signed_out_edge_cases_other_window_other_person(
    size: tuple[int, int], world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_tui, "_GATE_SECONDS", 0.2)
    world.sign_in()
    app = world.app()
    async with app.run_test(size=size) as pilot:
        await _ready(pilot, app)
        await _enter(pilot, app, "/settings")
        assert _account(app) == EMAIL
        world.sign_in(name="somebody")  # `onex login --again` saves over the first
        await _until(pilot, lambda: _account(app) == "somebody@example.test")
        await sup.settle(pilot)
        world.shoot(app, "other_window_other_person")
        assert app._status.account == "somebody@example.test"
        assert "somebody" in _who(app)
        if size[0] > 80:  # at 80 columns only the dot is drawn
            assert "somebody" in _tab_who(app), _tab_who(app)


@at_both_sizes
async def test_signed_out_edge_cases_other_window_environment(
    size: tuple[int, int], world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_tui, "_GATE_SECONDS", 0.2)
    world.save_cloud_key()
    world.sign_in("dev")
    world.sign_in("staging", name="somebody")
    app = world.app()
    async with app.run_test(size=size, notifications=True) as pilot:
        await _ready(pilot, app)
        await pilot.press("shift+tab")
        await _enter(pilot, app, "/settings")
        assert _who(app).startswith("DEV"), _who(app)
        assert NAME in _who(app)
        assert _mode(app).startswith("Cloud (DEV)"), _mode(app)
        world.store.choose_environment("staging")
        await _until(pilot, lambda: "somebody" in _who(app))
        await _until(pilot, lambda: _says_no_key_for_staging(app))
        await _ready(pilot, app)
        world.shoot(app, "other_window_environment")
        assert _who(app).startswith("STAGING"), _who(app)
        assert _account(app) == "somebody@example.test"
        assert _mode(app).startswith("Local"), _mode(app)  # no key for staging
        world.sign_in("dev", name="somebody")  # the same person in both
        world.store.choose_environment("dev")
        await _until(pilot, lambda: _who(app).startswith("DEV"))
        await _ready(pilot, app)
        shown = str(app.screen.query_one("#senvironment .svalue").render())
        assert shown.startswith("dev"), shown


@at_both_sizes
async def test_signed_out_edge_cases_other_window_environment_nobody(
    size: tuple[int, int], world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_tui, "_GATE_SECONDS", 0.2)
    world.work_locally()
    world.save_cloud_key()
    world.sign_in("dev")
    app = world.app()
    async with app.run_test(size=size, notifications=True) as pilot:
        await _ready(pilot, app)
        await pilot.press("shift+tab")
        assert _who(app).split() == ["DEV", NAME], _who(app)
        world.store.choose_environment("staging")
        await _until(pilot, lambda: _who(app).split() == ["STAGING", *NOBODY])
        await _until(pilot, lambda: _says_cloud_went_off(app, "STAGING"))
        world.shoot(app, "other_window_environment_nobody")
        assert _mode(app).startswith("Local"), _mode(app)


@at_both_sizes
async def test_signed_out_edge_cases_other_window_same_switch_twice(
    size: tuple[int, int], world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The page switched back in between, so the second switch is news again."""
    monkeypatch.setattr(cli_tui, "_GATE_SECONDS", 0.2)
    world.sign_in("dev")
    world.sign_in("staging", name="somebody")
    app = world.app()
    async with app.run_test(size=size) as pilot:
        await _ready(pilot, app)
        await _enter(pilot, app, "/settings")
        for _ in range(2):
            world.store.choose_environment("staging")
            await _until(pilot, lambda: _account(app) == "somebody@example.test")
            await _ready(pilot, app)
            world.shoot(app, "other_window_same_switch_twice")
            app.screen.query_one("#env-dev", Button).press()
            await _until(pilot, lambda: _account(app) == EMAIL)
            await _ready(pilot, app)
            await pilot.pause(0.5)  # many looks


@pytest.mark.parametrize("staging", ["somebody", "nobody"])
@at_both_sizes
async def test_signed_out_edge_cases_other_window_switch_waits(
    size: tuple[int, int],
    staging: str,
    world: _World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_tui, "_GATE_SECONDS", 0.2)
    shown = "somebody" if staging == "somebody" else NOT_SIGNED_IN
    world.save_cloud_key()
    world.sign_in("dev")
    if staging == "somebody":
        world.sign_in("staging", name="somebody")
    world.onex.cloud_may_end.clear()
    app = world.app()
    async with app.run_test(size=size, notifications=True) as pilot:
        await _ready(pilot, app)
        await pilot.press("shift+tab")
        await _type(pilot, "a long task")
        await pilot.press("enter")
        await _until(pilot, world.onex.cloud_started.is_set)
        world.store.choose_environment("staging")
        await pilot.pause(1.5)  # many looks
        assert _who(app).split() == ["DEV", NAME], _who(app)
        assert _mode(app).startswith("Cloud (DEV)"), _mode(app)
        world.shoot(app, f"other_window_switch_waits_{staging}")
        app.open_section("dashboard")  # its tab row names the same person
        await _until(pilot, lambda: bool(app.screen.query("#tab-who")))
        if size[0] > 80:  # at 80 columns only the dot is drawn
            await _until(pilot, lambda: NAME in _tab_who(app))
        await pilot.pause(0.5)  # and it stays
        if size[0] > 80:
            assert NAME in _tab_who(app), _tab_who(app)
        # Nothing of it is said while the task runs.
        assert "STAGING" not in _toasts(app), _toasts(app)
        world.onex.cloud_may_end.set()
        if staging == "somebody":
            await _until(pilot, lambda: _says_no_key_for_staging(app))
        else:
            await _until(pilot, lambda: _says_cloud_went_off(app, "STAGING"))
        await _until(pilot, lambda: _who(app).split() == ["STAGING", *shown.split()])
        if staging == "somebody":  # the status too, not only the drawn name
            assert app._status.account == "somebody@example.test"
        if size[0] > 80:
            await _until(pilot, lambda: shown.lower() in _tab_who(app))
        await pilot.press("escape")
        await _until(pilot, lambda: len(app.screen_stack) == 1)
        await _until(pilot, lambda: _mode(app).startswith("Local"))
        assert CLOUD_ANSWER in " ".join(sup.screen_text(app).split())


@pytest.mark.parametrize("header_moves", ["task_ends", "status_read"])
@at_both_sizes
async def test_signed_out_edge_cases_other_window_settings_line(
    size: tuple[int, int],
    header_moves: str,
    world: _World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The header keeps who the task was sent as and Settings shows who is stored now;
    one line says why, for as long as they differ."""
    monkeypatch.setattr(cli_tui, "_GATE_SECONDS", 0.2)
    world.work_locally()
    world.sign_in("dev")
    world.sign_in("staging", name="somebody")
    app = world.app()
    may_end = asyncio.Event()

    async def other_task() -> None:
        await may_end.wait()

    async with app.run_test(size=size) as pilot:
        await _ready(pilot, app)
        app._start_task(other_task, verb="Working")
        await _open_settings(pilot, app)
        await _until(pilot, lambda: EMAIL in _account(app))
        world.store.choose_environment("staging")
        await pilot.pause(1)  # many looks: both still show the task's person
        assert _who(app).split() == ["DEV", NAME], _who(app)
        assert EMAIL in _account(app)
        assert not _waiting(app)
        await pilot.press("escape")
        await _until(pilot, lambda: len(app.screen_stack) == 1)
        await _open_settings(pilot, app)
        await _until(pilot, lambda: "somebody@" in _account(app))
        await _until(pilot, lambda: _waiting(app))
        world.shoot(app, f"other_window_settings_line_{header_moves}")
        await pilot.pause(1)
        assert app.busy()
        assert _who(app).split() == ["DEV", NAME], _who(app)
        assert _waiting(app)
        if header_moves == "status_read":
            app.refresh_status_soon()
            await _until(pilot, lambda: "STAGING" in _who(app))
            await _until(pilot, lambda: not _waiting(app))
            assert app.busy()
        may_end.set()
        await _until(pilot, lambda: _who(app).split() == ["STAGING", "somebody"])
        await _until(pilot, lambda: not _waiting(app))
        assert "somebody@" in _account(app)


@pytest.mark.parametrize("then", ["other_person", "signs_out"])
@at_both_sizes
async def test_signed_out_edge_cases_other_window_settings_catches_up(
    size: tuple[int, int],
    then: str,
    world: _World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A status read moves the header to the other environment under a running task: an
    open Settings page goes there too, and follows who is signed in there."""
    monkeypatch.setattr(cli_tui, "_GATE_SECONDS", 0.2)
    world.work_locally()
    world.sign_in("dev")
    world.sign_in("staging", name="somebody")
    app = world.app()
    may_end = asyncio.Event()

    async def other_task() -> None:
        await may_end.wait()

    async with app.run_test(size=size) as pilot:
        await _ready(pilot, app)
        app._start_task(other_task, verb="Working")
        await _open_settings(pilot, app)
        await _until(pilot, lambda: EMAIL in _account(app))
        world.store.choose_environment("staging")
        app.refresh_status_soon()
        await _until(pilot, lambda: _who(app).split() == ["STAGING", "somebody"])
        await _until(pilot, lambda: "somebody@" in _account(app))
        if then == "other_person":
            world.sign_in("staging", name="other")
            await _until(pilot, lambda: _who(app).split() == ["STAGING", "other"])
            await _until(pilot, lambda: "other@" in _account(app))
        else:
            world.store.clear("staging")
            await _until(pilot, lambda: _who(app).split() == ["STAGING", *NOBODY])
            await _until(pilot, lambda: NOT_SIGNED_IN in _account(app))
        assert app.busy()
        await _until(pilot, lambda: not _waiting(app))
        if size[0] > 80:  # at 80 columns only the dot is drawn
            shown = "other" if then == "other_person" else NOT_SIGNED_IN.lower()
            await _until(pilot, lambda: shown in _tab_who(app))
        await _settled(pilot, app)
        world.shoot(app, f"other_window_settings_catches_up_{then}")
        may_end.set()
        await _until(pilot, lambda: not app.busy())


@pytest.mark.parametrize("why", ["no_task", "own_switch", "other_person", "unreadable"])
@at_both_sizes
async def test_signed_out_edge_cases_other_window_settings_no_line(
    size: tuple[int, int],
    why: str,
    world: _World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only another window's switch of environment waits for a task. With no task, or for
    another person in the same environment, the header follows at the next look; the page
    follows as soon as it is read again, and one that cannot be read shows nobody."""
    world.work_locally()
    world.sign_in("dev")
    world.sign_in("staging", name="somebody")
    app = world.app()
    may_end = asyncio.Event()
    may_fail = threading.Event()

    async def other_task() -> None:
        await may_end.wait()

    async with app.run_test(size=size) as pilot:
        await _ready(pilot, app)
        # No look and no status read from here on: the header stays where it is.
        await _until(pilot, lambda: app._status_read and not _runs(app, "status"))
        monkeypatch.setattr(app, "refresh_status_soon", lambda *_a, **_k: None)
        if why == "no_task":
            world.store.choose_environment("staging")
            await _open_settings(pilot, app)
        else:
            app._start_task(other_task, verb="Working")
            if why == "other_person":  # signed in there since the last look
                world.sign_in("dev", name="other")
            await _open_settings(pilot, app)
            await _until(pilot, lambda: bool(app.screen.query("#env-staging")))
            await _until(pilot, lambda: not _runs(app, "settings"))  # drawn and done
            if why == "own_switch":
                app.screen.query_one("#env-staging", Button).press()
            elif why == "unreadable":

                def unreadable(*_args: object) -> dict[str, object]:
                    may_fail.wait(10)
                    raise OSError("cannot read")

                monkeypatch.setattr(tui_settings, "settings_view", unreadable)
                world.sign_in("dev", name="other")
                app.sync_gate()
                for _ in range(10):  # the header has followed, the page reads
                    await pilot.pause(0.1)
                    assert _who(app).split() == ["DEV", "other"], _who(app)
                    assert not _waiting(app)
                may_fail.set()
        shown = {"unreadable": "", "other_person": "other@example.test"}.get(
            why, "somebody@example.test"
        )
        await _until(pilot, lambda: _account(app) == shown)
        for _ in range(10):
            await pilot.pause(0.1)
            assert _who(app).split()[0] == "DEV", _who(app)
            assert not _waiting(app)
        world.shoot(app, f"other_window_settings_no_line_{why}")
        may_end.set()
        await _until(pilot, lambda: not app.busy())


@pytest.mark.parametrize("staging", ["nobody", "somebody"])
@at_both_sizes
async def test_signed_out_edge_cases_other_window_task_end(
    size: tuple[int, int],
    staging: str,
    world: _World,
) -> None:
    """The task's end shows the waiting switch whole. No look comes by itself here, so
    an earlier person left beside the new badge would stay until the test ends."""
    shown = "somebody" if staging == "somebody" else NOT_SIGNED_IN
    world.save_cloud_key()
    world.sign_in("dev")
    if staging == "somebody":
        world.sign_in("staging", name="somebody")
    world.onex.cloud_may_end.clear()
    app = world.app()
    async with app.run_test(size=size, notifications=True) as pilot:
        await _ready(pilot, app)
        await pilot.press("shift+tab")
        await _type(pilot, "a long task")
        await pilot.press("enter")
        await _until(pilot, world.onex.cloud_started.is_set)
        world.store.choose_environment("staging")
        await pilot.pause()
        assert _who(app).split() == ["DEV", NAME], _who(app)
        world.onex.cloud_may_end.set()
        await _until(pilot, lambda: not app.busy())
        await pilot.pause()
        assert _who(app).split() == ["STAGING", *shown.split()], _who(app)
        if staging == "somebody":
            await _until(pilot, lambda: _says_no_key_for_staging(app))
        else:
            await _until(pilot, lambda: _says_cloud_went_off(app, "STAGING"))
        world.shoot(app, f"other_window_task_end_{staging}")
        assert app._status.account == (
            "somebody@example.test" if staging == "somebody" else None
        )


@at_both_sizes
async def test_signed_out_edge_cases_other_window_one_bad_look(
    size: tuple[int, int], world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sign-in that is being saved reads as nobody once: that alone changes nothing."""
    monkeypatch.setattr(cli_tui, "_GATE_SECONDS", 60)
    world.work_locally()
    world.save_cloud_key()
    world.sign_in()
    app = world.app()
    async with app.run_test(size=size) as pilot:
        await _ready(pilot, app)
        await pilot.press("shift+tab")
        await pilot.pause()
        with monkeypatch.context() as saving:
            saving.setattr(cli_tui, "signed_in_account", lambda: None)
            saving.setattr(cli_tui, "who_and_how", lambda _node: (None, "left"))
            app.sync_gate()  # as a status read does when it lands
        await pilot.pause()
        world.shoot(app, "other_window_one_bad_look")
        assert NAME in _who(app), _who(app)
        assert _mode(app).startswith("Cloud (DEV)"), _mode(app)


@at_both_sizes
async def test_signed_out_edge_cases_other_window_mid_task_read(
    size: tuple[int, int], world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A status read moved the TUI to the new environment during a task: a sign-out
    there is shown at once, not when the task ends."""
    monkeypatch.setattr(cli_tui, "_GATE_SECONDS", 0.2)
    world.work_locally()
    world.save_cloud_key()
    world.sign_in("dev")
    world.sign_in("staging", name="somebody")
    world.onex.cloud_may_end.clear()
    app = world.app()
    async with app.run_test(size=size, notifications=True) as pilot:
        await _ready(pilot, app)
        await pilot.press("shift+tab")
        await _type(pilot, "a long task")
        await pilot.press("enter")
        await _until(pilot, world.onex.cloud_started.is_set)
        world.store.choose_environment("staging")
        app.refresh_status_soon()
        await _until(pilot, lambda: _who(app).split() == ["STAGING", "somebody"])
        world.store.clear("staging")
        await _until(pilot, lambda: NOT_SIGNED_IN in _who(app))
        assert app.busy()
        world.shoot(app, "other_window_mid_task_read")
        world.onex.cloud_may_end.set()
        await _until(pilot, lambda: not app.busy())
        await _until(pilot, lambda: _says_cloud_went_off(app, "STAGING"))


@pytest.mark.parametrize("staging", ["signs_out", "nobody", "somebody"])
@at_both_sizes
async def test_signed_out_edge_cases_other_window_mid_task_switch_back(
    size: tuple[int, int],
    staging: str,
    world: _World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The other window switches and switches back during one task, and a status read
    saw the environment in between: this window knows its own person again."""
    monkeypatch.setattr(cli_tui, "_GATE_SECONDS", 0.2)
    world.work_locally()
    world.save_cloud_key()
    world.sign_in("dev")
    if staging != "nobody":
        world.sign_in("staging", name="somebody")
    world.onex.cloud_may_end.clear()
    app = world.app()
    async with app.run_test(size=size) as pilot:
        await _ready(pilot, app)
        await pilot.press("shift+tab")
        await _type(pilot, "a long task")
        await pilot.press("enter")
        await _until(pilot, world.onex.cloud_started.is_set)
        world.store.choose_environment("staging")
        app.refresh_status_soon()
        there = NOBODY if staging == "nobody" else ["somebody"]
        await _until(pilot, lambda: _who(app).split() == ["STAGING", *there])
        if staging == "signs_out":
            world.store.clear("staging")
            await _until(pilot, lambda: NOT_SIGNED_IN in _who(app))
        during = _who(app)
        world.store.choose_environment("dev")
        await pilot.pause(1)  # many looks
        assert _who(app) == during  # not one environment beside the other's person
        world.onex.cloud_may_end.set()
        await _until(pilot, lambda: not app.busy())
        await _until(pilot, lambda: _who(app).split() == ["DEV", NAME])
        # What /login and the status go by, not only the drawn name.
        await _until(pilot, lambda: app._status.account == EMAIL)
        world.shoot(app, f"other_window_mid_task_switch_back_{staging}")


@at_both_sizes
async def test_signed_out_edge_cases_other_window_late_read(
    size: tuple[int, int], world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A slow status read that began before the other window's switch ends after it."""
    monkeypatch.setattr(cli_tui, "_GATE_SECONDS", 0.2)
    world.work_locally()
    world.sign_in("staging", name="somebody")
    may_end, began = asyncio.Event(), asyncio.Event()
    may_end.set()

    async def slow_status() -> ModelTuiStatus:
        status = await cli_tui.load_status()
        began.set()
        await may_end.wait()
        return status

    app = OnexTui(root=cli, runner=world.onex, load_status=slow_status)
    async with app.run_test(size=size) as pilot:
        await _ready(pilot, app)
        assert _who(app).split() == ["DEV", *NOBODY], _who(app)
        may_end.clear()
        began.clear()
        app.refresh_status_soon()
        await _until(pilot, began.is_set)
        world.store.choose_environment("staging")
        await _until(pilot, lambda: _who(app).split() == ["STAGING", "somebody"])
        may_end.set()
        await _ready(pilot, app)
        await pilot.pause(1)  # many looks
        world.shoot(app, "other_window_late_read")
        assert _who(app).split() == ["STAGING", "somebody"], _who(app)


@at_both_sizes
async def test_signed_out_edge_cases_other_window_start_signed_out(
    size: tuple[int, int], world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_tui, "_GATE_SECONDS", 0.2)
    app = world.app()
    async with app.run_test(size=size) as pilot:
        await _ready(pilot, app)
        assert app.gated()
        line = app.screen_stack[0].query_one("#next-step")
        assert "Sign in" in str(line.render()), line.render()
        world.sign_in()
        await _until(pilot, lambda: not app.gated())
        await _ready(pilot, app)
        world.shoot(app, "other_window_start_signed_out")
        assert NAME in _who(app)
        assert "Sign in" not in str(line.render()), line.render()


@at_both_sizes
async def test_signed_out_edge_cases_other_window_read_fails(
    size: tuple[int, int], world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: list[bool] = []

    def unreadable(*_args: object) -> dict[str, object]:
        reads.append(True)
        raise OSError("unreadable")

    monkeypatch.setattr(cli_tui, "_GATE_SECONDS", 0.2)
    world.work_locally()
    world.sign_in()
    app = world.app()
    async with app.run_test(size=size) as pilot:
        await _ready(pilot, app)
        await _enter(pilot, app, "/settings")
        with monkeypatch.context() as broken:
            broken.setattr(tui_settings, "settings_view", unreadable)
            world.sign_out_elsewhere()
            await _until(pilot, lambda: _account(app) == "")
            await pilot.pause(1.5)  # many more looks: a failing read is not repeated
            assert len(reads) == 1
            world.shoot(app, "other_window_read_fails")
        world.sign_in()
        await _until(pilot, lambda: _account(app) == EMAIL)


@at_both_sizes
async def test_signed_out_edge_cases_other_window_busy(
    size: tuple[int, int], world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_tui, "_GATE_SECONDS", 0.2)
    world.work_locally()
    world.save_cloud_key()
    world.sign_in()
    app = world.app()
    may_end = asyncio.Event()

    async def other_task() -> None:
        await may_end.wait()

    async with app.run_test(size=size, notifications=True) as pilot:
        await _ready(pilot, app)
        await pilot.press("shift+tab")
        app._start_task(other_task, verb="Working")
        world.sign_out_elsewhere()
        await _until(pilot, lambda: NOT_SIGNED_IN in _who(app))
        assert app._cloud
        may_end.set()
        await _until(pilot, lambda: _mode(app).startswith("Local"))
        await _until(pilot, lambda: _says_cloud_went_off(app))
        world.shoot(app, "other_window_busy")


@at_both_sizes
async def test_signed_out_edge_cases_offline(
    size: tuple[int, int], world: _World
) -> None:
    world.sign_in()
    world.realm.reachable = False
    app = world.app()
    async with app.run_test(size=size) as pilot:
        await _ready(pilot, app)
        await _enter(pilot, app, "/logout")
        await _until(pilot, app.gated)
        await sup.settle(pilot)
        text = world.shoot(app, "offline")
        assert STORED_ACCOUNT() is None
        assert "the sign-in server did not confirm it" in text, text


def _refuses_and_records(keychain: _LockedKeychain) -> None:
    """The control of the case below: both ways in refuse, and both are recorded."""
    assert keychain.asked == []
    found = subprocess.run(
        ["security", "find-generic-password", "-s", "onex"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert found.returncode == 36
    assert "User interaction is not allowed" in found.stderr
    with pytest.raises(RuntimeError, match="locked"):
        sys.modules["keyring"].set_password("onex", "person", "value")
    by_path = subprocess.run(["/usr/bin/security", "unlock-keychain"], check=False)
    assert by_path.returncode == 36
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("keyring.errors")
    assert sorted(keychain.asked) == [
        "import keyring.errors",
        "keyring set_password",
        "security find-generic-password",
        "security unlock-keychain",
    ]


@at_both_sizes
async def test_signed_out_edge_cases_locked_keychain(
    size: tuple[int, int],
    world: _World,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keychain = _LockedKeychain(tmp_path / "keychain", monkeypatch)
    _refuses_and_records(keychain)
    before = keychain.asked
    app = world.app()
    async with app.run_test(size=size) as pilot:
        await _ready(pilot, app)
        assert app.gated()
        await choose(pilot, app, "sign-in")
        await _until(pilot, lambda: not app.gated())
        await _ready(pilot, app)
        world.shoot(app, "locked_keychain")
        assert world.onex.sent("login"), world.onex.calls
        assert STORED_ACCOUNT() == EMAIL
        assert NAME in _who(app)
    app = world.app()
    async with app.run_test(size=size) as pilot:
        await _ready(pilot, app)
        assert NAME in _who(app)
        await _enter(pilot, app, "/logout")
        await _until(pilot, app.gated)
        assert STORED_ACCOUNT() is None
    assert keychain.asked == before  # onex itself asked nothing


@at_both_sizes
async def test_signed_out_edge_cases_expires_mid_task(
    size: tuple[int, int], world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_tui, "_GATE_SECONDS", 0.2)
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
        world.server_ends_the_sign_in()
        await _until(pilot, lambda: NOT_SIGNED_IN in _who(app))
        assert app._cloud  # the task that was sent is still a cloud task
        world.onex.cloud_may_end.set()
        await _until(pilot, lambda: not app.busy())
        await _until(pilot, lambda: _mode(app).startswith("Local"))
        await _until(pilot, lambda: _says_cloud_went_off(app))
        text = world.shoot(app, "expires_mid_task")
        assert CLOUD_ANSWER in text, text
        await pilot.press("shift+tab")  # Cloud again: it says why it cannot
        await _until(pilot, lambda: "Your sign-in ended after a break" in _toasts(app))
        await _enter(pilot, app, "the next task")
        assert len(world.onex.sent("cloud", "delegate")) == 1, world.onex.calls
        assert len(world.onex.sent("delegate")) == 1, world.onex.calls


@pytest.mark.parametrize("change", ["signs_in", "switches"])
@at_both_sizes
async def test_signed_out_edge_cases_first_read_meanwhile(
    size: tuple[int, int], change: str, world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The change elsewhere is seen while the very first read is under way. That read
    still says what was before; this window keeps what it showed."""
    monkeypatch.setattr(cli_tui, "_GATE_SECONDS", 0.2)
    world.work_locally()
    world.sign_in("staging", name="somebody")
    if change == "switches":
        world.sign_in("dev")
    may_end, began = asyncio.Event(), asyncio.Event()

    async def slow_status() -> ModelTuiStatus:
        status = await cli_tui.load_status()
        began.set()
        await may_end.wait()
        return status

    app = OnexTui(root=cli, runner=world.onex, load_status=slow_status)
    async with app.run_test(size=size) as pilot:
        await _until(pilot, began.is_set)
        if change == "switches":
            await _until(pilot, lambda: _who(app).split() == ["DEV", NAME])
            world.store.choose_environment("staging")
            account = "somebody@example.test"
            await _until(pilot, lambda: app._status.account == account)
        else:
            world.sign_in("dev")
            account = EMAIL
            await _until(pilot, lambda: _who(app).split() == ["DEV", NAME])
        may_end.set()
        await _ready(pilot, app)
        await pilot.pause(1)  # many looks
        world.shoot(app, f"first_read_meanwhile_{change}")
        shown = ["STAGING", "somebody"] if change == "switches" else ["DEV", NAME]
        assert _who(app).split() == shown, _who(app)
        assert app._status.account == account  # what /login goes by


@at_both_sizes
async def test_signed_out_edge_cases_read_mid_task(
    size: tuple[int, int], world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sign-in goes during a cloud task and a status read lands: the task that was
    sent is still a cloud task, and Cloud goes off when it ends."""
    monkeypatch.setattr(cli_tui, "_GATE_SECONDS", 0.2)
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
        await _until(pilot, lambda: NOT_SIGNED_IN in _who(app))
        reads = app._status_reads
        app.refresh_status_soon()
        await _until(pilot, lambda: app._status_reads > reads)
        await app.workers.wait_for_complete(
            [w for w in app.workers if w.group == "status"]
        )
        await pilot.pause(0.5)
        world.shoot(app, "read_mid_task")
        assert app.busy()
        assert app._cloud
        world.onex.cloud_may_end.set()
        await _until(pilot, lambda: not app.busy())
        await _until(pilot, lambda: _mode(app).startswith("Local"))
        await _until(pilot, lambda: _says_cloud_went_off(app))
        assert CLOUD_ANSWER in " ".join(sup.screen_text(app).split())


@at_both_sizes
async def test_signed_out_edge_cases_read_mid_local_task(
    size: tuple[int, int], world: _World
) -> None:
    """The cloud key goes during a task that is no cloud task, and a status read lands:
    no sign-in changed, and Cloud still goes off when that task ends."""
    world.work_locally()
    world.save_cloud_key()
    world.sign_in()
    app = world.app()
    may_end = asyncio.Event()

    async def other_task() -> None:
        await may_end.wait()

    async with app.run_test(size=size, notifications=True) as pilot:
        await _ready(pilot, app)
        await pilot.press("shift+tab")
        assert app._cloud
        app._start_task(other_task, verb="Working")
        (world.home / ".onex" / "credentials.json").unlink()
        world.sign_in()
        app._show_status(app._status)  # as a status read does when it lands
        may_end.set()
        await _until(pilot, lambda: not app.busy())
        await _until(pilot, lambda: _mode(app).startswith("Local"))
        await _until(pilot, lambda: "DEV needs a cloud key" in _toasts(app))
        world.shoot(app, "read_mid_local_task")


@at_both_sizes
async def test_signed_out_edge_cases_no_saved_name(
    size: tuple[int, int], world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A status read under way during a task sees the old person and the new
    environment, whose person has no saved name: the email's first part is shown."""
    monkeypatch.setattr(cli_tui, "_GATE_SECONDS", 0.2)
    world.work_locally()
    world.sign_in("dev")
    world.sign_in("staging", name="somebody")
    nameless = world.store.load("staging")
    assert nameless is not None
    world.store.save(nameless.model_copy(update={"name": None}))
    may_end, began, task_may_end = asyncio.Event(), asyncio.Event(), asyncio.Event()
    may_end.set()

    async def slow_status() -> ModelTuiStatus:
        status = await cli_tui.load_status()
        began.set()
        await may_end.wait()
        return status

    async def other_task() -> None:
        await task_may_end.wait()

    app = OnexTui(root=cli, runner=world.onex, load_status=slow_status)
    async with app.run_test(size=size) as pilot:
        await _ready(pilot, app)
        assert _who(app).split() == ["DEV", NAME], _who(app)
        app._start_task(other_task, verb="Working")
        may_end.clear()
        began.clear()
        app.refresh_status_soon()
        await _until(pilot, began.is_set)
        world.store.choose_environment("staging")
        may_end.set()
        await _until(pilot, lambda: "STAGING" in _who(app))
        await pilot.pause(0.5)
        world.shoot(app, "no_saved_name")
        assert app.busy()
        assert _who(app).split() == ["STAGING", "somebody"], _who(app)
        task_may_end.set()
        await _until(pilot, lambda: not app.busy())


@at_both_sizes
async def test_signed_out_edge_cases_status_read_bad_look(
    size: tuple[int, int], world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same when a status read that names the person lands in that moment."""
    world.sign_in()
    app = world.app()
    async with app.run_test(size=size) as pilot:
        await _ready(pilot, app)
        opened = _one_bad_look(monkeypatch)
        app._show_status(app._status)
        assert opened == [False]
        await pilot.pause(1)
        assert not isinstance(app.screen, SignInScreen)
        assert _who(app).split() == ["DEV", NAME], _who(app)
        world.shoot(app, "status_read_bad_look")


@pytest.mark.parametrize("then", ["back", "gone"])
@at_both_sizes
async def test_signed_out_edge_cases_task_end_bad_look(
    size: tuple[int, int], then: str, world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One look that finds nobody at a task's end opens nothing; a second one does."""
    world.sign_in()
    app = world.app()
    may_end = asyncio.Event()

    async def other_task() -> None:
        await may_end.wait()

    async with app.run_test(size=size) as pilot:
        await _ready(pilot, app)
        app._start_task(other_task, verb="Working")
        await pilot.pause()
        if then == "gone":
            world.sign_out_elsewhere()
        opened = _one_bad_look(monkeypatch)
        may_end.set()
        await _until(pilot, lambda: bool(opened))
        assert opened[0] is False
        if then == "gone":
            await _until(pilot, lambda: isinstance(app.screen, SignInScreen))
            await _until(  # the screen is up before it is drawn
                pilot, lambda: "How do you want to start?" in sup.screen_text(app)
            )
        else:
            await pilot.pause(1)
            assert not isinstance(app.screen, SignInScreen)
            assert _who(app).split() == ["DEV", NAME], _who(app)
        world.shoot(app, f"task_end_bad_look_{then}")


@at_both_sizes
async def test_signed_out_edge_cases_environment(
    size: tuple[int, int], world: _World
) -> None:
    world.work_locally()
    world.save_cloud_key()
    world.sign_in("dev")
    app = world.app()
    async with app.run_test(size=size, notifications=True) as pilot:
        await _ready(pilot, app)
        assert NAME in _who(app)
        await pilot.press("shift+tab")
        await pilot.pause()
        assert _mode(app).startswith("Cloud (DEV)"), _mode(app)
        await _enter(pilot, app, "/settings")
        app.screen.query_one("#env-staging", Button).press()
        # First, because it goes away by itself after some seconds.
        await _until(pilot, lambda: _says_cloud_went_off(app, "STAGING"))
        await _ready(pilot, app)
        await _until(
            pilot, lambda: _who(app).split() == ["STAGING", *NOT_SIGNED_IN.split()]
        )
        await _until(pilot, lambda: _mode(app).startswith("Local"))
        await _until(pilot, lambda: _account(app) == NOT_SIGNED_IN)
        world.shoot(app, "environment")
        app.screen.query_one("#env-dev", Button).press()
        await _ready(pilot, app)
        assert _account(app) == EMAIL  # dev's own sign-in was kept
