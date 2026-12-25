# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A Docker page that uses its room (operator 2026-12-05: "improve docker page too").

The AC78 layout stays: two panels to the key line. What they hold changes.

Failure modes, each with a case below:
  K1  a service row says only its name and state, not what it keeps.
  K2  "Needs Docker running." never says whether Docker is running, so a
      stopped stack and a stopped Docker read alike until s is pressed.
  K3  the stack panel is empty below its services; the last start's output
      is two keys away.
"""

from __future__ import annotations

import json

import pytest

from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    command,
    offline,
    panels,
    replies,
    settle,
    start,
    text_in,
)

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_STACK = {
    "stack": [
        {"name": "postgres", "state": "running"},
        {"name": "redpanda", "state": "exited"},
    ]
}


def _flat(words: str) -> str:
    return " ".join(words.replace("│", " ").split())


async def _docker(status: dict[str, object], log: str = "", size=(180, 46)):
    backend = Backend(by_command={**replies(), ("stack", "status"): json.dumps(status)})
    made = app(backend)
    made.docker_log = log
    return made, size


async def _open(pilot) -> None:
    await start(pilot)
    await command(pilot, "docker")
    await settle(pilot, 12)


@pytest.mark.parametrize("size", [(180, 46), (100, 30)])
async def test_each_service_says_what_it_is(size) -> None:
    """K1."""
    made, size = await _docker(_STACK, size=size)
    async with made.run_test(size=size) as pilot:
        await _open(pilot)
        rows = text_in(made, panels(made)["Self-hosted stack"]).splitlines()
    database = next(row for row in rows if "Database" in row)
    # Amended 2026-12-24 (OMN-26620 AC223): the services as the page names them; the history is not kept there.
    messages = next(row for row in rows if "Message server" in row)
    assert "PostgreSQL" in database, rows
    assert "Redpanda" in messages, rows


async def test_the_page_says_docker_is_running() -> None:
    """K2: the stack was read, so Docker answered."""
    made, size = await _docker(_STACK)
    async with made.run_test(size=size) as pilot:
        await _open(pilot)
        about = _flat(text_in(made, panels(made)["What it is"]))
    assert "Docker is running" in about, about


async def test_the_page_says_docker_is_not_running() -> None:
    """K2, the control: Docker did not answer."""
    made, size = await _docker({"problem": "unavailable"})
    async with made.run_test(size=size) as pilot:
        await _open(pilot)
        about = _flat(text_in(made, panels(made)["What it is"]))
    assert "Docker is running" not in about, about
    assert "Docker isn't running" in about, about


async def test_the_stack_panel_shows_the_last_start() -> None:
    """K3."""
    log = "Pulling postgres\nNetwork onex Created\nContainer onex-postgres Started"
    made, size = await _docker(_STACK, log=log)
    async with made.run_test(size=size) as pilot:
        await _open(pilot)
        stack = _flat(text_in(made, panels(made)["Self-hosted stack"]))
    assert "Last start" in stack, stack
    # Amended 2026-12-06 (OMN-26620, screen review R1-17)
    assert "Database started" in stack, stack


async def test_no_start_yet_is_said() -> None:
    """K3, the control."""
    made, size = await _docker(_STACK)
    async with made.run_test(size=size) as pilot:
        await _open(pilot)
        stack = _flat(text_in(made, panels(made)["Self-hosted stack"]))
        last = made.screen.query_one("#docker-last").render()
    assert "Last start" in stack, stack
    assert "None yet in this session." in stack, stack
    # Only the heading is bold; the line under it is quiet.
    body = last.plain.index("None yet")
    covering = [span for span in last.spans if span.end > body]
    assert covering, last.spans
    assert not any(
        getattr(span.style, "bold", False) or "bold" in str(span.style)
        for span in covering
    ), covering
