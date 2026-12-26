# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A task typed before any model is set up runs once one is (OMN-26620 AC191).

Failure modes, listed before the code:

K1  the text is lost, or the task is sent with no model to answer it
K2  the person is told to go to Providers instead of being taken there, or not told why
K3  the task does not run once a model is added, runs twice, or runs out of sight
K4  it runs although the person left without adding a model
K5  a second task typed meanwhile: the older one runs, or both do
K6  it is sent although the only model failed its test
K7  the text is written to disk before it runs
K8  with no task waiting, adding a model no longer ends on the Models page
K9  it runs under an open window, or never once that window is closed
K10 it stops a test that runs on the page, or a command that runs, or never runs after
K11 typed before onex has read the setup, it is sent, refused and lost
K12 a task refused although a model is set up is kept, and so sent again without end
K13 the same before the setup is read: what an earlier session saved, or no word of it
K14 a follow-up that was kept is sent as a new task: it says nothing without the answer
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from textual.pilot import Pilot

from omnimarket.handlers.task_context import Exchange, TaskContext
from omnimarket.models.model_catalog_entry import ModelCatalogEntry
from omnimarket.models.model_local_server import ModelFoundServer
from omnimarket.nodes.node_model_setup_effect.handlers import local_server_search
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    ModelTuiSelection,
    ModelTuiStatus,
    OnexTui,
    StatusStore,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    FixedSelectionTui,
    model_entry,
    no_usage,
    offline,
    one,
    screen_text,
    settle,
    until,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _root

pytestmark = pytest.mark.unit

__all__ = ["offline", "pytestmark"]

SIZE = (120, 34)
#: What ``onex delegate`` says with no model set up (recorded 2026-12-24).
REFUSED = (
    "No model answered: no model is set up. Add one with: onex models add <provider>."
)
TASK, SECOND = "explain app.py", "add a test for parse"
SERVER = ModelFoundServer(
    name="Ollama", base_url="http://127.0.0.1:11434", models=("house-model:8b",)
)


@pytest.fixture(autouse=True)
def _one_server_here(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_tui, "sign_in_required", lambda: False)
    monkeypatch.setattr(
        local_server_search, "find_local_servers", lambda **_: (SERVER,)
    )


class _Machine(Backend):
    """onex with no model until ``onex models add`` puts one in."""

    def __init__(self, *, test: str = "passed") -> None:
        super().__init__()
        self.entries: list[ModelCatalogEntry] = []
        self.test = test
        self.status_reads = 0
        #: While set, a model test and ``onex doctor`` wait for it.
        self.held: asyncio.Event | None = None
        #: While set, the read of the setup waits for it.
        self.unread: asyncio.Event | None = None
        self.refuses = False
        #: What went along with each task that was sent.
        self.along: list[object] = []

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:2] == ("models", "add"):
            self.calls.append(argv)
            model = argv[argv.index("--model") + 1]
            ready = self.test == "passed"
            self.entries.append(
                model_entry(
                    model,
                    provider="local",
                    url=SERVER.base_url,
                    status="ready" if ready else "failed",
                )
            )
            row = {"provider": "local", "model": model, "status": self.test}
            return int(not ready), json.dumps(row), ""
        if self.held and (argv[0] == "doctor" or argv[:2] == ("models", "test")):
            await self.held.wait()
        if argv[:1] == ("delegate",):
            self.calls.append(argv)
            self.along.append(stdin)
            if self.refuses or not self.entries:
                return 1, "", REFUSED
            result = {"response": "It parses the file.", "model_name": "house-model:8b"}
            return 0, json.dumps({"status": "success", "result": result}), ""
        return await super().capture(argv, stdin)

    @property
    def sent(self) -> list[str]:
        """The tasks that were sent to a model, in order."""
        return [call[1] for call in self.calls if call[:1] == ("delegate",)]


def _app(machine: _Machine) -> OnexTui:
    async def status() -> ModelTuiStatus:
        if machine.unread is not None:
            await machine.unread.wait()
        ready = sum(entry.status == "ready" for entry in machine.entries)
        machine.status_reads += 1
        return ModelTuiStatus(
            models=len(machine.entries),
            runnable_models=ready,
            ready_models=ready,
            delegation="off",
            signed_in=True,
            account="sample.person@example.test",
        )

    async def nothing_used() -> object:
        return no_usage()

    return FixedSelectionTui(
        chosen=lambda: ModelTuiSelection(entries=tuple(machine.entries)),
        root=_root,
        runner=machine,
        load_status=status,
        load_usage=nothing_used,
    )


async def _type(pilot: Pilot[int], text: str) -> None:
    prompt = pilot.app.screen.query_one("#prompt")
    prompt.focus()
    prompt.value = text
    await pilot.press("enter")
    await settle(pilot, 12)


def _page(the_app: OnexTui) -> str:
    return type(the_app.screen).__name__


async def _status_read(pilot: Pilot[int], machine: _Machine) -> None:
    """onex has read the setup again, as it does after each change of it."""
    before = machine.status_reads
    pilot.app.refresh_status_soon()
    assert await until(pilot, lambda: machine.status_reads > before)
    await settle(pilot, 12)


async def _typed_with_no_model(pilot: Pilot[int], text: str = TASK) -> None:
    await settle(pilot, 6)
    await _type(pilot, text)
    assert await until(pilot, lambda: _page(pilot.app) == "ProvidersScreen")
    assert await until(pilot, lambda: "Ollama" in screen_text(pilot.app))


async def _add_the_servers_model(pilot: Pilot[int]) -> None:
    await pilot.press("enter")
    assert await until(pilot, lambda: _page(pilot.app) == "ProviderModelsScreen")
    table = one(pilot.app, "#found")
    assert await until(pilot, lambda: bool(table.entries))
    table.focus_rows()
    # Amended 2026-12-24 (OMN-26620 AC212): the only model of a server is marked already.
    await pilot.press("ctrl+s")
    await until(pilot, lambda: _page(pilot.app) != "ProviderModelsScreen")
    await settle(pilot, 12)


async def test_ac191_the_task_runs_once_after_the_first_model_is_added() -> None:
    """K1, K2, K3."""
    machine = _Machine()
    the_app = _app(machine)
    async with the_app.run_test(size=SIZE) as pilot:
        await _typed_with_no_model(pilot)
        assert machine.sent == []
        assert "kept your task" in " ".join(screen_text(the_app).split())
        await _add_the_servers_model(pilot)
        assert await until(pilot, lambda: bool(machine.sent))
        assert await until(pilot, lambda: "It parses the file." in screen_text(the_app))
        assert TASK in screen_text(the_app)
        await _status_read(pilot, machine)  # and a later one sends nothing more
    assert machine.sent == [TASK]


async def test_ac191_leaving_without_a_model_sends_nothing_and_keeps_the_task() -> None:
    """K4: and it still runs when the model comes later."""
    machine = _Machine()
    the_app = _app(machine)
    async with the_app.run_test(size=SIZE) as pilot:
        await _typed_with_no_model(pilot)
        await pilot.press("escape")
        await settle(pilot, 12)
        assert _page(the_app) != "ProvidersScreen"
        await _status_read(pilot, machine)
        assert machine.sent == []
        said = " ".join(screen_text(the_app).split())
        assert TASK in said
        assert "keeps this task" in said
        await _type(pilot, "/config")
        assert await until(pilot, lambda: "Ollama" in screen_text(the_app))
        await _add_the_servers_model(pilot)
        assert await until(pilot, lambda: bool(machine.sent))
    assert machine.sent == [TASK]


async def test_ac191_a_second_task_takes_the_place_of_the_first() -> None:
    """K5: and the screen says so."""
    machine = _Machine()
    the_app = _app(machine)
    async with the_app.run_test(size=SIZE) as pilot:
        await _typed_with_no_model(pilot)
        await pilot.press("escape")
        await settle(pilot, 12)
        await _type(pilot, SECOND)
        assert await until(pilot, lambda: _page(the_app) == "ProvidersScreen")
        await pilot.press("escape")
        await settle(pilot, 12)
        said = " ".join(screen_text(the_app).split())
        assert "in place of the one before" in said, said
        await _type(pilot, "/config")
        assert await until(pilot, lambda: "Ollama" in screen_text(the_app))
        await _add_the_servers_model(pilot)
        assert await until(pilot, lambda: bool(machine.sent))
        await settle(pilot, 12)
    assert machine.sent == [SECOND]


async def test_ac191_a_model_that_failed_its_test_gets_no_task() -> None:
    """K6: the task goes on waiting for a model that can run it."""
    machine = _Machine(test="failed")
    the_app = _app(machine)
    async with the_app.run_test(size=SIZE) as pilot:
        await _typed_with_no_model(pilot)
        await _add_the_servers_model(pilot)
        assert machine.sent == []
        await pilot.press("escape")  # out of the server's models, back on Providers
        assert await until(pilot, lambda: _page(the_app) == "ProvidersScreen")
        await _status_read(pilot, machine)  # with the failed model there
        assert machine.sent == []
        machine.entries[0] = machine.entries[0].model_copy(update={"status": "ready"})
        the_app.refresh_status_soon()  # as a test that passes later does
        assert await until(pilot, lambda: bool(machine.sent))
    assert machine.sent == [TASK]


def _model_from_another_terminal(machine: _Machine) -> None:
    machine.entries.append(
        model_entry(
            "house-model:8b", provider="local", url=SERVER.base_url, status="ready"
        )
    )


async def _answered(pilot: Pilot[int], machine: _Machine) -> None:
    assert await until(pilot, lambda: bool(machine.sent)), _page(pilot.app)
    assert await until(pilot, lambda: "It parses the file." in screen_text(pilot.app))
    assert machine.sent == [TASK]


@pytest.mark.parametrize(
    ("keys", "window"),
    [(["enter"], "ProviderModelsScreen"), (["down", "enter"], "KeyScreen")],
    ids=["the server's models", "a key"],
)
async def test_ac191_an_open_window_is_waited_for(keys: list[str], window: str) -> None:
    """K9: the answer would be out of sight, and what is typed there lost."""
    machine = _Machine()
    the_app = _app(machine)
    async with the_app.run_test(size=SIZE) as pilot:
        await _typed_with_no_model(pilot)
        await pilot.press(*keys)
        assert await until(pilot, lambda: _page(the_app) == window), _page(the_app)
        _model_from_another_terminal(machine)
        await _status_read(pilot, machine)
        assert (_page(the_app), machine.sent) == (window, [])
        await pilot.press("escape")
        await _answered(pilot, machine)


async def test_ac191_a_test_that_runs_on_the_page_is_not_stopped() -> None:
    """K10: Esc on a page at work stops its work; the kept task must not."""
    machine = _Machine(test="failed")
    the_app = _app(machine)
    async with the_app.run_test(size=SIZE) as pilot:
        await _typed_with_no_model(pilot)
        await _add_the_servers_model(pilot)
        await pilot.press("escape")
        assert await until(pilot, lambda: _page(the_app) == "ProvidersScreen")
        machine.held = asyncio.Event()
        assert the_app.screen.current() == "local"
        await pilot.press("t")
        assert await until(pilot, lambda: the_app.screen._busy)
        machine.entries[0] = machine.entries[0].model_copy(update={"status": "ready"})
        await _status_read(pilot, machine)
        assert (_page(the_app), the_app.screen._busy) == ("ProvidersScreen", True)
        assert machine.sent == []
        machine.held.set()
        assert await until(pilot, lambda: not getattr(the_app.screen, "_busy", False))
        if not machine.sent:  # or else as soon as the page is left
            await pilot.press("escape")
        await _answered(pilot, machine)


async def test_ac191_a_command_that_runs_is_waited_for() -> None:
    """K10: one thing at a time, and then the task."""
    machine = _Machine()
    the_app = _app(machine)
    async with the_app.run_test(size=SIZE) as pilot:
        await _typed_with_no_model(pilot)
        await pilot.press("escape")
        await settle(pilot, 12)
        machine.held = asyncio.Event()
        await _type(pilot, "/doctor")
        assert await until(pilot, lambda: the_app._active_task is not None)
        _model_from_another_terminal(machine)
        await _status_read(pilot, machine)
        assert machine.sent == []
        assert the_app._active_task is not None
        machine.held.set()
        await _answered(pilot, machine)


async def test_ac191_the_waiting_task_is_on_no_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """K7: it is held in memory only."""
    monkeypatch.setenv("HOME", str(tmp_path))
    the_app = _app(_Machine())
    async with the_app.run_test(size=SIZE) as pilot:
        await _typed_with_no_model(pilot)
        await pilot.press("escape")
        await settle(pilot, 12)
    files = [path for path in tmp_path.rglob("*") if path.is_file()]
    assert files  # the status is saved there, so this looks in the right place
    holding = [p for p in files if TASK.encode() in p.read_bytes()]
    assert holding == []


async def test_ac191_with_no_task_waiting_an_added_model_shows_on_models() -> None:
    """K8 control: as before."""
    machine = _Machine()
    the_app = _app(machine)
    async with the_app.run_test(size=SIZE) as pilot:
        await settle(pilot, 6)
        await _type(pilot, "/config")
        assert await until(pilot, lambda: "Ollama" in screen_text(the_app))
        await _add_the_servers_model(pilot)
        assert await until(pilot, lambda: _page(the_app) == "ModelPickScreen")
    assert machine.sent == []


async def test_ac191_a_task_typed_before_the_setup_is_read_is_kept_too() -> None:
    """K11: in the first second after onex opens. The setup decides once it is read."""
    machine = _Machine()
    machine.unread = asyncio.Event()
    the_app = _app(machine)
    async with the_app.run_test(size=SIZE) as pilot:
        await _type(pilot, TASK)
        assert await until(pilot, lambda: bool(machine.sent))
        await settle(pilot, 12)
        assert the_app._active_task is not None
        machine.unread.set()
        assert await until(pilot, lambda: _page(the_app) == "ProvidersScreen")
        assert await until(pilot, lambda: "Ollama" in screen_text(the_app))
        assert "kept your task" in " ".join(screen_text(the_app).split())
        assert machine.sent == [TASK]
        await _add_the_servers_model(pilot)
        assert await until(pilot, lambda: "It parses the file." in screen_text(the_app))
        await _status_read(pilot, machine)
    assert machine.sent == [TASK, TASK]


@pytest.mark.parametrize("before", [False, True], ids=["none", "with a model"])
async def test_ac191_a_task_refused_before_the_setup_is_read_is_sent_once(
    before: bool,
) -> None:
    """K13: its model has no key, so sending it again cannot help."""
    if before:  # an earlier session
        StatusStore.save(ModelTuiStatus(models=1, runnable_models=1, ready_models=1))
    machine = _Machine()
    _model_from_another_terminal(machine)
    machine.refuses, machine.unread = True, asyncio.Event()
    the_app = _app(machine)
    async with the_app.run_test(size=SIZE) as pilot:
        await _type(pilot, TASK)
        assert await until(pilot, lambda: bool(machine.sent))
        await settle(pilot, 24)
        machine.unread.set()
        assert await until(pilot, lambda: "did not run" in screen_text(the_app))
        await _status_read(pilot, machine)
        assert _page(the_app) != "ProvidersScreen"
    assert machine.sent == [TASK]


async def test_ac191_a_task_refused_with_a_model_set_up_is_sent_once() -> None:
    """K12: the failure is shown, and the task is not kept."""
    machine = _Machine()
    _model_from_another_terminal(machine)
    machine.refuses = True
    the_app = _app(machine)
    async with the_app.run_test(size=SIZE) as pilot:
        await settle(pilot, 12)
        await _type(pilot, TASK)
        assert await until(pilot, lambda: "did not run" in screen_text(the_app))
        await _status_read(pilot, machine)
        assert _page(the_app) != "ProvidersScreen"
    assert machine.sent == [TASK]


@pytest.mark.parametrize("read", [True, False], ids=["read", "not yet read"])
async def test_ac201_a_follow_up_that_waits_for_a_model_stays_one(read: bool) -> None:
    """K14: the only model was removed in another terminal, and onex has read that, or not."""
    machine = _Machine()
    _model_from_another_terminal(machine)
    if not read:
        machine.unread = asyncio.Event()
    the_app = _app(machine)
    async with the_app.run_test(size=SIZE) as pilot:
        await settle(pilot, 12)
        await _type(pilot, TASK)
        assert await until(pilot, lambda: "It parses the file." in screen_text(the_app))
        machine.entries.clear()
        if read:
            await _status_read(pilot, machine)
        await _type(pilot, f"+ {SECOND}")
        if machine.unread is not None:
            machine.unread.set()
        assert await until(pilot, lambda: _page(the_app) == "ProvidersScreen")
        before = len(machine.sent)
        _model_from_another_terminal(machine)
        await _status_read(pilot, machine)
        assert await until(pilot, lambda: len(machine.sent) > before)
        assert await until(pilot, lambda: the_app._active_task is None)
    assert machine.sent[-1] == SECOND
    along = machine.along[-1]
    assert isinstance(along, TaskContext)
    assert along.earlier == (Exchange(TASK, "It parses the file."),)
