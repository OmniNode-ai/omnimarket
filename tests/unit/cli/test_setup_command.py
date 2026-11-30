# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-21311: ``onex setup`` runs the onboarding walk from the CLI.

AC2  on a clean HOME the walk completes without prompts where every value can
     be derived, and prompts only for the one value that cannot be (the
     workspace root) when nothing names it.
AC3  a second run on a configured HOME changes nothing and exits 0.
AC4  a failed step names its fix and the command to retry, and the retry
     resumes and completes once the fix is applied.
AC5  (setup half) ``onex setup`` is registered, its help claims machine setup
     and the new-developer path, and no core command (init, bootstrap, install)
     claims machine setup. The core half lives in omnibase_core's
     tests/unit/cli/test_setup_help_text.py.

Every test runs against a temporary HOME and workspace; the real home is
never read or written (``_isolated_home`` asserts that).
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace

import click
import pytest
from click.testing import CliRunner, Result
from omnibase_core.cli.cli_commands import cli

from omnimarket.handlers import handler_model_keys, setup_model_connections
from omnimarket.nodes.node_model_setup_effect.models.model_model_setup_result import (
    ModelModelStatus,
    ModelModelTestResult,
)
from omnimarket.nodes.node_onex_setup_effect.handlers import (
    handler_onex_setup,
    handler_setup_local_stack,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_preflight import (
    HandlerSetupPreflight,
)
from omnimarket.nodes.node_onex_setup_effect.models import (
    ModelOnexSetupReceipt,
    ModelOnexSetupRequest,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_observation import (
    ModelSetupObservation,
)
from omnimarket.nodes.node_runtime_bus_forward_effect.adapter_core_forwarder import (
    CoreRuntimeBusForwarder,
)
from tests.helpers.setup_shell_environment import isolate_setup_shell

_UNSET_ENV: dict[str, str | None] = {"OMNIBASE_PATH": None, "OMNI_HOME": None}
# The model step has its own tests (tests/unit/nodes/node_onex_setup_effect); here it
# is a stand-in that answers for whatever provider and model the walk was given.
_NO_DOCKER = "The selected local-stack requires an already installed, running Docker with Compose."
_MODEL_ARGS = ["--provider", "local", "--url", "http://127.0.0.1:9", "--model", "m"]


def _answering_model_step(request: ModelOnexSetupRequest) -> ModelOnexSetupReceipt:
    (request.onex_home / ".model-fixture.json").write_text(
        json.dumps(
            {"provider": request.provider, "model": request.model, "url": request.url}
        )
    )
    return ModelOnexSetupReceipt(
        provider=request.provider or "",
        model=request.model or "",
        backend_id="fixture-model",
        endpoint=request.url,
        tested_at="2026-11-08T00:00:00+00:00",
    )


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A clean HOME; the real home directory is never used."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    real_home = Path.home()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.delenv("OMNIBASE_PATH", raising=False)
    monkeypatch.delenv("OMNI_HOME", raising=False)
    isolate_setup_shell(monkeypatch)
    assert Path.home() == fake_home
    assert Path.home() != real_home
    # omnibase-core 0.47.74 ends a hosted run non-zero when none of its recorded events reached the
    # hosted bus. The hosted bus is the boundary here: the installed forwarder carries every event.
    monkeypatch.setattr(
        CoreRuntimeBusForwarder,
        "forward",
        lambda _self, events: {"forwarded": len(events), "failed": 0, "detail": ""},
    )
    # Every prerequisite present by default; tests remove what they need to.
    monkeypatch.setattr(handler_onex_setup, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(handler_onex_setup, "prove_model", _answering_model_step)
    monkeypatch.setattr(
        HandlerSetupPreflight,
        "observe",
        lambda _self, _plan: ModelSetupObservation(step="preflight", status="success"),
    )

    # --path docker now runs the stack owner over the shipped compose file
    # (OMN-26689); no test here may reach this machine's Docker, so the owner
    # answers as if Docker were not installed.
    monkeypatch.setattr(
        handler_setup_local_stack, "shutil", SimpleNamespace(which=lambda _name: None)
    )
    monkeypatch.setattr(
        "omnimarket.inference.local_byok_credential_adapter.default_evidence_db_path",
        lambda: fake_home / ".model-store" / "delegation.sqlite",
    )

    def fixture_statuses(**_selection: object) -> tuple[ModelModelStatus, ...]:
        path = fake_home / ".onex" / ".model-fixture.json"
        if not path.exists():
            return ()
        data = json.loads(path.read_text())
        return (
            ModelModelStatus(
                provider=data["provider"],
                set_up=True,
                models=(data["model"],),
                last_test=ModelModelTestResult(
                    provider=data["provider"],
                    status="passed",
                    tested_at="2026-11-08T00:00:00+00:00",
                    model=data["model"],
                    backend_id="fixture-model",
                    endpoint=data["url"],
                ),
            ),
        )

    monkeypatch.setattr(handler_model_keys, "list_providers", fixture_statuses)
    # Since 0e2529429 the models step reads status through
    # setup_model_connections.provider_status, not list_providers, so the
    # fixture model is answered there too (OMN-23413).
    monkeypatch.setattr(
        setup_model_connections,
        "provider_status",
        lambda _provider, _url, _models: fixture_statuses(),
    )
    return fake_home


def _run(
    args: list[str],
    *,
    prompt_input: str | None = None,
    model_args: bool = True,
    **env: str,
) -> Result:
    if model_args and "--provider" not in args:
        args = [*args, *_MODEL_ARGS]
    merged: dict[str, str | None] = dict(_UNSET_ENV)
    merged.update(env)
    return CliRunner().invoke(
        cli,
        ["setup", "--yes", "--component", "delegation", *args],
        input=prompt_input,
        env=merged,
    )


def _snapshot(*roots: Path) -> dict[str, str]:
    """Path -> content hash (or 'dir') of every entry under the roots."""
    state: dict[str, str] = {}
    for root in roots:
        for path in sorted(root.rglob("*")):
            key = str(path)
            if path.is_dir():
                state[key] = "dir"
            else:
                state[key] = hashlib.sha256(path.read_bytes()).hexdigest()
                state[key + "#mtime"] = str(path.stat().st_mtime_ns)
    return state


def _prompts(result: Result) -> list[str]:
    return [line for line in result.output.splitlines() if line.endswith(": ")]


@pytest.mark.unit
class TestSetupWalk:
    """AC2: non-interactive where it can, prompts only for underivable values."""

    def test_clean_home_with_workspace_named_runs_without_prompts(
        self, home: Path, tmp_path: Path
    ) -> None:
        workspace = tmp_path / "ws"
        result = _run(["--interactive"], prompt_input="", OMNIBASE_PATH=str(workspace))

        assert result.exit_code == 0, result.output
        assert "Workspace root" not in result.output, "prompted for a derivable value"
        runtime = workspace / handler_onex_setup.RUNTIME_CONFIG_RELPATH
        assert runtime.read_text().splitlines()[0] == handler_onex_setup.SETUP_MARKER
        assert 'type: "inmemory"' in runtime.read_text()
        assert (home / ".onex/config.yaml").is_file()
        assert (home / ".onex/setup.json").is_file()
        assert "Setup complete" in result.output

    def test_omni_home_is_not_a_derivation_source(
        self, home: Path, tmp_path: Path
    ) -> None:
        workspace = tmp_path / "bridge"
        result = _run(["--no-interactive"], OMNI_HOME=str(workspace))
        assert result.exit_code == 1
        assert "--workspace is missing" in result.output
        assert not (workspace / handler_onex_setup.RUNTIME_CONFIG_RELPATH).exists()

    def test_scripted_empty_environment_prompts_once_for_the_workspace(
        self, home: Path, tmp_path: Path
    ) -> None:
        workspace = tmp_path / "typed"
        result = _run(["--interactive"], prompt_input=f"{workspace}\n")

        assert result.exit_code == 0, result.output
        prompts = [
            line for line in result.output.splitlines() if "Workspace root" in line
        ]
        assert len(prompts) == 1, result.output
        assert "Install path" not in result.output, "prompted for a defaulted value"
        assert (workspace / handler_onex_setup.RUNTIME_CONFIG_RELPATH).is_file()

    def test_empty_environment_without_a_terminal_stops_and_names_the_fix(
        self, home: Path
    ) -> None:
        result = _run(["--no-interactive"])

        assert result.exit_code == 1
        assert "Workspace root" not in result.output, "prompted without a terminal"
        assert "--workspace is missing" in result.output
        assert "export OMNIBASE_PATH" in result.output
        assert not (home / ".onex").exists(), "wrote state before the walk could run"

    def test_remembered_workspace_is_derived_on_the_next_run(
        self, home: Path, tmp_path: Path
    ) -> None:
        workspace = tmp_path / "remembered"
        first = _run(["--no-interactive", "--workspace", str(workspace)])
        assert first.exit_code == 0, first.output
        second = _run(["--interactive"], prompt_input="\n")
        assert second.exit_code == 0, second.output
        assert "Workspace root" not in second.output

    def test_docker_path_checks_its_prerequisites(
        self, home: Path, tmp_path: Path
    ) -> None:
        workspace = tmp_path / "ws"
        result = _run(
            ["--no-interactive", "--path", "docker"], OMNIBASE_PATH=str(workspace)
        )
        # OMN-26689: the docker path sets up delegation and the shipped local
        # stack; with Docker missing the stack step names it and setup does not
        # claim completion.
        assert result.exit_code != 0
        assert _NO_DOCKER in result.output
        assert "Setup complete." not in result.output

    @pytest.mark.parametrize(
        "mode", ["noninteractive", "interactive", "repair", "upgrade"]
    )
    def test_local_path_drops_a_saved_docker_stack_without_component_selection(
        self, home: Path, tmp_path: Path, mode: str
    ) -> None:
        from importlib.resources import files

        from omnimarket.nodes.node_onex_setup_effect import cli as setup_cli
        from omnimarket.nodes.node_onex_setup_effect.models.model_setup_journal import (
            ModelSetupJournal,
        )
        from omnimarket.nodes.node_onex_setup_effect.models.model_setup_local_stack import (
            ModelSetupLocalStackSelection,
        )
        from omnimarket.nodes.node_onex_setup_effect.models.model_setup_plan import (
            ModelSetupPlan,
        )

        workspace = tmp_path / "remembered"
        stack = files("omnimarket.nodes.node_onex_setup_effect") / "stack"
        saved = ModelSetupPlan(
            workspace=workspace,
            components=("local-stack", "docker"),
            local_stack=ModelSetupLocalStackSelection(
                compose_file=Path(str(stack / "compose.yaml")),
                topology_file=Path(str(stack / "topology.yaml")),
            ),
        )
        onex_home = home / ".onex"
        onex_home.mkdir()
        (onex_home / "setup.json").write_text(
            ModelSetupJournal(
                workspace=workspace,
                install_path="docker",
                desired_digest="fixture",
                plan=saved,
            ).model_dump_json()
        )

        args = ["--path", "local", "--workspace", str(workspace)]
        prompt = None
        if mode == "interactive":
            args.extend(["--interactive", "--action", "verify"])
            prompt = "\n"
        else:
            args.extend(["--no-interactive", "--yes", "--json"])
            if mode in ("repair", "upgrade"):
                args.extend(["--action", mode])
        result = CliRunner().invoke(setup_cli.setup_command, args, input=prompt)

        assert _NO_DOCKER not in result.output
        if mode == "interactive":
            assert "local-stack" not in result.output
        else:
            payload = json.loads(result.stdout)
            assert "local-stack" not in payload["plan"]["components"]
            assert "docker" not in payload["plan"]["components"]
            assert payload["plan"]["local_stack"] is None

    def test_cloud_path_is_refused_with_the_choices(
        self, home: Path, tmp_path: Path
    ) -> None:
        result = _run(
            ["--no-interactive", "--path", "cloud"], OMNIBASE_PATH=str(tmp_path / "ws")
        )
        assert result.exit_code == 1
        assert "--path local" in result.output


@pytest.mark.unit
class TestSetupIdempotent:
    """AC3: a second run changes nothing and exits 0."""

    @pytest.mark.parametrize("path_choice", ["local", "docker"])
    def test_second_run_leaves_identical_state(
        self, home: Path, tmp_path: Path, path_choice: str
    ) -> None:
        workspace = tmp_path / "ws"
        args = [
            "--no-interactive",
            "--workspace",
            str(workspace),
            "--path",
            path_choice,
        ]
        first = _run(args)
        if path_choice == "docker":
            before = _snapshot(home)
            second = _run(args)
            assert first.exit_code != 0
            assert second.exit_code != 0
            assert _snapshot(home) == before
            return
        assert first.exit_code == 0, first.output
        before = _snapshot(home, workspace)

        second = _run(args)
        assert second.exit_code == 0, second.output
        assert _snapshot(home, workspace) == before
        assert "unchanged" in second.output

    def test_second_run_with_no_arguments_keeps_the_chosen_path(
        self, home: Path, tmp_path: Path
    ) -> None:
        workspace = tmp_path / "ws"
        first = _run(
            ["--no-interactive", "--workspace", str(workspace), "--path", "local"]
        )
        assert first.exit_code == 0, first.output
        before = _snapshot(home, workspace)

        second = _run(["--no-interactive"])
        assert second.exit_code == 0, second.output
        assert _snapshot(home, workspace) == before

    def test_existing_user_config_is_never_rewritten(
        self, home: Path, tmp_path: Path
    ) -> None:
        config = home / ".onex/config.yaml"
        config.parent.mkdir(parents=True)
        config.write_text("version: 1\nmode: local\n")
        result = _run(["--no-interactive", "--workspace", str(tmp_path / "ws")])
        assert result.exit_code == 0, result.output
        assert config.read_text() == "version: 1\nmode: local\n"


@pytest.mark.unit
def test_a_workspace_link_is_followed_and_setup_names_the_real_folder(
    home: Path, tmp_path: Path
) -> None:
    """OMN-23413, operator decision 23413-G9-FOLLOW (2026-11-22): an explicit
    --workspace that is a symlink is followed as the user's choice, and what
    setup prints says which real folder it writes to, next to the link given."""
    base = tmp_path.resolve()  # tmp_path itself may sit behind a link (macOS /var)
    real = base / "real"
    real.mkdir()
    link = base / "link"
    link.symlink_to(real, target_is_directory=True)

    result = _run(["--no-interactive", "--workspace", str(link)])

    assert result.exit_code == 0, result.output
    assert (real / handler_onex_setup.RUNTIME_CONFIG_RELPATH).is_file()
    named = [
        line
        for line in result.output.splitlines()
        if str(link) in line and str(real) in line
    ]
    assert named, (
        f"setup never said that the link {link} writes into the real folder "
        f"{real}:\n{result.output}"
    )

    # A folder that is not a link, or a path with ".." and no link, gets no
    # link notice.
    (base / "sub").mkdir()
    for plain_path in (base / "plain", base / "sub" / ".." / "plain-too"):
        plain = _run(["--no-interactive", "--workspace", str(plain_path)])
        assert plain.exit_code == 0, plain.output
        assert _LINK_NOTICE not in plain.output


_LINK_NOTICE = "through a link"


def _link_then_dotdot(base: Path, relative: bool) -> tuple[str, Path, Path]:
    """a/link -> b/c, so a/link/../x is b/x on disk, while a/x as text."""
    (base / "a").mkdir()
    (base / "b" / "c").mkdir(parents=True)
    (base / "a" / "link").symlink_to(base / "b" / "c", target_is_directory=True)
    typed = Path("a") / "link" / ".." / "x"
    return str(typed if relative else base / typed), base / typed, base / "b" / "x"


def _parent_folder_link(base: Path) -> tuple[str, Path, Path]:
    """Only a parent folder is a link: a/link/sub, a/link -> b/c."""
    (base / "a").mkdir()
    (base / "b" / "c").mkdir(parents=True)
    (base / "a" / "link").symlink_to(base / "b" / "c", target_is_directory=True)
    given = base / "a" / "link" / "sub"
    return str(given), given, base / "b" / "c" / "sub"


def _relative_link(base: Path) -> tuple[str, Path, Path]:
    (base / "real").mkdir()
    (base / "link").symlink_to(base / "real", target_is_directory=True)
    return "link", base / "link", base / "real"


def _link_to_link(base: Path) -> tuple[str, Path, Path]:
    (base / "real").mkdir()
    (base / "first").symlink_to(base / "real", target_is_directory=True)
    (base / "second").symlink_to(base / "first", target_is_directory=True)
    return str(base / "second"), base / "second", base / "real"


def _dangling_link(base: Path) -> tuple[str, Path, Path]:
    (base / "link").symlink_to(base / "missing", target_is_directory=True)
    return str(base / "link"), base / "link", base / "missing"


@pytest.mark.unit
@pytest.mark.parametrize(
    "layout",
    [
        lambda base: _link_then_dotdot(base, relative=False),
        lambda base: _link_then_dotdot(base, relative=True),
        _parent_folder_link,
        _relative_link,
        _link_to_link,
        _dangling_link,
    ],
    ids=[
        "link-then-dotdot-absolute",
        "link-then-dotdot-relative",
        "parent-folder-link",
        "relative-link",
        "link-to-link",
        "dangling-link",
    ],
)
def test_every_workspace_reached_through_a_link_names_where_setup_writes(
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    layout: Callable[[Path], tuple[str, Path, Path]],
) -> None:
    """OMN-23413, 23413-G9-FOLLOW: the notice names the folder setup really
    writes to, the way setup resolves the workspace (links first, then ..), and
    says only what is true when the link is a parent folder."""
    base = tmp_path.resolve()
    monkeypatch.chdir(base)
    typed, given, real = layout(base)

    result = _run(["--no-interactive", "--workspace", typed])

    assert result.exit_code == 0, result.output
    assert (real / handler_onex_setup.RUNTIME_CONFIG_RELPATH).is_file()
    notices = [line for line in result.output.splitlines() if _LINK_NOTICE in line]
    assert len(notices) == 1, (
        f"no notice said {typed} reaches the real folder {real} {_LINK_NOTICE}:\n"
        f"{result.output}"
    )
    assert str(given) in notices[0]
    assert str(real) in notices[0]
    assert "is a link" not in result.output


@pytest.mark.unit
def test_under_json_the_link_notice_goes_to_stderr(home: Path, tmp_path: Path) -> None:
    """OMN-23413, 23413-G9-FOLLOW: stdout stays the one typed result."""
    base = tmp_path.resolve()
    (base / "real").mkdir()
    link = base / "link"
    link.symlink_to(base / "real", target_is_directory=True)

    result = _run(["--no-interactive", "--json", "--workspace", str(link)])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["workspace"] == str(base / "real")
    assert _LINK_NOTICE not in result.stdout
    notices = [line for line in result.stderr.splitlines() if _LINK_NOTICE in line]
    assert len(notices) == 1, result.stderr
    assert str(link) in notices[0]
    assert str(base / "real") in notices[0]


def _break_workspace(home: Path, workspace: Path, mp: pytest.MonkeyPatch) -> list[str]:
    workspace.parent.mkdir(parents=True, exist_ok=True)
    workspace.write_text("a file where the workspace directory should be\n")
    return ["--no-interactive", "--workspace", str(workspace)]


def _fix_workspace(home: Path, workspace: Path, mp: pytest.MonkeyPatch) -> None:
    workspace.unlink()


def _break_prerequisites(
    home: Path, workspace: Path, mp: pytest.MonkeyPatch
) -> list[str]:
    mp.setattr(
        HandlerSetupPreflight,
        "observe",
        lambda _self, _plan: ModelSetupObservation(
            step="preflight",
            status="unavailable",
            fix="Install the missing prerequisite tool.",
        ),
    )
    return ["--no-interactive", "--workspace", str(workspace)]


def _fix_prerequisites(home: Path, workspace: Path, mp: pytest.MonkeyPatch) -> None:
    mp.setattr(
        HandlerSetupPreflight,
        "observe",
        lambda _self, _plan: ModelSetupObservation(step="preflight", status="success"),
    )


def _break_user_config(
    home: Path, workspace: Path, mp: pytest.MonkeyPatch
) -> list[str]:
    config = home / ".onex/config.yaml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text("mode: [unclosed\n")
    return ["--no-interactive", "--workspace", str(workspace)]


def _fix_user_config(home: Path, workspace: Path, mp: pytest.MonkeyPatch) -> None:
    (home / ".onex/config.yaml").unlink()


def _break_runtime_config(
    home: Path, workspace: Path, mp: pytest.MonkeyPatch
) -> list[str]:
    runtime = workspace / handler_onex_setup.RUNTIME_CONFIG_RELPATH
    runtime.parent.mkdir(parents=True, exist_ok=True)
    (workspace / ".onex-setup-workspace").write_text("onex setup\n")
    runtime.write_text("name: hand-written\n")
    return ["--no-interactive", "--workspace", str(workspace)]


def _fix_runtime_config(home: Path, workspace: Path, mp: pytest.MonkeyPatch) -> None:
    runtime = workspace / handler_onex_setup.RUNTIME_CONFIG_RELPATH
    runtime.rename(runtime.with_suffix(".yaml.bak"))


def _break_model(home: Path, workspace: Path, mp: pytest.MonkeyPatch) -> list[str]:
    def refuse(request: ModelOnexSetupRequest) -> ModelOnexSetupReceipt:
        raise handler_onex_setup.StepFailedError(
            "model", "the provider refused the key", "check the key"
        )

    mp.setattr(handler_onex_setup, "prove_model", refuse)
    return ["--no-interactive", "--workspace", str(workspace)]


def _fix_model(home: Path, workspace: Path, mp: pytest.MonkeyPatch) -> None:
    mp.setattr(handler_onex_setup, "prove_model", _answering_model_step)


_FAILURES = {
    "workspace": (_break_workspace, _fix_workspace),
    "prerequisites": (_break_prerequisites, _fix_prerequisites),
    "user_config": (_break_user_config, _fix_user_config),
    "runtime_config": (_break_runtime_config, _fix_runtime_config),
    "model": (_break_model, _fix_model),
}


@pytest.mark.unit
class TestSetupFailureAndResume:
    """AC4: each step's failure names one fix and a retry, and the retry completes."""

    def test_every_step_has_an_injected_failure(self) -> None:
        assert set(_FAILURES) == set(handler_onex_setup.SETUP_STEPS)

    @pytest.mark.parametrize("step", sorted(_FAILURES))
    def test_failed_step_names_fix_and_retry_then_resumes(
        self, home: Path, tmp_path: Path, step: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        workspace = tmp_path / "ws"
        brk, fix = _FAILURES[step]
        args = brk(home, workspace, monkeypatch)

        failed = _run(args)
        assert failed.exit_code == 1, failed.output
        actual_step = {"prerequisites": "preflight", "model": "models"}.get(step, step)
        # Through the local runtime (OMN-24455) a failed step reads "step '<step>' failed".
        assert re.search(rf"step '{actual_step}' failed", failed.output), failed.output
        fix_lines = [
            line for line in failed.output.splitlines() if line.startswith("Fix: ")
        ]
        assert len(fix_lines) == 1, failed.output
        retry = re.search(r"^Retry: (onex setup.*)$", failed.output, re.MULTILINE)
        assert retry, failed.output
        retry_args = shlex.split(retry.group(1))[2:]

        fix(home, workspace, monkeypatch)
        resumed = _run(retry_args)
        assert resumed.exit_code == 0, resumed.output
        assert (workspace / handler_onex_setup.RUNTIME_CONFIG_RELPATH).is_file()
        assert (home / ".onex/setup.json").is_file()


def _help(*args: str) -> str:
    result = CliRunner().invoke(cli, [*args, "--help"])
    assert result.exit_code == 0, result.output
    return " ".join(result.output.split())


_SETUP_JOB = "set up this machine"


@pytest.mark.unit
class TestSetupHelpText:
    """AC5, setup half: setup owns machine setup and no core command claims it."""

    def test_setup_is_registered_on_the_onex_cli(self) -> None:
        assert "setup" in cli.list_commands(click.Context(cli))

    def test_setup_claims_machine_setup_for_a_new_developer(self) -> None:
        text = _help("setup").lower()
        assert _SETUP_JOB in text
        assert "new developer" in text

    @pytest.mark.parametrize("name", ["init", "bootstrap", "install"])
    def test_no_core_command_claims_machine_setup(self, name: str) -> None:
        assert _SETUP_JOB not in _help(name).lower(), name
