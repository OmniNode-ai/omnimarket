"""The /docker tab (OMN-26689): listed from tui_design.yaml, one plain sentence
when Docker is missing or stopped, Start runs the setup command the design names."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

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
        assert app.screen.query_one("#tab-docker") is not None


@pytest.mark.parametrize(
    ("stderr", "cause"),
    [
        ("docker: command not found", "not installed"),
        (
            "Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?",
            "not running",
        ),
    ],
)
async def test_start_names_the_cause_without_raw_error_text(
    stderr: str, cause: str
) -> None:
    """AC2."""
    runner = _Runner([], code=1, errors=stderr)
    app = _app(runner)
    async with app.run_test(size=(120, 40)) as pilot:
        await _type(pilot, "/docker")
        await pilot.press("enter")
        for _ in range(8):
            await pilot.pause()
        app.screen.query_one("#xstart").press()
        for _ in range(8):
            await pilot.pause()
        note = str(app.screen.query_one("#xnote").render())
        assert cause in note
        assert stderr not in note
        assert "\n" not in note.strip()
        assert runner.calls


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        ("docker_missing", "not installed"),
        ("daemon_down", "not running"),
        ("compose_missing", "Compose"),
        ("compose_config_failed", "Compose"),
        ("compose_ps_failed", "Compose"),
    ],
)
async def test_start_names_causes_returned_by_setup_handlers(
    failure: str,
    expected: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tab translates the actual setup handlers' cause and hides their output."""
    from omnimarket.nodes.node_onex_setup_effect.handlers import (
        handler_setup_local_stack,
    )
    from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_command import (
        HandlerSetupCommand,
    )
    from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_local_stack import (
        HandlerSetupLocalStack,
    )
    from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_stack_requirements import (
        HandlerSetupStackRequirements,
    )
    from omnimarket.nodes.node_onex_setup_effect.models.model_setup_command_result import (
        ModelSetupCommandResult,
    )
    from omnimarket.nodes.node_onex_setup_effect.models.model_setup_local_stack import (
        ModelSetupLocalStackSelection,
    )
    from omnimarket.nodes.node_onex_setup_effect.models.model_setup_plan import (
        ModelSetupPlan,
    )

    plan = ModelSetupPlan(
        workspace=tmp_path,
        components=("delegation", "local-stack", "docker"),
        local_stack=ModelSetupLocalStackSelection(
            compose_file=_STACK / "compose.yaml",
            topology_file=_STACK / "topology.yaml",
        ),
    )
    if failure == "docker_missing":
        monkeypatch.setattr(
            handler_setup_local_stack,
            "shutil",
            SimpleNamespace(which=lambda _name: None),
        )
        observation = HandlerSetupLocalStack(onex_home=tmp_path / "onex").observe(plan)
    else:

        async def engine_capacity() -> tuple[float, int]:
            if failure == "daemon_down":
                raise OSError("injected daemon outage")
            return 8.0, 1 << 40

        def daemon_unavailable(
            _self: HandlerSetupCommand, request
        ) -> ModelSetupCommandResult:
            is_config = request.argv[-3:-1] == ("config", "--format")
            is_ps = request.argv[-4:-1] == ("ps", "--all", "--format")
            if failure == "compose_missing":
                return ModelSetupCommandResult(
                    argv=request.argv,
                    returncode=127,
                    stdout="",
                    stderr="docker: 'compose' is not a docker command",
                )
            if failure == "compose_config_failed" and is_config:
                return ModelSetupCommandResult(
                    argv=request.argv,
                    returncode=1,
                    stdout="",
                    stderr="compose config failed",
                )
            if failure == "compose_ps_failed" and is_ps:
                return ModelSetupCommandResult(
                    argv=request.argv,
                    returncode=1,
                    stdout="",
                    stderr="compose ps failed",
                )
            return ModelSetupCommandResult(
                argv=request.argv,
                returncode=0,
                stdout='{"services":{"postgres":{}}}' if is_config else "",
                stderr="",
            )

        monkeypatch.setattr(HandlerSetupCommand, "handle", daemon_unavailable)
        observation = HandlerSetupStackRequirements(
            engine_reader=engine_capacity
        ).observe(plan, ("postgres",))

    assert observation.fix is not None
    raw_cause = observation.fix
    runner = _Runner([], code=1, errors=raw_cause)
    app = _app(runner)
    async with app.run_test(size=(120, 40)) as pilot:
        await _type(pilot, "/docker")
        await pilot.press("enter")
        for _ in range(8):
            await pilot.pause()
        app.screen.query_one("#xstart").press()
        for _ in range(8):
            await pilot.pause()
        note = str(app.screen.query_one("#xnote").render())
        assert expected in note
        if failure.startswith("compose_"):
            assert "not running" not in note
        assert raw_cause not in note
        assert "\n" not in note.strip()


_STACK = (
    Path(__file__).resolve().parents[4]
    / "src/omnimarket/nodes/node_onex_setup_effect/stack"
)


async def test_start_runs_setup_with_the_shipped_files_and_none_typed() -> None:
    """AC3: the exact argv the runner received."""
    runner = _Runner([], code=0)
    app = _app(runner)
    async with app.run_test(size=(120, 40)) as pilot:
        await _type(pilot, "/docker")
        await pilot.press("enter")
        for _ in range(8):
            await pilot.pause()
        app.screen.query_one("#xstart").press()
        for _ in range(8):
            await pilot.pause()
    assert (
        "setup",
        "--path",
        "docker",
        "--no-interactive",
        "--yes",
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
        shown = str(app.screen.query_one("#xstate").render())
        for name, state in (
            ("postgres", "running"),
            ("redpanda", "starting"),
            ("worker", "exited"),
        ):
            assert name in shown
            assert state in shown
        reads = sum(1 for call in runner.calls if call[:2] == status)
        assert reads >= 1
        app.screen.query_one("#xstart").press()
        for _ in range(8):
            await pilot.pause()
        after_start = sum(1 for call in runner.calls if call[:2] == status)
        assert after_start > reads
        app.screen.query_one("#xstop").press()
        for _ in range(8):
            await pilot.pause()
        assert ("stack", "stop") in runner.calls
        assert sum(1 for call in runner.calls if call[:2] == status) > after_start


def test_docker_path_sets_up_the_shipped_local_stack_with_no_files_typed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Decision 2 (2026-11-29): --path docker sets up delegation as today plus
    the local stack from the shipped compose and topology files, which setup
    resolves from the installed package when none are given."""
    from importlib.resources import files

    from click.testing import CliRunner

    from omnimarket.nodes.node_onex_setup_effect import cli as setup_cli
    from omnimarket.nodes.node_onex_setup_effect.handlers import (
        handler_setup_local_stack,
    )
    from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_local_stack import (
        HandlerSetupLocalStack,
    )
    from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_plugins import (
        HandlerSetupPlugins,
    )
    from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_workflow import (
        HandlerSetupWorkflow,
    )
    from omnimarket.nodes.node_onex_setup_effect.models.model_setup_journal import (
        ModelSetupJournal,
    )
    from omnimarket.nodes.node_onex_setup_effect.models.model_setup_observation import (
        ModelSetupObservation,
    )
    from omnimarket.nodes.node_onex_setup_effect.models.model_setup_plan import (
        ModelSetupPlan,
    )

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("OMNIBASE_PATH", raising=False)
    monkeypatch.delenv("OMNI_HOME", raising=False)
    seen: list[ModelSetupPlan] = []

    def capture(_self: HandlerSetupWorkflow, plan: ModelSetupPlan) -> ModelSetupJournal:
        seen.append(plan)
        return ModelSetupJournal(
            workspace=plan.workspace,
            install_path="docker",
            desired_digest="fixture",
            observations=(ModelSetupObservation(step="local-stack", status="success"),),
        )

    monkeypatch.setattr(HandlerSetupWorkflow, "handle", capture)
    result = CliRunner().invoke(
        setup_cli.setup_command,
        [
            "--path",
            "docker",
            "--no-interactive",
            "--yes",
            "--workspace",
            str(tmp_path / "ws"),
        ],
    )
    assert "Setup adapters are" not in result.output
    assert "Supply explicit compose and topology files" not in result.output
    assert result.exit_code == 0, result.output
    plan = seen[0]
    assert {"delegation", "docker", "local-stack"} <= set(plan.components)
    shipped = files("omnimarket.nodes.node_onex_setup_effect") / "stack"
    assert plan.local_stack is not None
    assert plan.local_stack.compose_file == Path(str(shipped / "compose.yaml"))
    assert plan.local_stack.topology_file == Path(str(shipped / "topology.yaml"))
    resolved = [
        p.id for p in HandlerSetupPlugins(onex_home=home).resolve(plan.components)
    ]
    assert "local-stack" in resolved
    # The stack owner reads the shipped files instead of refusing for them; it
    # stops next at Docker, which this test removes.
    monkeypatch.setattr(
        handler_setup_local_stack, "shutil", SimpleNamespace(which=lambda _n: None)
    )
    observed = HandlerSetupLocalStack(onex_home=home / ".onex").observe(plan)
    assert observed.fix is not None
    assert "Supply readable compose and topology files" not in observed.fix
    assert "Docker" in observed.fix
