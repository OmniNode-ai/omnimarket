# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 29, AC185: Models and Providers show a Local Provider's test
only for the model and the server it was run on.

Found 2026-12-23, checking the pages against AC182: they read the record that
``onex models list`` reads, by the model's name alone. The rows and the record
here are the ones the real commands write; only the model servers are stand-ins.

Failure modes:
  P1  a model reads Ready from a test its name passed on another server.
  P2  Last test, on Models, is another server's.
  P3  Last test, on Providers, is a removed model's.
  P4  a throttled try on one server moves another's Last test.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path

import pytest
from textual.widgets import DataTable

from omnimarket.inference.local_byok_credential_adapter import local_model_tests_path
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_usage import _tests as read_tests
from tests.unit.cli.test_local_failed_skip_omn26620 import (
    _A,
    _B,
    _endpoint,
    _models,
    _rows,
    _test_local,
    _two_models,
    state,
)
from tests.unit.cli.test_model_setup_local_url_omn21162 import server
from tests.unit.cli.test_stale_local_test_omn26620_a29 import (
    _PinnedOnItsServer,
    other_server,
    pinned,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    command,
    no_usage,
    offline,
    settle,
    start,
)

__all__ = ["offline", "other_server", "pinned", "pytestmark", "server", "state"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_FIRST, _SECOND = "local:local-url", "local:local-url-2"


def _record(state: Path) -> Path:
    return local_model_tests_path(state / "delegation.sqlite")


def _stamp(state: Path, clocks: dict[str, str]) -> None:
    """Say when each test ran; the rest of the record stays as onex wrote it."""
    data = json.loads(_record(state).read_text("utf-8"))
    for key, clock in clocks.items():
        hour, minute = map(int, clock.split(":"))
        when = datetime.now().astimezone().replace(hour=hour, minute=minute)
        data[key]["tested_at"] = when.isoformat()
    _record(state).write_text(json.dumps(data), encoding="utf-8")


def _said(state: Path, page: str, row: str) -> str:
    """The Details of ``page`` for the row whose key ends with ``row``."""
    rows = _rows()
    tested_at, tests = read_tests(_record(state))
    usage = no_usage().model_copy(update={"tested_at": tested_at, "tests": tests})

    async def look() -> str:
        the_app = app(
            chosen=lambda: cli_tui.selected_models(rows, [], cli_tui._default_index()),
            reading=lambda: usage,
        )
        async with the_app.run_test(size=(140, 40)) as pilot:
            await start(pilot)
            await command(pilot, page)
            await settle(pilot, 12)
            grid = the_app.screen.query(DataTable).first()
            keys = [str(key.value) for key in grid.rows]
            grid.focus()
            grid.move_cursor(row=next(i for i, k in enumerate(keys) if k.endswith(row)))
            await settle(pilot, 12)
            panel = "#model-text" if page == "model" else "#details"
            return " ".join(str(the_app.screen.query_one(panel).render()).split())

    return asyncio.run(look())


def _add(model: str, *servers: str) -> None:
    for url in servers:
        added = _models("add", "local", "--url", url, "--model", model)
        assert added.exit_code == 0, added.output


@pytest.mark.parametrize("failing", [(), ("local-url",)], ids=["passed", "failed"])
def test_ac185_another_servers_test_is_not_this_models(
    server: str,
    other_server: str,
    pinned: _PinnedOnItsServer,
    state: Path,
    failing: tuple[str, ...],
) -> None:
    """P1, P2: the same model and backend id on another server, as an edited
    settings file has it."""
    _add(_A, server)
    _test_local(pinned, *failing)
    before = _said(state, "model", server)
    assert ("Not working" if failing else "Ready") in before, before
    assert "Last test today" in before, before
    settings = state / "bifrost_overrides.yaml"
    moved = settings.read_text("utf-8").replace(
        _endpoint(server), _endpoint(other_server)
    )
    settings.write_text(moved, encoding="utf-8")
    said = _said(state, "model", other_server)
    assert "Last test Not tested" in said, said
    assert "Ready" not in said, said
    assert "Not working" not in said, said


def test_ac185_a_model_two_servers_run_has_each_servers_time(
    server: str, other_server: str, pinned: _PinnedOnItsServer, state: Path
) -> None:
    """P2."""
    _add(_A, server, other_server)
    _stamp(state, {"local": "09:12", _FIRST: "09:12", _SECOND: "15:40"})
    first, second = (_said(state, "model", url) for url in (server, other_server))
    assert "Last test today 15:40" in second, second
    assert "Last test today 09:12" in first, first


def test_ac185_a_removed_models_time_is_not_the_providers(
    server: str, pinned: _PinnedOnItsServer, state: Path
) -> None:
    """P3."""
    _two_models(server)
    _stamp(state, {"local": "09:12", _FIRST: "09:12", _SECOND: "15:40"})
    before = _said(state, "config", "local")
    assert "Last test today 15:40" in before, before
    removed = _models("remove", "local", "--model", _B)
    assert removed.exit_code == 0, removed.output
    said = _said(state, "config", "local")
    assert "Last test today 09:12" in said, said


def test_ac185_a_throttled_try_moves_only_its_own_servers_time(
    server: str, other_server: str, pinned: _PinnedOnItsServer, state: Path
) -> None:
    """P4."""
    _add(_A, server, other_server)
    pinned.throttled = {"local-url-2"}
    _test_local(pinned)
    clocks = {"local": "09:12", _FIRST: "09:12", _SECOND: "09:00"}
    _stamp(state, clocks | {f"tried:{_SECOND}": "15:40"})
    first, second = (_said(state, "model", url) for url in (server, other_server))
    assert "Last test today 15:40" in second, second
    assert "Last test today 09:12" in first, first
