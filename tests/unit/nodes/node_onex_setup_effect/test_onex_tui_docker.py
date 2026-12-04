"""The /docker tab (OMN-26689): listed from tui_design.yaml, one plain sentence
when Docker is missing or stopped, Start runs the setup command the design names."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from textual.pilot import Pilot

from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _app,
    _Runner,
    _type,
)

pytestmark = pytest.mark.unit

_SIZES = [(80, 24), (140, 40)]


@pytest.mark.parametrize("size", _SIZES)
async def test_docker_is_in_the_palette_and_the_tab_bar_from_the_design(
    size: tuple[int, int],
) -> None:
    """AC1: the design's data lists it; no code does."""
    design = tui_design()
    app = _app(_Runner([]))
    async with app.run_test(size=size) as pilot:
        await pilot.press("slash")
        shown = [
            next(word for word in str(o.prompt).split() if word.startswith("/"))
            for o in app.query_one("#palette").options
        ]
        assert "/docker" in shown
    app = _app(_Runner([]))
    async with app.run_test(size=size) as pilot:
        await _type(pilot, "/docker")
        await pilot.press("enter")
        for _ in range(8):
            await pilot.pause()
        labels = [spec.label.strip() for spec in design.tabs]
        assert "Docker" in labels
        # Tabs on top (operator 2026-12-04).
        assert app.screen.query_one("#tab-docker") is not None


@pytest.mark.parametrize(
    ("stderr", "cause"),
    [
        ("docker: command not found", "Docker isn't running."),
        (
            "Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?",
            "Docker isn't running.",
        ),
    ],
)
async def test_start_names_the_cause_without_raw_error_text(
    stderr: str, cause: str
) -> None:
    """AC2. AC78 gives both unavailable states the same plain fix."""

    # AC78 reads the stack before start; Docker can disappear between the two.
    class FailsDuringStart(_Runner):
        async def capture(self, argv, stdin=None):
            if argv[:2] == ("stack", "status"):
                self.calls.append(argv)
                return 0, '{"stack":[]}', ""
            return await super().capture(argv, stdin)

    runner = FailsDuringStart([], code=1, errors=stderr)
    app = _app(runner)
    async with app.run_test(size=(120, 40)) as pilot:
        await _type(pilot, "/docker")
        await pilot.press("enter")
        for _ in range(8):
            await pilot.pause()
        await pilot.press("s")
        for _ in range(8):
            await pilot.pause()
        note = str(app.screen.query_one("#xnote").render())
        assert cause in note
        assert stderr not in note
        assert "\n" not in note.strip()
        assert runner.calls


_STACK = (
    Path(__file__).resolve().parents[4]
    / "src/omnimarket/nodes/node_onex_setup_effect/stack"
)


async def test_start_runs_setup_with_the_shipped_files_and_none_typed() -> None:
    """AC3: the exact argv the runner received."""
    # AC78 starts only after reading a stopped stack.
    runner = _Runner([], code=0, by_command={("stack", "status"): '{"stack": []}'})
    app = _app(runner)
    async with app.run_test(size=(120, 40)) as pilot:
        await _type(pilot, "/docker")
        await pilot.press("enter")
        for _ in range(8):
            await pilot.pause()
        await pilot.press("s")
        for _ in range(8):
            await pilot.pause()
    assert (
        "setup",
        "--path",
        "docker",
        "--no-interactive",
        "--compose-file",
        str(_STACK / "compose.yaml"),
        "--topology-file",
        str(_STACK / "topology.yaml"),
    ) in runner.calls


def test_the_shipped_topology_is_valid_and_selects_a_local_service() -> None:
    from omnibase_core.models.core.model_deployment_topology import (
        ModelDeploymentTopology,
    )

    topology = ModelDeploymentTopology.model_validate(
        yaml.safe_load((_STACK / "topology.yaml").read_text())
    )
    compose = yaml.safe_load((_STACK / "compose.yaml").read_text())
    local = topology.local_services()
    assert local
    for service in local.values():
        assert service.local is not None
        assert service.local.compose_service in compose["services"]


def test_every_published_port_in_the_shipped_compose_binds_loopback() -> None:
    """AC5."""
    compose = yaml.safe_load((_STACK / "compose.yaml").read_text())
    published = [
        port
        for service in compose["services"].values()
        for port in service.get("ports", [])
    ]
    assert published
    for port in published:
        assert str(port).startswith("127.0.0.1:"), port


_ROWS = (
    '{"stack": [{"name": "postgres", "state": "running"},'
    ' {"name": "redpanda", "state": "starting"},'
    ' {"name": "worker", "state": "exited"}]}'
)


async def _open_docker[T](app: OnexTui, pilot: Pilot[T]) -> None:
    await _type(pilot, "/docker")
    await pilot.press("enter")
    for _ in range(8):
        await pilot.pause()


async def test_tab_shows_each_services_state_and_refreshes_after_start_and_stop() -> (
    None
):
    """AC4: fixture status rows for running, starting and exited services."""
    status = ("stack", "status")
    runner = _Runner([], code=0, by_command={status: _ROWS})
    app = _app(runner)
    async with app.run_test(size=(120, 40)) as pilot:
        await _open_docker(app, pilot)
        # AC78 uses plain service names and s stops an already running stack.
        shown = str(app.screen.query_one("#docker-services").render())
        for row in (
            "Database  ● Ready",
            "Event bus  ○ Not tested",
            "Worker  ○ Stopped",
        ):
            name, state = row.split("  ", 1)
            assert any(name in line and state in line for line in shown.splitlines())
        reads = sum(1 for call in runner.calls if call[:2] == status)
        assert reads >= 1
        # amendment 16 AC63: x no longer stops; s stops a running stack and
        # starts a stopped one.
        await pilot.press("x")
        for _ in range(8):
            await pilot.pause()
        assert ("stack", "stop") not in runner.calls
        await pilot.press("s")
        for _ in range(8):
            await pilot.pause()
        assert ("stack", "stop") in runner.calls
        after_stop = sum(1 for call in runner.calls if call[:2] == status)
        assert after_stop > reads
        # s reads the stack again first (AC78), so a stopped one is started.
        runner._by_command[status] = '{"stack": []}'
        await pilot.press("s")
        for _ in range(8):
            await pilot.pause()
        assert any(call[:1] == ("setup",) for call in runner.calls)
        assert sum(1 for call in runner.calls if call[:2] == status) > after_stop
