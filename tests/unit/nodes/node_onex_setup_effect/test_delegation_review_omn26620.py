# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Delegation review: the operator needs a usable model before enabling the hook.

Regressions include stale or incomplete selections, removing the wrong connection,
and a keyboard hint that changes the hook.
The two target sizes must also preserve model names and shared panel spacing.
"""

import json

import pytest

from omnimarket.nodes.node_model_setup_effect.models.model_endpoint_connection import (
    ModelEndpointConnection,
)
from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui
from omnimarket.nodes.node_onex_setup_effect.model_readiness import models_that_can_run
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    command,
    model_entry,
    offline,
    screen_text,
    settle,
    start,
    usage,
)
from tests.unit.nodes.node_onex_setup_effect.test_delegation_guard_omn26620 import (
    _ask,
    _Store,
)

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]


def _models(backend):
    made = app(backend)
    made.load_selection = OnexTui.load_selection.__get__(made)
    return made


def _connection():
    return ModelEndpointConnection(
        connection_id="review",
        provider="local",
        url="http://192.0.2.10",
        models=("solo",),
    )


class _SavedConnections(Backend):
    async def capture(self, argv, stdin=None):
        result = await super().capture(argv, stdin)
        if argv[:2] == ("models", "remove-connection") and not result[0]:
            key = ("models", "connections")
            saved = json.loads(self._by_command[key])
            saved["connections"] = [
                item
                for item in saved["connections"]
                if item["connection_id"] != argv[2]
            ]
            self._by_command[key] = json.dumps(saved)
        return result


def _reads(rows=(), connections=(), tests=()):
    return _SavedConnections(
        by_command={
            ("models", "list"): "\n".join(json.dumps(r) for r in rows),
            ("models", "connections"): json.dumps(
                {
                    "status": "ready",
                    "connections": list(connections),
                    "tests": list(tests),
                }
            ),
        }
    )


async def test_refused_key_blocks_untested_sibling():
    rows = [
        {
            "provider": "openrouter",
            "set_up": True,
            "models": ["a", "b"],
            "last_test": {
                "model": "a",
                "status": "failed",
                "reason": "HTTP 401 Unauthorized",
            },
        }
    ]
    entries = (await _models(_reads(rows)).load_selection()).entries
    assert len(entries) == 2
    assert not models_that_can_run(entries)


async def test_failed_named_proof_is_scoped_to_backend():
    connection = _connection()
    second = connection.model_copy(update={"connection_id": "second"})
    proof = {
        "model": "solo",
        "provider": "local",
        "backend_id": connection.backend_id("solo"),
        "status": "failed",
        "reason": "connection refused",
    }
    entries = (
        await _models(
            _reads(
                connections=[connection.model_dump(), second.model_dump()],
                tests=[proof],
            )
        ).load_selection()
    ).entries
    assert [e.status for e in entries] == ["failed", "untested"]


async def test_enable_rereads_models():
    store = _Store([model_entry("a")])
    made = store.make_app()
    async with made.run_test() as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        store.entries = ()
        await pilot.press("space")
        await settle(pilot)
        assert not store.enabled


async def test_concurrent_removal_rechecks_remaining_models():
    a = model_entry("a")
    failed = model_entry("failed", status="failed")
    store = _Store(
        [a, failed, model_entry("b", provider="local", status="untested")], enabled=True
    )
    made = store.make_app()
    async with made.run_test() as pilot:
        await _ask(pilot, made, "model")
        store.entries = (a, failed)
        # The Models window asks first (AC75); the read behind its yes finds
        # this is now the last model that can run, so AC87 asks too.
        await pilot.click("#rm-yes")
        await settle(pilot)
        assert store.writes() == []
        assert "delegation turns off" in str(
            made.screen.query_one("#rm-question").render()
        )
        await pilot.click("#rm-yes")
        await settle(pilot)
        assert store.entries == (failed,)
        assert not store.enabled


async def test_unreadable_removal_check_preserves_hook():
    store = _Store([model_entry("a")], enabled=True)
    made = store.make_app()
    async with made.run_test() as pilot:
        await _ask(pilot, made, "config")
        store.fail = (("models", "list"),)
        made.load_selection = OnexTui.load_selection.__get__(made)
        await pilot.click("#rm-yes")
        await settle(pilot)
        assert ("models", "remove") in store.writes()
        assert store.enabled
        assert ("delegation", "off") not in store.writes()


async def test_named_connection_removal_targets_owner():
    connection = _connection()
    backend = _reads(connections=[connection.model_dump()])
    made = _models(backend)
    async with made.run_test() as pilot:
        await _ask(pilot, made, "model")
        await pilot.click("#rm-yes")
        await settle(pilot)
        assert any(
            call[:3] == ("models", "remove-connection", "review") and "--yes" in call
            for call in backend.calls
        )
        assert not any(call[:2] == ("models", "remove") for call in backend.calls)
        assert ("delegation", "off", "--json") in backend.calls


async def test_namespaced_first_model_can_be_distinguished():
    shown = usage().model_copy(update={"order": ("team-b/instruct", "team-a/instruct")})
    made = app(reading=lambda: shown)
    async with made.run_test() as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        assert "team-b/instruct" in screen_text(made)


async def test_models_link_opens_from_keyboard():
    made = app()
    async with made.run_test() as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        button = made.screen.query_one("#deleg-models")
        assert button in made.screen.focus_chain
        await pilot.press("right")
        assert made.focused is button
        await pilot.press("enter")
        await settle(pilot)
        assert made.screen.TAB == "model"


def test_claude_loading_uses_plain_words():
    assert "check" not in tui_design().words["claude_checking"].lower()


async def test_panel_padding_follows_the_shared_design(monkeypatch):
    design = tui_design()
    spacing = design.spacing.model_copy(update={"panel_horizontal": 3})
    monkeypatch.setattr(
        "omnimarket.nodes.node_onex_setup_effect.cli_tui.tui_design",
        lambda: design.model_copy(update={"spacing": spacing}),
    )
    made = app()
    async with made.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        panel = made.screen.query_one("#claude-panel")
        assert panel.styles.padding.left == 3


async def test_older_named_proof_without_backend_id():
    connection = _connection()
    proof = {"provider": "local", "model": "solo", "status": "failed"}
    selection = await _models(
        _reads(connections=[connection.model_dump()], tests=[proof])
    ).load_selection()
    assert not models_that_can_run(selection.entries)


async def test_named_provider_removal_uses_connection_store():
    connection = _connection()
    backend = _reads(connections=[connection.model_dump()])
    made = _models(backend)
    async with made.run_test() as pilot:
        await start(pilot)
        await command(pilot, "config")
        await pilot.press("x")
        await settle(pilot)
        await pilot.click("#rm-yes")
        await settle(pilot)
        assert any(
            connection[:3] == ("models", "remove-connection", "review")
            for connection in backend.calls
        )
        assert not any(
            connection[:2] == ("models", "remove") for connection in backend.calls
        )


def test_named_model_removal_preserves_failed_sibling(tmp_path, monkeypatch):
    from click.testing import CliRunner

    from omnimarket.inference.local_byok_credential_adapter import (
        local_model_tests_path,
    )
    from omnimarket.nodes.node_model_setup_effect import cli_connections
    from omnimarket.nodes.node_model_setup_effect.connection_storage import (
        register_named_connection,
    )
    from omnimarket.nodes.node_model_setup_effect.handlers.handler_endpoint_connections import (
        HandlerEndpointConnections,
    )
    from omnimarket.nodes.node_model_setup_effect.models.model_endpoint_connection import (
        ModelEndpointConnectionRequest,
    )

    database = tmp_path / "saved.sqlite"
    connection = _connection().model_copy(update={"models": ("solo", "failed")})
    register_named_connection(
        connection.connection_id,
        connection.provider,
        connection.url,
        connection.models,
        None,
        db_path=database,
    )
    handler = HandlerEndpointConnections(db_path=database)
    monkeypatch.setattr(cli_connections, "HandlerEndpointConnections", lambda: handler)
    proofs = [
        {
            "provider": "local",
            "status": status,
            "model": model,
            "backend_id": connection.backend_id(model),
            "tested_at": "2026-12-04T09:00:00Z",
        }
        for model, status in (("solo", "passed"), ("failed", "failed"))
    ]
    local_model_tests_path(database).write_text(
        json.dumps({"connection:review": proofs})
    )
    result = CliRunner().invoke(
        cli_connections.remove_connection_command,
        ["review", "--model", "solo", "--yes", "--json"],
    )
    assert result.exit_code == 0
    saved = handler.handle(ModelEndpointConnectionRequest(operation="list"))
    assert saved.connections[0].models == ("failed",)
    assert [(t.model, t.status) for t in saved.tests] == [("failed", "failed")]
