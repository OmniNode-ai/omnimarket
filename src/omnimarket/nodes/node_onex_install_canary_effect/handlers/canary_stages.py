# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The install canary's stages: the public install line, run for real in an empty customer home (OMN-19454, OMN-25070).

The nightly canary installs onex with the line omniclaude's marketplace file publishes, signs in with a stored test
sign-in, runs ``onex local init``, points delegation at a loopback stub model and delegates one prompt, then checks the
run files the delegate wrote. Each stage is recorded; the first that fails names the run.

Given a model server address and the model it runs, the run uses that real model in place of the stub: after the sign-in it runs
``onex setup`` unattended, asks one question and checks the receipt. Given a container image as well, the whole run
happens inside a new container of that image.

This module imports only the standard library, so the canary runs under the runner's plain ``python3`` with nothing
of the repository installed. A container run takes its ContainerRunner from the entry point, which builds it on
node_docker_engine_effect. HandlerOnexInstallCanary wraps ``run_canary`` with the contract's typed request and result.
Moved from scripts/ci/install_canary/run_install_canary.py, which the file-shape ruling of 2026-10-01 lets only shrink.
"""

from __future__ import annotations

import json
import os
import platform
import re
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TypedDict
from urllib.parse import urlsplit

PROMPT = "say hello in one word"
MODEL = "canary-stub-model"
# One checkable answer, asked as a full sentence because a bare word is refused by
# delegation's quality check. No "why": it asks for a cause the question does not give.
REAL_QUESTION = (
    "Name the planet that is closest to the Sun, and answer in one full sentence."
)
EXPECTED_ANSWER = "Mercury"
STUB_HOST = "127.0.0.1"
STUB_ROUTE = "/v1/chat/completions"


def loopback_chat_url(port: int) -> str:
    """The chat URL of the loopback model server this run starts on ``port``."""
    return f"http://{STUB_HOST}:{port}{STUB_ROUTE}"


# Runs one removed-after-exit container: (image, volumes, env, command) to (exit code, text). The entry point
# supplies it from node_docker_engine_effect, so this module stays standard library only.
ContainerRunner = Callable[
    [str, tuple[str, ...], tuple[str, ...], tuple[str, ...]], tuple[int, str]
]
CANARY_SOURCE = Path(__file__).resolve().parents[4]
STUB_SERVER = Path(__file__).resolve().parents[1] / "runtime_canary_stub_model.py"


class CanaryError(Exception):
    """A named canary check failed."""


class Stage(TypedDict):
    stage: str
    status: str
    detail: str


def extract_install_hint(marketplace: dict[str, object]) -> str:
    plugins = marketplace.get("plugins")
    if isinstance(plugins, list):
        for plugin in plugins:
            if not isinstance(plugin, dict) or plugin.get("name") != "onex":
                continue
            requires = plugin.get("requires")
            cli = requires.get("onex_cli") if isinstance(requires, dict) else None
            hint = cli.get("install_hint") if isinstance(cli, dict) else None
            if isinstance(hint, str) and hint.strip():
                return hint
    raise CanaryError(
        "install_hint: missing plugins[name=onex].requires.onex_cli.install_hint"
    )


def plant_bad_pin(hint: str) -> str:
    planted, count = re.subn(
        r"(?<![\w.-])omninode-onex>=\d+\.\d+\.\d+(?![\w.+-])",
        "omninode-onex>=999.0.0",
        hint,
    )
    if count == 0 or planted == hint:
        raise CanaryError("plant_bad_pin: no replaceable omninode-onex version floor")
    return planted


# Since onex 0.0.4 every command but --version needs a sign-in (OMN-25070
# amendment 8). The canary stores a test sign-in, valid for an hour, with the
# installed onex's own sign-in store, the way onex login stores one; no account
# or secret is involved, and delegation still answers from the local stub.
STORE_TEST_SIGN_IN = """
from datetime import UTC, datetime, timedelta
from pathlib import Path
import sys
from typing import get_type_hints

from pydantic import SecretStr

from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
    load_sign_in_environments,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
    StoreSignInSession,
)

# The session type the installed store's own save() declares.
ModelSignInSession = get_type_hints(StoreSignInSession.save)["session"]

default, environments = load_sign_in_environments()
env = environments[default]
StoreSignInSession(onex_home=Path(sys.argv[1])).save(
    ModelSignInSession(
        environment=env.name,
        issuer=env.issuer,
        client_id=env.client_id,
        email="canary@example.test",
        subject="canary-subject",
        token_endpoint=env.issuer + "/protocol/openid-connect/token",
        revocation_endpoint=env.issuer + "/protocol/openid-connect/revoke",
        access_token=SecretStr("canary-access"),
        refresh_token=SecretStr("canary-refresh"),
        access_expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
)
"""


def tool_python(home: Path) -> Path:
    """The Python of the omninode-onex tool uv installed into this HOME."""
    return home / ".local/share/uv/tools/omninode-onex/bin/python"


def build_env(home: Path, passthrough: Sequence[str] = ()) -> dict[str, str]:
    # An allowlist also excludes future provider credentials and uv/XDG overrides.
    # `passthrough` names the few variables the install needs from the runner
    # (setup-uv's UV_PYTHON and UV_PYTHON_INSTALL_DIR); each must be set.
    env = {
        "HOME": str(home),
        "PATH": str(home / ".local/bin")
        + os.pathsep
        + os.environ.get("PATH", os.defpath),
    }
    for name in passthrough:
        value = os.environ.get(name)
        if not value:
            raise CanaryError(f"pass-env: {name} is not set in the environment")
        env[name] = value
    return env


def write_bifrost_overrides(home: Path, port: int) -> None:
    path = home / ".omninode/delegation/bifrost_overrides.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "backends:\n"
        + "".join(
            f"  - backend_id: {backend}\n"
            f'    endpoint_url: "{loopback_chat_url(port)}"\n'
            f'    model_name: "{MODEL}"\n'
            for backend in ("local-coder", "local-heavy-reasoning")
        ),
        encoding="utf-8",
    )


def assert_run_artifacts(cwd: Path) -> None:
    """Validate the delegate run files under cwd."""
    runs = [path for path in (cwd / ".onex_state/runs").glob("*") if path.is_dir()]
    if len(runs) != 1:
        raise CanaryError(
            f"run count: expected exactly one directory, found {len(runs)}"
        )
    run = runs[0]
    for name in ("result.txt", "receipt.json", "run.json"):
        if not (run / name).is_file():
            raise CanaryError(f"{name}: missing artifact")
    try:
        result = (run / "result.txt").read_text(encoding="utf-8")
        receipt = json.loads((run / "receipt.json").read_text(encoding="utf-8"))
        request = json.loads((run / "run.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CanaryError(f"artifact read/JSON check: {exc}") from exc
    if "canary-ok" not in result:
        raise CanaryError("result.txt: missing canary-ok")
    if not isinstance(receipt, dict) or receipt.get("status") != "success":
        raise CanaryError("receipt.json status: expected success")
    if receipt.get("model") != MODEL:
        raise CanaryError("receipt.json model: expected canary-stub-model")
    try:
        port = int((cwd.parent / "stub-port").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CanaryError(
            f"stub port: missing or invalid port evidence: {exc}"
        ) from exc
    if not 1 <= port <= 65535:
        raise CanaryError("stub port: outside TCP port range")
    if receipt.get("endpoint") != loopback_chat_url(port):
        raise CanaryError("receipt.json endpoint: does not match stub port and route")
    if not isinstance(request, dict) or request.get("prompt") != PROMPT:
        raise CanaryError("run.json prompt: missing expected prompt text")


def hide_url(text: str, url: str | None) -> str:
    """The text with the model server's address taken out, so no summary names a host."""
    if not url:
        return text
    for part in (url, urlsplit(url).netloc, urlsplit(url).hostname):
        if part:
            text = text.replace(part, "<model-server>")
    return text


def single_run(state_root: Path) -> Path:
    runs = [path for path in (state_root / "runs").glob("*") if path.is_dir()]
    if len(runs) != 1:
        raise CanaryError(
            f"run count: expected exactly one directory, found {len(runs)}"
        )
    return runs[0]


def read_answer(state_root: Path) -> str:
    path = single_run(state_root) / "result.txt"
    answer = path.read_text(encoding="utf-8").strip() if path.is_file() else ""
    if not answer:
        raise CanaryError("answer: result.txt is missing or empty")
    if not re.search(rf"\b{re.escape(EXPECTED_ANSWER)}\b", answer, re.IGNORECASE):
        raise CanaryError(
            f"answer: the reply does not hold the expected answer '{EXPECTED_ANSWER}' to the question asked ({len(answer)} characters)"
        )
    return answer


def check_receipt(state_root: Path, url: str, model: str) -> str:
    """The receipt of the one question: it succeeded, on the model and the server named."""
    path = single_run(state_root) / "receipt.json"
    if not path.is_file():
        raise CanaryError("receipt.json: missing artifact")
    receipt = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(receipt, dict) or receipt.get("status") != "success":
        raise CanaryError("receipt.json status: expected success")
    if receipt.get("model") != model:
        raise CanaryError(f"receipt.json model: expected {model}")
    if urlsplit(str(receipt.get("endpoint"))).netloc != urlsplit(url).netloc:
        raise CanaryError("receipt.json endpoint: not the model server given")
    return f"status=success model={model} endpoint is the model server given"


def run_in_container(
    marketplace_json: Path,
    work: Path,
    image: str,
    model_url: str | None,
    model: str | None,
    plant: bool,
    run_container: ContainerRunner | None,
) -> dict[str, object]:
    """Run the canary inside a new container of ``image`` (Ubuntu with uv) and return its summary."""
    out = Path(tempfile.mkdtemp(prefix="container-", dir=work))
    command = [
        "uv",
        "run",
        "--no-project",
        "--python",
        "3.12",
        "python",
        "-m",
        "omnimarket.nodes.node_onex_install_canary_effect",
        "--marketplace-json",
        "/canary/marketplace.json",
        "--summary-json",
        "/canary/out/summary.json",
    ]
    if model_url:
        command += ["--model-url", model_url]
    if model:
        command += ["--model", model]
    if plant:
        command.append("--plant-bad-pin")
    volumes = (
        f"{CANARY_SOURCE}:/canary/src:ro",
        f"{marketplace_json.resolve()}:/canary/marketplace.json:ro",
        f"{out}:/canary/out",
    )
    error = "the container wrote no summary"
    try:
        if run_container is None:
            raise ValueError("no container runner was given for the container image")
        code, output = run_container(
            image, volumes, ("PYTHONPATH=/canary/src",), tuple(command)
        )
        if code:
            # A failed stage also exits non-zero; the summary then names it.
            error = f"command exited {code}:\n{output}"
    except (ImportError, OSError, ValueError) as exc:
        error = str(exc)
    try:
        summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
        if not isinstance(summary, dict) or "failed_stage" not in summary:
            raise ValueError("summary.json: not a canary summary")
    except (OSError, ValueError):
        summary = {
            "hint": "",
            "plant_bad_pin": plant,
            "platform": f"{platform.system()} {platform.machine()}",
            "stages": [
                {
                    "stage": "container",
                    "status": "failed",
                    "detail": hide_url(error, model_url),
                }
            ],
            "failed_stage": "container",
        }
    return summary


def run_command(
    command: list[str], env: dict[str, str], cwd: Path, timeout: int
) -> str:
    try:
        result = subprocess.run(
            command,
            env=env,
            cwd=cwd,
            timeout=timeout,
            capture_output=True,
            text=True,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise CanaryError(f"command timed out after {timeout}s: {command[0]}") from exc
    output = result.stdout + result.stderr
    if result.returncode:
        raise CanaryError(f"command exited {result.returncode}:\n{output}")
    return output


def _tail(path: Path, limit: int = 2000) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[-limit:]
    except OSError as exc:
        return f"(unreadable: {exc})"


def wait_for_stub(stub: subprocess.Popen[bytes], port_file: Path) -> int:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if stub.poll() is not None:
            raise CanaryError(
                f"stub_start: process exited {stub.returncode}; stub.log:\n"
                + _tail(port_file.with_name("stub.log"))
            )
        if port_file.is_file():
            value = port_file.read_text(encoding="utf-8").strip()
            if value:
                port = int(value)
                if not 1 <= port <= 65535:
                    raise CanaryError("stub_start: invalid port")
                return port
        time.sleep(0.05)
    raise CanaryError(
        "stub_start: port file was not written within 15s; stub.log:\n"
        + _tail(port_file.with_name("stub.log"))
    )


def run_canary(
    marketplace_json: Path,
    work_dir: Path | None = None,
    plant: bool = False,
    pass_env: Sequence[str] = (),
    model_url: str | None = None,
    container_image: str | None = None,
    model: str | None = None,
    run_container: ContainerRunner | None = None,
) -> dict[str, object]:
    """Run every stage in a fresh HOME and return the summary; ``failed_stage`` is None only when all passed."""
    if container_image:
        work = (work_dir or Path(tempfile.mkdtemp(prefix="install-canary-"))).resolve()
        work.mkdir(parents=True, exist_ok=True)
        return run_in_container(
            marketplace_json,
            work,
            container_image,
            model_url,
            model,
            plant,
            run_container,
        )
    stages: list[Stage] = []
    summary: dict[str, object] = {
        "hint": "",
        "plant_bad_pin": plant,
        "platform": f"{platform.system()} {platform.machine()}",
        "stages": stages,
        "failed_stage": None,
    }
    stage = "install"
    stub: subprocess.Popen[bytes] | None = None

    def passed(detail: str) -> None:
        stages.append(
            {
                "stage": stage,
                "status": "passed",
                "detail": hide_url(detail, model_url),
            }
        )

    try:
        work = (work_dir or Path(tempfile.mkdtemp(prefix="install-canary-"))).resolve()
        work.mkdir(parents=True, exist_ok=True)
        home = Path(tempfile.mkdtemp(prefix="home-", dir=work))
        env = build_env(home, pass_env)
        marketplace = json.loads(marketplace_json.read_text(encoding="utf-8"))
        if not isinstance(marketplace, dict):
            raise CanaryError("marketplace: expected a JSON object")
        hint = extract_install_hint(marketplace)
        if plant:
            hint = plant_bad_pin(hint)
        summary.update(hint=hint, work_dir=str(work), home=str(home))
        if any(home.iterdir()):
            raise CanaryError("HOME: must be empty before install")
        output = run_command(["bash", "-c", hint], env, work, 900)
        if not (home / ".local/bin/onex").is_file():
            raise CanaryError("install: onex missing from fresh HOME/.local/bin")
        passed(output)

        stage = "version"
        passed(run_command(["onex", "--version"], env, work, 60))
        stage = "sign_in"
        python = tool_python(home)
        if not python.is_file():
            raise CanaryError(f"sign_in: no installed onex Python at {python}")
        passed(
            run_command(
                [str(python), "-c", STORE_TEST_SIGN_IN, str(home / ".onex")],
                env,
                work,
                120,
            )
            or "stored a test sign-in"
        )
        if model_url:
            stage = "setup"
            if not model:
                raise CanaryError("setup: no model was named for the model server")
            passed(
                run_command(
                    [
                        "onex",
                        "setup",
                        "--no-interactive",
                        "--yes",
                        "--workspace",
                        str(work / "workspace"),
                        "--provider",
                        "local",
                        "--url",
                        model_url,
                        "--model",
                        model,
                    ],
                    env,
                    work,
                    600,
                )
            )
            stage = "answer"
            run_dir = work / "run"
            run_dir.mkdir()  # Refuse reused run artifacts.
            state_root = run_dir / ".onex_state"
            run_command(
                [
                    "onex",
                    "delegate",
                    "--task-type",
                    "research",
                    "--state-root",
                    str(state_root),
                    REAL_QUESTION,
                ],
                env,
                run_dir,
                300,
            )
            passed(read_answer(state_root))
            stage = "receipt"
            passed(check_receipt(state_root, model_url, model))
            return summary
        stage = "local_init"
        output = run_command(["onex", "local", "init"], env, work, 60)
        if "tenant_id" not in output:
            raise CanaryError("local_init: output missing tenant_id")
        passed(output)

        stage = "stub_start"
        port_file = work / "stub-port"
        port_file.unlink(missing_ok=True)
        with (work / "stub.log").open("wb") as log:
            stub = subprocess.Popen(
                [
                    sys.executable,
                    str(STUB_SERVER),
                    "--port",
                    "0",
                    "--port-file",
                    str(port_file),
                ],
                env=env,
                cwd=work,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        port = wait_for_stub(stub, port_file)
        passed(f"port={port}; request counts in {work / 'stub.log'}")
        stage = "overrides"
        write_bifrost_overrides(home, port)
        passed("configured local-coder and local-heavy-reasoning")

        stage = "delegate"
        run_dir = work / "run"
        run_dir.mkdir()  # Refuse reused run artifacts.
        passed(
            run_command(
                [
                    "onex",
                    "delegate",
                    "--task-type",
                    "research",
                    "--state-root",
                    str(run_dir / ".onex_state"),
                    PROMPT,
                ],
                env,
                run_dir,
                300,
            )
        )
        stage = "artifacts"
        assert_run_artifacts(run_dir)
        passed("result, receipt and run checks passed")
    except (CanaryError, OSError, ValueError) as exc:
        stages.append(
            {
                "stage": stage,
                "status": "failed",
                "detail": hide_url(str(exc), model_url),
            }
        )
        summary["failed_stage"] = stage
    finally:
        if stub is not None:
            stub.terminate()
            try:
                stub.wait(timeout=5)
            except subprocess.TimeoutExpired:
                stub.kill()
                stub.wait()
    return summary
