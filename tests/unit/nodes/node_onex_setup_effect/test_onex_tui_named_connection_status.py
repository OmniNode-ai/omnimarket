# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A named connection shown in the table must not disappear from the footer.

Observed on the installed 2c33a00833 candidate: /delegation shows one selected
Qwen model, but the footer says no model is set up. Failure modes: named-only
selection omitted; mixed legacy/named count differs; an unavailable connection
read is presented as an authoritative empty selection. Empty and legacy-first
selections are positive compatibility controls.
"""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_tui as tui
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.dplus_support import screen_lines, settle
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _root, _Runner

pytestmark = pytest.mark.unit


class _StoredModelsCli:
    def __init__(
        self,
        rows: list[dict[str, object]],
        connections: list[dict[str, object]],
        connection_exit: int,
        model_exit: int = 0,
        model_output: str | None = None,
        connection_output: str | None = None,
        delegation_output: str | None = None,
    ) -> None:
        self.delegation_output = delegation_output
        self.rows = rows
        self.connections = connections
        self.connection_exit = connection_exit
        self.model_exit = model_exit
        self.model_output = model_output
        self.connection_output = connection_output

    async def stream(self, args: tuple[str, ...], emit: Callable[[str], object]) -> int:
        if args == ("models", "list", "--json"):
            if self.model_output is not None:
                emit(self.model_output)
                return self.model_exit
            for row in self.rows:
                emit(json.dumps(row))
            return self.model_exit
        if args == ("models", "connections", "--json"):
            if self.connection_output is not None:
                emit(self.connection_output)
                return self.connection_exit
            emit(json.dumps({"status": "ready", "connections": self.connections}))
            return self.connection_exit
        assert args == tui_design().delegation.claude_check
        emit(
            self.delegation_output or json.dumps({"status": "off", "observations": []})
        )
        return 0


_LEGACY: dict[str, object] = {
    "provider": "local",
    "set_up": True,
    "models": ["legacy-model"],
    "local_models": [
        {
            "model": "legacy-model",
            "base_url": "http://legacy.test",
            "backend_id": "legacy-backend",
        }
    ],
    "tried_first": True,
    "first_model": "legacy-model",
    "first_url": "http://legacy.test",
}
_NAMED: dict[str, object] = {
    "connection_id": "named-server",
    "provider": "local",
    "url": "http://named.test",
    "models": ["named-model"],
}


@pytest.mark.parametrize(
    ("rows", "connections", "expected"),
    [([], [_NAMED], 1), ([_LEGACY], [_NAMED], 2), ([_LEGACY], [], 1), ([], [], 0)],
)
async def test_footer_counts_the_same_selected_models_as_the_table(
    monkeypatch: pytest.MonkeyPatch,
    rows: list[dict[str, object]],
    connections: list[dict[str, object]],
    expected: int,
) -> None:
    runner = _StoredModelsCli(rows, connections, 0)
    monkeypatch.setattr(tui, "HandlerOnexCommand", lambda: runner)
    status = await tui.load_status()
    assert status.models == expected
    if rows:
        assert status.model == "legacy-model"
        assert status.first_url == "http://legacy.test"
    else:
        assert status.model is None


@pytest.mark.parametrize(
    ("model_exit", "connection_exit", "command"),
    [(1, 0, "models list"), (0, 1, "connections")],
)
async def test_an_unavailable_model_read_cannot_claim_no_models(
    monkeypatch: pytest.MonkeyPatch,
    model_exit: int,
    connection_exit: int,
    command: str,
) -> None:
    runner = _StoredModelsCli([], [], connection_exit, model_exit)
    monkeypatch.setattr(tui, "HandlerOnexCommand", lambda: runner)
    with pytest.raises(RuntimeError, match=command):
        await tui.load_status()


@pytest.mark.parametrize(
    ("model_output", "connection_output", "command"),
    [
        ("not-json", None, "models list"),
        ('{"unrelated":true}', None, "models list"),
        (None, '{"status":"ready","connections":[{}]}', "connections"),
        (None, '{"status":"ready","connections":{}}', "connections"),
        (None, '{"status":"failed"}', "connections"),
    ],
)
async def test_malformed_success_output_cannot_claim_an_empty_selection(
    monkeypatch: pytest.MonkeyPatch,
    model_output: str | None,
    connection_output: str | None,
    command: str,
) -> None:
    runner = _StoredModelsCli(
        [], [], 0, model_output=model_output, connection_output=connection_output
    )
    monkeypatch.setattr(tui, "HandlerOnexCommand", lambda: runner)
    with pytest.raises(RuntimeError, match=command):
        await tui.load_status()


@pytest.mark.parametrize("mixed", [False, True], ids=["only-failed", "mixed"])
async def test_home_skips_failed_first_and_counts_only_ready_models(
    monkeypatch: pytest.MonkeyPatch, mixed: bool
) -> None:
    """A one-minute-old failure is neither ready nor first, even beside a namesake."""
    model = "Qwen3.8-27B"
    url = "http://192.0.2.10:8000"
    stamp = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    proof = {
        "provider": "local",
        "model": model,
        "status": "failed",
        "tested_at": stamp,
        "endpoint": url + "/v1/chat/completions",
    }
    row = {
        "provider": "local",
        "set_up": True,
        "tried_first": True,
        "first_model": model,
        "first_url": url,
        "models": [model],
        "local_models": [
            {
                "base_url": url,
                "model": model,
                "backend_id": "local-url",
                "last_test": proof,
            }
        ],
    }
    connected = {**_NAMED, "models": [model, "new-model"]}
    passed = {
        **proof,
        "status": "passed",
        "endpoint": "http://named.test/v1/chat/completions",
    }
    runner = _StoredModelsCli(
        [row],
        [],
        0,
        connection_output=json.dumps(
            {
                "status": "ready",
                "connections": [connected] if mixed else [],
                "tests": [passed] if mixed else [],
            }
        ),
    )
    monkeypatch.setattr(tui, "HandlerOnexCommand", lambda: runner)
    app = tui.OnexTui(root=_root, runner=_Runner([]), load_status=tui.load_status)
    # Amended 2026-12-24 (OMN-26620 AC217): from 80x24 the big logo stands there, so one line less.
    async with app.run_test(size=(80, 23)) as pilot:
        await settle(pilot)
        lines = screen_lines(app)
        assert ("1 model ready" if mixed else "0 models ready") in "\n".join(lines)
        assert "is tried first" not in "\n".join(lines)
        assert "first" not in lines[-1]
        assert ("2 models" if mixed else "No models can run") in lines[-1]
    cached = tui.StatusStore.load()
    assert cached.model is None
    assert ("1 model ready" if mixed else "0 models ready") in tui.summary_renderable(
        cached
    ).plain


@pytest.mark.parametrize("status", ["off", "on", "unknown"])
# Amended 2026-12-24 (OMN-26620 AC217): from 80x24 the big logo stands there, so one line less.
@pytest.mark.parametrize("size", [(80, 23), (120, 34)])
async def test_home_names_missing_claude_after_the_read(
    monkeypatch: pytest.MonkeyPatch, size: tuple[int, int], status: str
) -> None:
    """A completed CLI read with Claude absent must replace Reading in both views."""
    runner = _StoredModelsCli(
        [],
        [],
        0,
        delegation_output=json.dumps(
            {
                "status": status,
                "plugin": "off",
                "claude_code": "not_installed",
                "skill": "unknown",
                "observations": [],
            }
        ),
    )
    monkeypatch.setattr(tui, "HandlerOnexCommand", lambda: runner)
    app = tui.OnexTui(root=_root, runner=_Runner([]), load_status=tui.load_status)
    async with app.run_test(size=size) as pilot:
        await settle(pilot)
        lines = screen_lines(app)
        assert "Claude Code is not installed" in lines[-1]
        if size[0] == 80:
            assert any("Claude Code is not installed" in line for line in lines[:-1])
            assert "Delegation off" not in "\n".join(lines)
