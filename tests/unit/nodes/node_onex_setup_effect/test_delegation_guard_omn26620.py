# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The operator asked that the delegation hook stay off without a runnable model.

Failure modes for OMN-26620 AC86 and AC87:
  G1  failed models enable the hook through a click, Space or Save.
  G2  an empty setup sends an enable command or gives no remedy.
  G3  the last runnable model disappears and leaves the hook installed.
  G4  Keep it, a refused removal, or removing one of several turns delegation off.
"""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    ModelTuiSelection,
    ModelTuiStatus,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    GEMINI,
    QWEN,
    Backend,
    app,
    command,
    model_entry,
    offline,
    screen_text,
    settle,
    start,
    text_in,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _hosted_listing,
    _wait_for_models,
)

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]
#: A model the stub provider listing holds.
_PICKED = "qwen/qwen3.8-27b"
# Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the menu and every hint name /config and /model, not /providers or /models.
_WARNING = "No model can run tasks yet. Add a provider on Providers (/config)."


class _Store(Backend):
    """Model the saved list and the hook state that subsequent reads observe."""

    def __init__(self, entries, *, enabled=False, fail=()):
        super().__init__(fail=fail)
        self.entries = tuple(entries)
        self.enabled = enabled

    async def capture(self, argv, stdin=None):
        result = await super().capture(argv, stdin)
        if result[0] == 0:
            if argv[:2] == ("models", "remove"):
                provider = argv[2]
                model = argv[argv.index("--model") + 1] if "--model" in argv else None
                self.entries = tuple(
                    e
                    for e in self.entries
                    if e.provider != provider or (model and e.model_id != model)
                )
            elif argv[:2] in (("delegation", "off"), ("delegation", "on")):
                self.enabled = argv[1] == "on"
        return result

    def writes(self):
        return [
            c[:2]
            for c in self.calls
            if c[:2]
            in (("models", "remove"), ("delegation", "on"), ("delegation", "off"))
        ]

    def make_app(self):
        made = app(self, chosen=lambda: ModelTuiSelection(entries=self.entries))

        async def status():
            return ModelTuiStatus(
                models=len(self.entries),
                delegation="hook" if self.enabled else "off",
                hooks={"prompt_hook": "installed"} if self.enabled else {},
                signed_in=True,
            )

        made._load_status = status
        return made


async def _refuses(entries):
    store = _Store(entries)
    the_app = store.make_app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        await pilot.press("space")
        await settle(pilot)
        await pilot.click("#dturn")
        await settle(pilot)
        assert store.writes() == []
        assert the_app.screen.query_one("#dturn").on is False
        # Amended 2026-12-06 (OMN-26620, operator report and screen review R1: one plain sentence, the switch agrees) (R1-05)
        assert "Add a model first with /config" in " ".join(
            text_in(the_app, the_app.screen.query_one("#dnote")).split()
        )
        the_app.screen.set_all(True)
        await pilot.press("ctrl+s")
        await settle(pilot)
        assert store.writes() == []
        assert the_app.screen.query_one("#dturn").on is False


async def test_switch_stays_off_with_only_failed_models():
    await _refuses((model_entry(GEMINI, status="failed"),))


async def test_switch_stays_off_with_no_models():
    await _refuses(())


async def test_switch_accepts_an_untested_model():
    store = _Store((model_entry(GEMINI, status="untested"),))
    the_app = store.make_app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        await pilot.press("space")
        await settle(pilot)
        assert store.enabled
        assert "No model can run tasks yet" not in screen_text(the_app)


async def _ask(pilot, the_app, page):
    await start(pilot)
    await command(pilot, page)
    if page == "config":
        table = the_app.screen.query_one("#providers")
        table.move_cursor(
            row=next(
                i for i, k in enumerate(table.rows) if str(k.value) == "openrouter"
            )
        )
        table.focus()
    await pilot.press("x")
    await settle(pilot)


@pytest.mark.parametrize("page", ["config", "model"])
@pytest.mark.parametrize("status", ["ready", "untested"])
async def test_remove_last_usable_turns_delegation_off(page, status):
    store = _Store((model_entry(GEMINI, status=status),), enabled=True)
    the_app = store.make_app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await _ask(pilot, the_app, page)
        question = the_app.screen.query_one("#rm-question")
        assert " ".join(text_in(the_app, question).split()) == (
            "OpenRouter is the only provider tasks can use. If you remove it, "
            "onex can't run tasks until you add another, and delegation turns off."
        )
        assert store.writes() == []
        await pilot.click("#rm-yes")
        await settle(pilot)
        assert store.writes() == [("models", "remove"), ("delegation", "off")]
        assert ("models", "remove", "openrouter", "--allow-last") in store.calls
        await pilot.press("escape")
        await command(pilot, "delegation")
        assert the_app.screen.query_one("#dturn").on is False
        assert _WARNING in " ".join(
            text_in(the_app, the_app.screen.query_one("#dnote")).split()
        )


@pytest.mark.parametrize("page", ["config", "model"])
async def test_keep_it_leaves_delegation_on(page):
    store = _Store((model_entry(GEMINI),), enabled=True)
    the_app = store.make_app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await _ask(pilot, the_app, page)
        assert "delegation turns off" in str(
            the_app.screen.query_one("#rm-question").render()
        )
        await pilot.press("enter")
        await settle(pilot)
        assert store.writes() == []
        assert store.enabled
        assert len(store.entries) == 1


async def test_refused_removal_leaves_the_hook_on():
    store = _Store((model_entry(GEMINI),), enabled=True, fail=(("models", "remove"),))
    the_app = store.make_app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await _ask(pilot, the_app, "config")
        await pilot.click("#rm-yes")
        await settle(pilot)
        assert store.writes() == [("models", "remove")]
        assert store.enabled


async def test_another_untested_provider_keeps_the_hook_on():
    store = _Store(
        (model_entry(GEMINI), model_entry(QWEN, provider="local", status="untested")),
        enabled=True,
    )
    the_app = store.make_app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await _ask(pilot, the_app, "config")
        assert "delegation turns off" not in str(
            the_app.screen.query_one("#rm-question").render()
        )
        await pilot.click("#rm-yes")
        await settle(pilot)
        assert store.writes() == [("models", "remove")]
        assert store.enabled


async def test_failed_sibling_is_kept_when_the_last_runnable_model_is_removed():
    store = _Store(
        (model_entry(GEMINI), model_entry(QWEN, status="failed")), enabled=True
    )
    the_app = store.make_app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await _ask(pilot, the_app, "model")
        assert "delegation turns off" in str(
            the_app.screen.query_one("#rm-question").render()
        )
        await pilot.click("#rm-yes")
        await settle(pilot)
        assert ("models", "remove", "openrouter", "--model", GEMINI) in store.calls
        assert store.writes() == [("models", "remove"), ("delegation", "off")]
        assert [e.model_id for e in store.entries] == [QWEN]


async def test_removal_while_off_leaves_the_hook_alone():
    store = _Store((model_entry(GEMINI),))
    the_app = store.make_app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await _ask(pilot, the_app, "config")
        assert "delegation turns off" not in str(
            the_app.screen.query_one("#rm-question").render()
        )
        await pilot.click("#rm-yes")
        await settle(pilot)
        assert store.writes() == [("models", "remove")]


async def test_failed_hook_removal_reports_the_partial_result():
    store = _Store((model_entry(GEMINI),), enabled=True, fail=(("delegation", "off"),))
    the_app = store.make_app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await _ask(pilot, the_app, "config")
        await pilot.click("#rm-yes")
        await settle(pilot)
        assert store.writes() == [("models", "remove"), ("delegation", "off")]
        assert store.entries == ()
        assert store.enabled
        note = str(the_app.screen.query_one("#note").render())
        assert "removed" in note
        # Amended 2026-12-06 (OMN-26620, operator report and screen review R1: one plain sentence, the switch agrees)
        assert "could not turn off" in note


async def _untick_in_picker(pilot, the_app):
    await start(pilot)
    await command(pilot, "config")
    table = the_app.screen.query_one("#providers")
    table.move_cursor(
        row=next(i for i, k in enumerate(table.rows) if str(k.value) == "openrouter")
    )
    table.focus()
    await pilot.press("enter")
    await _wait_for_models(pilot)
    await pilot.press("space", "ctrl+s")
    await settle(pilot)


def _picker_app(store):
    the_app = store.make_app()
    the_app._stored_key = lambda _: SecretStr("sk-or-v1-" + "x" * 20 + "da63")
    the_app._list_models, _ = _hosted_listing(outcome="listed", message="")
    return the_app


@pytest.mark.parametrize("status", ["ready", "untested"])
async def test_picker_removal_of_the_last_usable_turns_delegation_off(status):
    """G3 by the add window's Ctrl+S, not only by x."""
    store = _Store((model_entry(_PICKED, status=status),), enabled=True)
    the_app = _picker_app(store)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await _untick_in_picker(pilot, the_app)
        question = the_app.screen.query_one("#rm-question")
        assert "delegation turns off" in " ".join(text_in(the_app, question).split())
        assert store.writes() == []
        await pilot.click("#rm-yes")
        await settle(pilot, 15)
        assert store.writes() == [("models", "remove"), ("delegation", "off")]
        removal = ("models", "remove", "openrouter", "--expect-model", _PICKED)
        assert (*removal, "--allow-last") in store.calls
        assert not store.enabled


async def test_picker_keep_it_changes_nothing():
    store = _Store((model_entry(_PICKED),), enabled=True)
    the_app = _picker_app(store)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await _untick_in_picker(pilot, the_app)
        await pilot.press("enter")
        await settle(pilot)
        assert store.writes() == []
        assert store.enabled


async def test_refused_model_removal_reads_the_hook_state_again():
    """The hook may change while the removal runs; a refusal still reads it."""
    store = _Store(
        (model_entry(GEMINI), model_entry(QWEN)),
        enabled=True,
        fail=(("models", "remove"),),
    )
    the_app = store.make_app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await _ask(pilot, the_app, "model")
        assert the_app.delegation_on
        store.enabled = False  # switched off elsewhere meanwhile
        await pilot.click("#rm-yes")
        await settle(pilot)
        assert store.writes() == [("models", "remove")]
        assert not the_app.delegation_on
