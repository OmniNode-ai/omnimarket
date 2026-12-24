# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Delegation review: the operator needs a usable model before enabling the hook.

Regressions include stale or incomplete selections, removing the wrong connection,
losing measured task outcomes, and a keyboard hint that changes the hook.
The two target sizes must also preserve model names and shared panel spacing.
"""

import json
import sqlite3
from datetime import UTC, datetime

import pytest

from omnimarket.nodes.node_model_setup_effect.models.model_endpoint_connection import (
    ModelEndpointConnection,
)
from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui
from omnimarket.nodes.node_onex_setup_effect.cli_usage import _recent, _today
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
    text_in,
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


def _history(tmp_path):
    path = tmp_path / "events.db"
    with sqlite3.connect(path) as db:
        db.execute(
            "create table delegation_events(created_at,prompt_text,response_text,model_name,terminal_failure_cause,modelled_savings_usd,savings_measurement,cost_usd,delegated_by)"
        )
        db.executemany(
            "insert into delegation_events values ('2026-12-04', ?, '', 'local', ?, 0.4, 'measured', ?, ?)",
            [
                ("paid", None, 0.08, None),
                ("free", None, 0, None),
                ("missing", None, None, None),
                ("handoff", "returned_to_caller", None, "claude-code"),
                ("other", "returned_to_caller", None, "another-client"),
            ],
        )
    return usage().model_copy(update={"recent": _recent(path)})


async def _task_words(pilot, made, index):
    rows = made.screen.query_one("#recent")
    rows.focus()
    rows.highlighted = index
    await settle(pilot)
    return text_in(made, rows)


async def test_cost_is_measured_and_zero_is_distinct(tmp_path):
    shown = _history(tmp_path)
    made = app(reading=lambda: shown)
    async with made.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        words = await _task_words(pilot, made, 0)
        assert any("paid" in line and "$0.08" in line for line in words.splitlines())
        assert any("free" in line and "$0.00" in line for line in words.splitlines())
        assert any("missing" in line and "$" not in line for line in words.splitlines())


@pytest.mark.parametrize("size", [(80, 24), (120, 34)])
async def test_claude_handoff_uses_recorded_caller(tmp_path, size):
    shown = _history(tmp_path)
    made = app(reading=lambda: shown)
    async with made.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        words = await _task_words(pilot, made, 3)
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 7): ↩ has a colour-emoji form; the hand-back mark is now ←.
        assert any(
            "handoff" in line and "← Claude" in line for line in words.splitlines()
        )
        assert all(
            "Claude" not in line for line in words.splitlines() if "other" in line
        )


def test_today_counts_only_returns_to_claude(tmp_path):
    _history(tmp_path)
    # One handoff to Claude and one return to a different, identified client.
    # Amended 2026-12-06 (OMN-26620 Amendment 23, item 31): "today" starts at the
    # person's local midnight, and a task that failed and did not go back to
    # Claude is counted as failed: the third number.
    # Amended 2026-12-23 (OMN-26620 AC188): the fourth number is how many of the
    # handoffs no model was asked; none here.
    assert _today(tmp_path / "events.db", datetime(2026, 12, 4, tzinfo=UTC)) == (
        3,
        1,
        1,
        0,
    )


async def test_namespaced_first_model_can_be_distinguished():
    shown = usage().model_copy(update={"order": ("team-b/instruct", "team-a/instruct")})
    made = app(reading=lambda: shown)
    async with made.run_test() as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        assert "team-b/instruct" in screen_text(made)


async def test_open_task_enter_never_changes_hook():
    store = _Store([model_entry("a")], enabled=True)
    made = store.make_app()
    async with made.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        await pilot.press("enter")
        await settle(pilot)
        assert store.writes() == []
        assert made.screen.TAB == "resume"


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


@pytest.mark.parametrize("size", [(80, 24), (120, 34)])
async def test_whole_model_name_fits_short_task(size):
    name = "DeepSeek-R1-Distill-Qwen-32B"
    shown = usage()
    shown = shown.model_copy(
        update={
            "recent": (
                shown.recent[0].model_copy(
                    update={"title": "Hi", "model": "deepseek-ai/" + name}
                ),
            )
        }
    )
    made = app(reading=lambda: shown)
    async with made.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        assert name in screen_text(made)


async def test_panel_gaps_and_padding_follow_shared_design(monkeypatch):
    design = tui_design()
    spacing = design.spacing.model_copy(update={"panel_horizontal": 3, "column_gap": 2})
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
        assert made.screen.query_one("#today-panel").region.x - panel.region.right == 2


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


def test_legacy_handoff_with_no_caller_matches_today(tmp_path):
    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as db:
        db.execute(
            "create table delegation_events(created_at,prompt_text,response_text,model_name,terminal_failure_cause,modelled_savings_usd,savings_measurement)"
        )
        db.execute(
            "insert into delegation_events values ('2026-12-04','legacy task','','m','returned_to_caller',0,'measured')"
        )
    assert _recent(path)[0].returned_to_claude
    # Amended 2026-12-06 (OMN-26620 Amendment 23, item 31): the day starts at a
    # local midnight (here UTC) and the count has a third number, the failures.
    # Amended 2026-12-23 (OMN-26620 AC188): and a fourth, the never-sent ones.
    assert _today(path, datetime(2026, 12, 4, tzinfo=UTC)) == (0, 1, 0, 0)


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
