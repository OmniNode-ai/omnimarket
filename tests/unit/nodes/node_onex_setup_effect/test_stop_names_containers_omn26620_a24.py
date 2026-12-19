# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Quitting Docker names the other containers it stops (OMN-26620 AC160).

The operator chose on 2026-12-15 "List them": the question before Docker quits names
the containers that are not the stack's own, in the onex CLI and the onex TUI.

Failure modes, listed before the change:
  names_missing         the question says only "every other container" when Docker can list them
  stack_listed          the stack's own containers are named as "other" containers
  none_running_vague    no other container runs, yet the question warns about them
  list_unreadable       Docker cannot list containers and the question is lost or raises
  long_list             forty containers make a question too long to read
  engine_bypassed       the list is read with docker directly, not through the engine node (AC171)
  tui_differs           the onex TUI stop window names nothing while the CLI does
"""

from __future__ import annotations

import pytest
from click.testing import CliRunner

from omnimarket.models.docker_engine import (
    EnumDockerEngineOperation,
    ModelDockerEngineRequest,
)
from omnimarket.nodes.node_docker_engine_effect.handlers import (
    handler_docker_engine as docker_engine,
)
from omnimarket.nodes.node_onex_setup_effect import cli_stack
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    command,
    offline,
    replies,
    screen_text,
    settle,
    start,
)

__all__ = ["offline", "pytestmark"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

PROJECT = "onex-self-hosted"
LISTING = "\n".join(
    [
        f"onex-self-hosted-postgres-1\t{PROJECT}",
        f"onex-self-hosted-redpanda-1\t{PROJECT}",
        "shop-web-1\tshop",
        "scratch-redis\t",
    ]
)


class Engine:
    """Answers the engine calls; records each argv."""

    def __init__(self, listing: tuple[int, str, str]) -> None:
        self.listing = listing
        self.calls: list[list[str]] = []

    def run(self, cmd: list[str], timeout: int = 30) -> tuple[int, str, str]:
        self.calls.append(list(cmd))
        if cmd[:2] == ["docker", "ps"]:
            return self.listing
        return 0, "", ""


@pytest.fixture
def mac(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setattr(cli_stack.sys, "platform", "darwin")
    monkeypatch.setenv("HOME", str(tmp_path))

    async def no_compose(cmd: list[str]) -> tuple[int, str, str]:
        pytest.fail(f"a declined quit ran compose: {cmd}")

    monkeypatch.setattr(cli_stack, "run_compose", no_compose)


def _cancel(monkeypatch: pytest.MonkeyPatch, engine: Engine) -> str:
    monkeypatch.setattr(docker_engine, "_run", engine.run)
    result = CliRunner().invoke(
        cli_stack.stack_group, ["stop", "--docker"], input="n\n"
    )
    assert not any(c[:3] == ["docker", "desktop", "stop"] for c in engine.calls)
    assert not any(c[:1] == ["osascript"] for c in engine.calls)
    return result.output


def test_the_list_goes_through_the_engine_node(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []
    monkeypatch.setattr(
        docker_engine,
        "_run",
        lambda cmd, **_: (seen.append(cmd), (0, "", ""))[1],
    )
    docker_engine.HandlerDockerEngine().handle(
        ModelDockerEngineRequest(
            operation=EnumDockerEngineOperation.RUNNING_CONTAINERS, timeout_s=5
        )
    )
    assert seen
    assert seen[0][:2] == ["docker", "ps"]
    assert any("com.docker.compose.project" in word for word in seen[0])


def test_stop_docker_names_the_other_containers(
    mac: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = _cancel(monkeypatch, Engine((0, "", LISTING)))
    assert "shop-web-1" in out
    assert "scratch-redis" in out
    assert "postgres" not in out
    assert "redpanda" not in out


def test_no_other_container_is_said_plainly(
    mac: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    only_ours = "\n".join(LISTING.splitlines()[:2])
    out = _cancel(monkeypatch, Engine((0, "", only_ours)))
    assert str(tui_design().words["stack_docker_quit_question_none"]) in out
    assert "every other container" not in out


def test_an_unreadable_list_keeps_the_general_warning(
    mac: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = _cancel(monkeypatch, Engine((1, "Cannot connect to the Docker daemon", "")))
    assert "every other container" in out
    assert "Cannot connect" not in out


def test_a_long_list_names_five_and_counts_the_rest(
    mac: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    many = "\n".join(f"app{n:02d}\tother" for n in range(12))
    out = _cancel(monkeypatch, Engine((0, "", many)))
    assert all(f"app{n:02d}" in out for n in range(5))
    assert "app05" not in out
    assert "7 more" in out


async def test_the_tui_stop_window_names_them_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_stack.sys, "platform", "darwin")
    monkeypatch.setattr(docker_engine, "_run", Engine((0, "", LISTING)).run)
    status = (
        '{"stack": [{"name": "postgres", "state": "running"},'
        ' {"name": "redpanda", "state": "running"}]}'
    )
    backend = Backend(by_command={**replies(), ("stack", "status"): status})
    made = app(backend)
    async with made.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "docker")
        await settle(pilot, 12)
        await pilot.press("s")
        await settle(pilot)
        text = screen_text(made)
    assert "shop-web-1" in text
    assert "scratch-redis" in text
