# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Customer install canary checks, independent of installed script packages."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from threading import Thread
from urllib.request import Request, urlopen

import pytest
import yaml

from omnimarket.nodes.node_docker_engine_effect.handlers import handler_docker_engine
from omnimarket.nodes.node_onex_install_canary_effect import (
    cli_container_run,
)
from omnimarket.nodes.node_onex_install_canary_effect import (
    runtime_canary_stub_model as stub,
)
from omnimarket.nodes.node_onex_install_canary_effect import (
    runtime_onex_install_canary as runtime,
)
from omnimarket.nodes.node_onex_install_canary_effect.handlers import (
    canary_stages as canary,
)
from tests.shipped_stack_guard import shipped_stack_guard

# The guard stands before every test of this file.
__all__ = ["shipped_stack_guard"]

pytestmark = pytest.mark.unit
# The public line since omniclaude v0.28.0 (OMN-25070): one package, which
# ships the onex command and pins the three distributions delegation needs.
HINT = "uv tool install --python 3.12 --no-build 'omninode-onex>=0.0.2'"


@pytest.fixture
def marketplace() -> dict[str, object]:
    return {
        "$schema": "https://anthropic.com/claude-code/marketplace.schema.json",
        "name": "omninode-tools",
        "version": "2.1.0",
        "plugins": [
            {"name": "unrelated"},
            {
                "name": "onex",
                "source": "./plugins/onex-delegate",
                "requires": {
                    "onex_cli": {
                        "package": "omnibase-infra",
                        "min_version": "0.38.4",
                        "console_script_package": "omninode-onex",
                        "console_script_min_version": "0.46.8",
                        "node_package": "omnimarket",
                        "node_package_min_version": "0.4.205",
                        "install_hint": HINT,
                        "cwd_independent": True,
                        "installable_from_pypi": True,
                    }
                },
            },
        ],
    }


def test_extract_install_hint(marketplace: dict[str, object]) -> None:
    assert canary.extract_install_hint(marketplace) == HINT


@pytest.mark.parametrize(
    "value",
    [
        {},
        {"plugins": {}},
        {"plugins": [{"name": "onex"}]},
        {"plugins": [{"name": "onex", "requires": {"onex_cli": {"install_hint": ""}}}]},
    ],
)
def test_missing_hint(value: dict[str, object]) -> None:
    with pytest.raises(canary.CanaryError, match="install_hint"):
        canary.extract_install_hint(value)


def test_plant_changes_only_the_onex_floor() -> None:
    assert canary.plant_bad_pin(HINT) == HINT.replace(
        "omninode-onex>=0.0.2", "omninode-onex>=999.0.0"
    )


@pytest.mark.parametrize(
    "hint",
    [
        "uv tool install omninode-onex",
        "uv tool install 'other-omninode-onex>=0.0.2'",
        "uv tool install 'omninode-onex>=999.0.0'",
    ],
)
def test_plant_cannot_silently_noop(hint: str) -> None:
    with pytest.raises(canary.CanaryError, match="plant_bad_pin"):
        canary.plant_bad_pin(hint)


def test_stored_test_sign_in_loads_as_a_valid_session(tmp_path: Path) -> None:
    """The canary's stored sign-in is one the sign-in store reads back as valid.

    main() hands STORE_TEST_SIGN_IN to the installed onex's Python, so the
    stage tests never run it. Run it here, in this repository's own Python, so a
    renamed module, class or field breaks this test before it breaks a night.
    """
    from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
        load_sign_in_environments,
    )
    from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
        StoreSignInSession,
    )

    onex_home = tmp_path / ".onex"
    done = subprocess.run(
        [sys.executable, "-c", canary.STORE_TEST_SIGN_IN, str(onex_home)],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    default, _ = load_sign_in_environments()
    session = StoreSignInSession(onex_home=onex_home).load(default)
    assert session is not None
    assert session.email == "canary@example.test"
    assert session.access_token.get_secret_value() == "canary-access"


def test_build_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    poisoned = [
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "OPENROUTER_API_KEY",
        "GLM_API_KEY",
        "LLM_API_KEY",
        "LLM_OPENROUTER_API_KEY",
        "PYTHONPATH",
        "UV_TOOL_DIR",
        "UV_TOOL_BIN_DIR",
        "UV_INDEX_URL",
        "UV_PYTHON",
        "UV_PYTHON_INSTALL_DIR",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
        "BASH_ENV",
        "VIRTUAL_ENV",
    ]
    for key in poisoned:
        monkeypatch.setenv(key, "ambient-value")
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    env = canary.build_env(tmp_path)
    assert env["HOME"] == str(tmp_path)
    assert env["PATH"] == str(tmp_path / ".local/bin") + os.pathsep + "/usr/bin:/bin"
    assert not set(poisoned).intersection(env)


def test_overrides_shape(tmp_path: Path) -> None:
    canary.write_bifrost_overrides(tmp_path, 12345)
    config = yaml.safe_load(
        (tmp_path / ".omninode/delegation/bifrost_overrides.yaml").read_text()
    )
    assert config == {
        "backends": [
            {
                "backend_id": backend,
                "endpoint_url": "http://127.0.0.1:12345/v1/chat/completions",
                "model_name": "canary-stub-model",
            }
            for backend in ("local-coder", "local-heavy-reasoning")
        ]
    }


@pytest.fixture
def stub_url() -> Iterator[str]:
    server = stub.serve(0)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_stub_round_trip(stub_url: str, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    with urlopen(stub_url + "/v1/models", timeout=5) as response:
        assert json.load(response) == {
            "object": "list",
            "data": [{"id": "canary-stub-model", "object": "model"}],
        }
    request = Request(
        stub_url + "/v1/chat/completions",
        data=json.dumps({"messages": [{"role": "user", "content": "hello"}]}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urlopen(request, timeout=5) as response:
        result = json.load(response)
    assert result["choices"][0]["message"]["content"] == "canary-ok"
    assert result["model"] == "canary-stub-model"
    assert result["object"] == "chat.completion"
    assert all(
        type(result["usage"][key]) is int
        for key in (
            "prompt_tokens",
            "completion_tokens",
            "total_tokens",
        )
    )
    assert "request_count=2" in caplog.text


def write_artifacts(
    cwd: Path, port: int = 12345, state_root: Path | None = None
) -> Path:
    run = (state_root or cwd / ".onex_state") / "runs/test-run"
    run.mkdir(parents=True)
    (cwd.parent / "stub-port").write_text(str(port))
    (run / "result.txt").write_text("canary-ok\n")
    (run / "receipt.json").write_text(
        json.dumps(
            {
                "status": "success",
                "endpoint": f"http://127.0.0.1:{port}/v1/chat/completions",
                "model": "canary-stub-model",
            }
        )
    )
    (run / "run.json").write_text(json.dumps({"prompt": "say hello in one word"}))
    return run


def test_good_artifacts(tmp_path: Path) -> None:
    write_artifacts(tmp_path / "run")
    canary.assert_run_artifacts(tmp_path / "run")


@pytest.mark.parametrize(
    ("filename", "replacement", "check"),
    [
        ("receipt.json", None, "receipt.json: missing"),
        ("receipt.json", '{"status": "failed"}', "status"),
        ("receipt.json", '{"status": "success", "model": "wrong"}', "model"),
        (
            "receipt.json",
            '{"status": "success", "model": "canary-stub-model", "endpoint": "http://127.0.0.1:9999/v1/chat/completions"}',
            "endpoint",
        ),
        ("result.txt", "hello", "result.txt"),
        ("run.json", "{broken", "JSON check"),
        ("run.json", '{"prompt": "something else"}', "prompt"),
    ],
)
def test_reject_bad_artifacts(
    tmp_path: Path, filename: str, replacement: str | None, check: str
) -> None:
    run = write_artifacts(tmp_path / "run")
    path = run / filename
    if replacement is None:
        path.unlink()
    else:
        path.write_text(replacement)
    with pytest.raises(canary.CanaryError, match=check):
        canary.assert_run_artifacts(tmp_path / "run")


def test_reject_multiple_runs(tmp_path: Path) -> None:
    run = write_artifacts(tmp_path / "run")
    (run.parent / "extra").mkdir()
    with pytest.raises(canary.CanaryError, match="run count"):
        canary.assert_run_artifacts(tmp_path / "run")


@pytest.mark.parametrize("fail_install", [False, True])
def test_main_stages(
    tmp_path: Path,
    marketplace: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
    fail_install: bool,
) -> None:
    market = tmp_path / "marketplace.json"
    market.write_text(json.dumps(marketplace))
    summary_path = tmp_path / "summary.json"
    work = tmp_path / "work"
    commands: list[list[str]] = []
    signed_in: list[str] = []

    def fake_command(
        command: list[str], env: dict[str, str], cwd: Path, timeout: int
    ) -> str:
        commands.append(command)
        if command[0] == "bash":
            assert command == [
                "bash",
                "-c",
                canary.plant_bad_pin(HINT) if fail_install else HINT,
            ]
            assert timeout == 900
            assert cwd == work
            home = Path(env["HOME"])
            assert list(home.iterdir()) == []
            if fail_install:
                raise canary.CanaryError("unsatisfiable planted pin")
            binary = home / ".local/bin/onex"
            binary.parent.mkdir(parents=True)
            binary.touch()
            python = canary.tool_python(home)
            python.parent.mkdir(parents=True)
            python.touch()
        elif command[1:3] == ["-c", canary.STORE_TEST_SIGN_IN]:
            # The stored sign-in is written by the installed onex's own Python,
            # into this HOME's ~/.onex, before any command that needs it.
            assert command[0] == str(canary.tool_python(Path(env["HOME"])))
            assert command[3] == str(Path(env["HOME"]) / ".onex")
            assert timeout == 120
            signed_in.append(command[3])
        elif command[1] == "delegate":
            assert command[:4] == [
                "onex",
                "delegate",
                "--task-type",
                "research",
            ]
            assert command[-1] == canary.PROMPT
            assert timeout == 300
            assert cwd == work / "run"
            # The installed CLI defaults to HOME, never cwd. Model that
            # behavior so a missing state-root flag cannot silently pass.
            state_root = (
                Path(command[command.index("--state-root") + 1])
                if "--state-root" in command
                else Path(env["HOME"]) / ".onex_state"
            )
            write_artifacts(
                cwd, int((work / "stub-port").read_text()), state_root=state_root
            )
        if command[1:3] == ["local", "init"]:
            # onex 0.0.4 refuses every command but --version signed out.
            assert signed_in, "local init ran before the test sign-in"
        return "tenant_id: canary\n"

    monkeypatch.setattr(canary, "run_command", fake_command)
    argv = [
        "canary",
        "--marketplace-json",
        str(market),
        "--work-dir",
        str(work),
        "--summary-json",
        str(summary_path),
    ]
    if fail_install:
        argv.append("--plant-bad-pin")
    monkeypatch.setattr(sys, "argv", argv)
    assert runtime.main() == int(fail_install)
    summary = json.loads(summary_path.read_text())
    assert summary["plant_bad_pin"] is fail_install
    assert summary["hint"] == (canary.plant_bad_pin(HINT) if fail_install else HINT)
    assert summary["failed_stage"] == ("install" if fail_install else None)
    expected = (
        ["install"]
        if fail_install
        else [
            "install",
            "version",
            "sign_in",
            "local_init",
            "stub_start",
            "overrides",
            "delegate",
            "artifacts",
        ]
    )
    assert [entry["stage"] for entry in summary["stages"]] == expected
    assert len(commands) == (1 if fail_install else 5)
    assert summary["stages"][-1]["status"] == ("failed" if fail_install else "passed")


def test_build_env_passes_only_named_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENSSL_DIR", "/opt/openssl")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "ambient-value")
    env = canary.build_env(tmp_path, passthrough=["OPENSSL_DIR"])
    assert env["OPENSSL_DIR"] == "/opt/openssl"
    assert "ANTHROPIC_API_KEY" not in env


def test_build_env_named_variable_must_be_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OPENSSL_DIR", raising=False)
    with pytest.raises(canary.CanaryError, match="OPENSSL_DIR"):
        canary.build_env(tmp_path, passthrough=["OPENSSL_DIR"])


WORKFLOW = (
    Path(__file__).resolve().parents[1] / ".github/workflows/install-canary-nightly.yml"
)


def test_workflow_runs_supported_platforms_from_wheels() -> None:
    """Apple Silicon macOS and Linux x86_64, both from wheels (OMN-25070).

    Intel macOS is not supported (amendments of 2026-11-18 and 2026-11-19), and
    the public line's --no-build cannot pass there: cryptography publishes no
    macOS x86_64 wheel. A from-source recipe would test a path customers are
    told not to take.
    """
    text = WORKFLOW.read_text()
    workflow = yaml.safe_load(text)
    matrix = workflow["jobs"]["canary"]["strategy"]["matrix"]
    assert matrix["os"] == ["ubuntu-latest", "macos-latest"]
    assert "macos-15-intel" not in text
    assert "brew install" not in text
    assert "OPENSSL_DIR" not in text


@pytest.mark.parametrize("job_id", ["canary", "planted-bad-pin-selftest"])
def test_workflow_reads_the_one_package_line(job_id: str) -> None:
    """The marketplace checkout is an omniclaude release with the one-package line.

    omniclaude v0.27.0's line installs omnibase-core as the tool, which declares
    no onex since omnibase_core#2354, so every night failed with "onex missing
    from fresh HOME/.local/bin". v0.28.0 is the first release naming
    omninode-onex.
    """
    workflow = yaml.safe_load(WORKFLOW.read_text())
    steps = workflow["jobs"][job_id]["steps"]
    checkout = next(
        s
        for s in steps
        if s.get("with", {}).get("repository") == "OmniNode-ai/omniclaude"
    )
    ref = checkout["with"]["ref"]
    match = re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", ref)
    assert match, ref
    assert tuple(int(part) for part in match.groups()) >= (0, 28, 0), ref


@pytest.mark.parametrize("job_id", ["canary", "planted-bad-pin-selftest"])
def test_workflow_install_uses_setup_uv_python(
    job_id: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The clean home must keep the interpreter provisioned by setup-uv.

    Without its explicit selection uv can choose a newer system Python with
    no wheels for the customer's dependencies, even though setup-uv ran.
    Exercise the workflow's actual passthrough arguments through build_env
    and uv's interpreter discovery, without installing any dependencies.
    """
    workflow = yaml.safe_load(WORKFLOW.read_text())
    steps = workflow["jobs"][job_id]["steps"]
    setup = next(
        s for s in steps if s.get("uses", "").startswith("astral-sh/setup-uv@")
    )
    assert setup["with"]["python-version"] == "3.12"
    run = next(
        s["run"] for s in steps if "node_onex_install_canary_effect" in s.get("run", "")
    )
    passthrough = re.findall(r"--pass-env\s+(UV_\w+)", run)
    python = str(Path(sys.executable).resolve())
    python_dir = str(tmp_path / "managed-python")
    monkeypatch.setenv("UV_PYTHON", python)
    monkeypatch.setenv("UV_PYTHON_INSTALL_DIR", python_dir)
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-reach-install")
    home = tmp_path / "home"
    home.mkdir()
    env = canary.build_env(home, passthrough)
    assert env["UV_PYTHON"] == python
    assert env["UV_PYTHON_INSTALL_DIR"] == python_dir
    assert "OPENAI_API_KEY" not in env
    uv = shutil.which("uv")
    assert uv is not None, "the canary requires uv"
    selected = subprocess.run(
        [uv, "python", "find", "--offline", "--no-config"],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    assert Path(selected.stdout.strip()).resolve() == Path(python)


def test_stub_bind_does_no_name_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    """A getfqdn call stalls hosted macOS runners past the canary's 15s wait."""
    import socket

    def refuse(*_args: object, **_kwargs: object) -> str:
        raise AssertionError("stub bind must not resolve host names")

    monkeypatch.setattr(socket, "getfqdn", refuse)
    server = stub.serve(0)
    try:
        assert server.server_port > 0
    finally:
        server.server_close()


def test_canary_imports_only_the_standard_library() -> None:
    """The workflow runs the node with the runner's plain python3 and nothing installed.

    A third-party import added to the handler or runtime module would make the
    canary fail on every runner before installing anything.
    """
    src = Path(__file__).resolve().parents[1] / "src"
    probe = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "import omnimarket.nodes.node_onex_install_canary_effect.runtime_onex_install_canary; "
        "print(sorted({m.split('.')[0] for m in sys.modules} - set(sys.stdlib_module_names) "
        "- {'omnimarket', '__main__'}))"
    )
    done = subprocess.run(
        # -S: no site-packages, as on the runner. A venv's own start-up hook
        # (_virtualenv) is not an import of the canary, and a third-party
        # import now fails here instead of being listed.
        [sys.executable, "-I", "-S", "-c", probe, str(src)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.strip() == "[]", done.stdout


MODEL_URL = "http://model.example.test:9000/v1"
# Made-up text with the shape of the non-answer the canary once accepted: a
# marker line and two sentences, about 330 characters, holding no answer.
NON_ANSWER = (
    "[unverified]\n"
    "The material supplied with this request does not contain anything that "
    "would let a reader settle the matter that was raised, so the reason for "
    "it has to be treated as unknown at this point. Anything further that "
    "could be offered here would amount to nothing more than a guess and "
    "should be read and weighed with that in mind.\n"
)
ANSWER = "Mercury is the planet closest to the Sun.\n"


def run_install_canary_setup(
    tmp_path: Path,
    marketplace: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
    broken: str | None = None,
) -> tuple[dict[str, object], list[list[str]]]:
    """The real-model run with a faked install and CLI; ``broken`` names the fault."""
    market = tmp_path / "marketplace.json"
    market.write_text(json.dumps(marketplace))
    commands: list[list[str]] = []

    def fake_command(
        command: list[str], env: dict[str, str], cwd: Path, timeout: int
    ) -> str:
        commands.append(command)
        if command[0] == "bash":
            home = Path(env["HOME"])
            for path in (home / ".local/bin/onex", canary.tool_python(home)):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
        elif command[1] == "setup":
            if broken == "setup":
                raise canary.CanaryError(f"command exited 1: {MODEL_URL} refused")
        elif command[1] == "delegate":
            run = Path(command[command.index("--state-root") + 1]) / "runs/one"
            run.mkdir(parents=True)
            if broken == "non_answer":
                (run / "result.txt").write_text(NON_ANSWER)
            elif broken != "answer":
                (run / "result.txt").write_text(ANSWER)
            if broken != "receipt":
                (run / "receipt.json").write_text(
                    json.dumps(
                        {
                            "status": "success",
                            "model": "served-model",
                            "endpoint": "http://elsewhere.example.test/v1"
                            if broken == "endpoint"
                            else MODEL_URL + "/chat/completions",
                        }
                    )
                )
        return "ok\n"

    monkeypatch.setattr(canary, "run_command", fake_command)
    summary = canary.run_canary(
        market,
        tmp_path / "work",
        model_url=MODEL_URL,
        model=None if broken == "no_model" else "served-model",
    )
    return summary, commands


def test_install_canary_setup_runs_setup_and_asks_the_model(
    tmp_path: Path,
    marketplace: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    summary, commands = run_install_canary_setup(tmp_path, marketplace, monkeypatch)
    assert summary["failed_stage"] is None
    assert [entry["stage"] for entry in summary["stages"]] == [
        "install",
        "version",
        "sign_in",
        "setup",
        "answer",
        "receipt",
    ]
    setup = next(c for c in commands if c[1] == "setup")
    assert setup == [
        "onex",
        "setup",
        "--no-interactive",
        "--yes",
        "--workspace",
        str(tmp_path / "work" / "workspace"),
        "--provider",
        "local",
        "--url",
        MODEL_URL,
        "--model",
        "served-model",
    ]
    assert "model.example.test" not in json.dumps(summary)


@pytest.mark.parametrize(
    ("broken", "stage"),
    [
        ("setup", "setup"),
        ("no_model", "setup"),
        ("answer", "answer"),
        ("non_answer", "answer"),
        ("receipt", "receipt"),
        ("endpoint", "receipt"),
    ],
)
def test_install_canary_setup_names_the_failed_stage_and_exits_nonzero(
    tmp_path: Path,
    marketplace: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
    broken: str,
    stage: str,
) -> None:
    summary, _ = run_install_canary_setup(tmp_path, marketplace, monkeypatch, broken)
    assert summary["failed_stage"] == stage
    assert "model.example.test" not in json.dumps(summary)
    monkeypatch.setattr(canary, "run_canary", lambda *_a, **_k: summary)
    argv = ["--marketplace-json", "m.json", "--summary-json", str(tmp_path / "s.json")]
    assert runtime.main(argv) == 1


def test_install_canary_setup_names_why_a_non_answer_failed(
    tmp_path: Path,
    marketplace: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    summary, commands = run_install_canary_setup(
        tmp_path, marketplace, monkeypatch, "non_answer"
    )
    assert summary["failed_stage"] == "answer"
    failed = summary["stages"][-1]
    assert failed["status"] == "failed"
    assert "does not hold the expected answer 'Mercury'" in failed["detail"]
    assert f"{len(NON_ANSWER.strip())} characters" in failed["detail"]
    assert "unknown" not in failed["detail"]
    question = next(c for c in commands if c[1] == "delegate")[-1]
    assert question == canary.REAL_QUESTION
    # The known question itself: Mercury answers this one and not another.
    assert question == (
        "Name the planet that is closest to the Sun, and answer in full, not with a bare word."
    )
    # The word "why" makes the product ask for a cause it was not given.
    assert "why" not in question.lower()


@pytest.mark.parametrize("writes_summary", [True, False])
def test_install_canary_setup_runs_inside_a_clean_container(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, writes_summary: bool
) -> None:
    market = tmp_path / "marketplace.json"
    market.write_text("{}")
    seen: list[list[str]] = []

    def fake_run(
        command: list[str], **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        seen.append(command)
        if not writes_summary:
            return subprocess.CompletedProcess(
                command, 125, "", f"no image {MODEL_URL}"
            )
        mount = next(part for part in command if part.endswith(":/canary/out"))
        out = Path(mount.removesuffix(":/canary/out"))
        (out / "summary.json").write_text(
            json.dumps({"failed_stage": "setup", "stages": []})
        )
        return subprocess.CompletedProcess(command, 1, "", "")

    # The one docker call is node_docker_engine_effect's; fake the process it starts.
    monkeypatch.setattr(handler_docker_engine.subprocess, "run", fake_run)
    summary = canary.run_canary(
        market,
        tmp_path / "work",
        model_url=MODEL_URL,
        container_image="an-image",
        run_container=cli_container_run.run_container_on_engine,
    )
    command = seen[0]
    assert command[:3] == ["docker", "run", "--rm"]
    inner = command[command.index("an-image") + 1 :]
    assert inner[inner.index("--model-url") + 1] == MODEL_URL
    assert "--container-image" not in inner
    assert summary["failed_stage"] == ("setup" if writes_summary else "container")
    assert "model.example.test" not in json.dumps(summary)


def test_container_run_without_a_runner_fails_at_the_container_stage(
    tmp_path: Path,
) -> None:
    market = tmp_path / "marketplace.json"
    market.write_text("{}")
    summary = canary.run_canary(market, tmp_path / "work", container_image="an-image")
    assert summary["failed_stage"] == "container"
    assert "no container runner" in summary["stages"][-1]["detail"]
