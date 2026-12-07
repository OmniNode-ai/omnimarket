# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The operator wants only the ticked changes saved and each tested model identified.

The independent review found stale or repeated tests, removal of unseen models,
blocked removal with a refused key, inaccessible help, clipped model details,
two context formats, missing credential status, a key label on local addresses,
and an extra blank row above the buttons in the add window.
"""

from __future__ import annotations

import json
from threading import Event

import pytest

from omnimarket.handlers import handler_model_keys
from omnimarket.handlers.model_catalog import EMPTY_INDEX
from omnimarket.nodes.node_model_setup_effect.handlers import (
    handler_model_setup as setup,
)
from omnimarket.nodes.node_model_setup_effect.models.model_model_setup_request import (
    ModelModelSetupRequest,
)
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    ModelTuiSelection,
    selected_models,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    model_entry,
    offline,
    screen_text,
    settle,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _wait_for_models
from tests.unit.nodes.node_onex_setup_effect.test_provider_add_window_omn26620 import (
    _FIRST,
    _app,
    _changes,
    _enter,
)
from tests.unit.nodes.node_onex_setup_effect.test_provider_picker_omn26620 import (
    _picker,
)

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(90)]


async def test_empty_picker_preserves_a_model_added_elsewhere(monkeypatch):
    made, backend = _app(last=True)
    async with made.run_test() as pilot:
        await _enter(pilot, made, "openrouter")
        await _wait_for_models(pilot)

        async def current():
            return ModelTuiSelection(
                entries=(model_entry(_FIRST), model_entry("concurrent"))
            )

        made.load_selection = current
        await pilot.press("space", "ctrl+s")
        await settle(pilot)
        if made.screen.query("#rm-yes"):
            await pilot.click("#rm-yes")
        await settle(pilot)
        assert _changes(backend) == [
            ("models", "remove", "openrouter", "--model", _FIRST)
        ]
    # A model can also arrive after the picker rereads the list, before deletion.
    monkeypatch.setattr(
        setup.HandlerModelSetup, "is_set_up", lambda _self, _provider: True
    )
    monkeypatch.setattr(
        handler_model_keys,
        "resolve_local_byok_credential_models",
        lambda _provider: (_FIRST, "concurrent"),
    )
    with pytest.raises(
        handler_model_keys.ModelKeyRefusedError, match="saved models changed"
    ):
        handler_model_keys.remove_key(
            "openrouter", allow_last=True, expected_models=(_FIRST,)
        )


async def test_key_result_is_consumed_without_second_listing():
    made, _ = _app()
    listing = made._list_models
    calls = []

    def once(provider, key):
        calls.append(provider)
        result = listing(provider, key)
        return (
            result
            if len(calls) == 1
            else result.model_copy(update={"outcome": "rejected", "models": ()})
        )

    made._list_models = once
    async with made.run_test() as pilot:
        await _enter(pilot, made, "anthropic")
        made.screen.query_one("#ks-field").value = "sample-" + "x" * 30
        await pilot.press("enter")
        await _wait_for_models(pilot)
        assert calls == ["anthropic"]
        assert _FIRST in screen_text(made)


# Amended 2026-12-06 (OMN-26620 Amendment 22, AC111): openrouter/free is a
# router, which may answer from another model, so the strict check is proved on
# a model that is not one.
_PLAIN = "google/gemma-4-31b-it:free"


@pytest.mark.parametrize(
    ("answered", "expected"), [(_PLAIN, "ready"), (_FIRST, "failed")]
)
def test_pinned_proof_is_verified_and_survives_reopening(
    tmp_path, monkeypatch, answered, expected
):
    proof = tmp_path / "receipt.json"
    pins = []

    def delegate(backend, model=None):
        pins.append(model)
        proof.write_text(
            json.dumps({"status": "success", "backend_id": backend, "model": answered})
        )
        return 0, "", str(proof)

    handler = setup.HandlerModelSetup(run_delegation=delegate)
    monkeypatch.setattr(handler, "is_set_up", lambda _: True)
    monkeypatch.setattr(handler, "_results_path", lambda: tmp_path / "model_tests.json")
    monkeypatch.setattr(
        setup, "resolve_local_byok_credential_models", lambda _: (_FIRST, _PLAIN)
    )
    request = ModelModelSetupRequest(
        operation="test", provider="openrouter", models=(_PLAIN,)
    )
    result = handler.handle(request)
    assert pins == [_PLAIN]
    assert result.tests[0].status == ("passed" if expected == "ready" else "failed")
    status = handler._status("openrouter")
    entries = selected_models([status.model_dump(mode="json")], [], EMPTY_INDEX).entries
    assert {e.model_id: e.status for e in entries} == {
        _FIRST: "untested",
        _PLAIN: expected,
    }


@pytest.mark.parametrize("refused", [True, False])
async def test_saved_model_stays_unticked_when_listing_arrives(refused):
    made, _ = _app(refused=refused, last=True)
    listing = made._list_models
    release = Event()

    def delayed(provider, key):
        assert release.wait(timeout=15)
        return listing(provider, key)

    made._list_models = delayed
    async with made.run_test() as pilot:
        try:
            await _enter(pilot, made, "openrouter")
            table = made.screen.query_one("#found")
            table.focus_rows()
            await pilot.press("space")
            assert not table.ticked
        finally:
            release.set()
        await _wait_for_models(pilot)
        await made.screen.workers.wait_for_complete()
        assert not table.ticked


async def test_refused_saved_key_can_remove_its_last_model():
    made, backend = _app(refused=True, last=True)
    async with made.run_test() as pilot:
        await _enter(pilot, made, "openrouter")
        await _wait_for_models(pilot)
        made.screen.query_one("#found").focus_rows()
        await pilot.press("space", "ctrl+s")
        await settle(pilot)
        assert made.screen.query("#rm-yes")
        await pilot.click("#rm-yes")
        await settle(pilot)
        assert _changes(backend) == [
            ("models", "remove", "openrouter", "--expect-model", _FIRST, "--allow-last")
        ]


async def test_question_mark_opens_help_from_search_and_details():
    async with _picker() as (pilot, made, table, _):
        await pilot.press("slash", "q", "question_mark")
        assert made.screen.query("#keys-panel")
        await pilot.press("escape")
        assert table.query_one("#mt-search").value == "q"
        await pilot.press("escape", "enter", "question_mark")
        assert made.screen.query("#keys-panel")


async def test_help_names_picker_controls_and_back():
    async with _picker() as (pilot, made, _, __):
        await pilot.press("question_mark")
        shown = screen_text(made).lower()
        assert "tick models" in shown
        assert "save ticked" in shown
        assert "esc back · ? keys" in str(made.screen.query_one("#keys-foot").render())


@pytest.mark.parametrize("size", [(80, 24), (120, 34)])
async def test_details_show_the_complete_description(size):
    async with _picker(size) as (pilot, made, _, __):
        await pilot.press("enter")
        from tests.unit.nodes.node_onex_setup_effect.dplus_support import text_in

        values = made.screen.query("#md Horizontal Static")
        value = next(w for w in values if "hosted model available" in str(w.render()))
        assert "OpenRouter." in text_in(made, value)


async def test_details_use_the_picker_context_format():
    async with _picker() as (pilot, made, _, __):
        await pilot.press("enter")
        assert "1.0M" not in screen_text(made)
        assert "1M" in screen_text(made)


async def test_refused_key_is_named_in_row_and_details():
    made, _ = _app()

    async def selection():
        made._selection = ModelTuiSelection(
            entries=(
                model_entry(_FIRST, status="failed").model_copy(
                    update={"status_reason": "HTTP 401 Unauthorized"}
                ),
            )
        )
        return made._selection

    made.load_selection = selection
    async with made.run_test() as pilot:
        await _enter(pilot, made, "openrouter")
        await _wait_for_models(pilot)
        assert "Key refused" in screen_text(made)
        await pilot.press("enter")
        details = made.screen.query_one("#md")
        assert any("Key refused" in str(w.render()) for w in details.query("Static"))
        assert "Unauthorized" not in screen_text(made)


async def test_local_rail_names_address_before_and_after_test():
    made, backend = _app(last=True)
    backend._by_command[("models", "discover")] = json.dumps({"models": ["small"]})
    async with made.run_test() as pilot:
        await _enter(pilot, made, "local")
        assert "1 Address" in screen_text(made)
        made.screen.query_one("#ks-field").value = "http://192.0.2.10"
        await pilot.press("enter")
        await _wait_for_models(pilot)
        assert "1 Address ✓" in screen_text(made)
        assert sum(c[:2] == ("models", "discover") for c in backend.calls) == 1


@pytest.mark.parametrize("size", [(80, 24), (120, 34)])
async def test_empty_key_step_has_one_blank_row_before_buttons(size):
    made, _ = _app()
    async with made.run_test(size=size) as pilot:
        await _enter(pilot, made, "anthropic")
        field = made.screen.query_one("#ks-row")
        buttons = made.screen.query_one("#ks-buttons")
        assert buttons.region.y - field.region.bottom == 1


async def test_a_failed_replacement_removes_nothing():
    """AC52: the add saved nothing, so the model it was to replace stays."""
    made, backend = _app()
    failed = '{"provider": "local", "status": "failed", "model": "new", "reason": "x"}'
    backend._by_command[("models", "add")] = failed
    async with made.run_test() as pilot:
        await _enter(pilot, made, "local")
        # As a user saves: once the list has loaded. Saving earlier let the
        # list's late status line replace the warning under load (2026-12-05).
        await _wait_for_models(pilot)
        window = made.screen
        await window._save_changes((), ("new",), ("local-model",), False)
        await settle(pilot)
        assert [c[:2] for c in _changes(backend)] == [("models", "add")]
        assert made.screen is window
        assert "new did not pass its test" in " ".join(screen_text(made).split())
