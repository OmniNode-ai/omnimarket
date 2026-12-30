# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Exercise customer commands from an explicitly installed wheel, outside source.

Failure controls: editable import, wrong model/endpoint receipt, missing served
run, unauthenticated dashboard, provisioning on replay, hidden child tools, and
stale tenant readiness. The HTTP model is a protocol fixture, not real inference.
Set ONEX_TEST_CLI and ONEX_TEST_WHEEL to opt in; the resulting artifact survives
both success and failure, and never contains credential values.
"""

from __future__ import annotations

import asyncio
import base64
import configparser
import csv
import email.parser
import hashlib
import importlib.metadata as importlib_metadata
import io
import itertools
import json
import os
import pty
import re
import select
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import threading
import time
import tomllib
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
import pytest
import yaml
from packaging.specifiers import SpecifierSet
from packaging.version import Version

from omnimarket.nodes.node_local_dashboard_serve_effect.bundle import load_pin
from omnimarket.nodes.node_local_dashboard_serve_effect.handlers import (
    handler_local_dashboard_serve as serve,
)
from omnimarket.nodes.node_onex_installer_render_compute.handlers.handler_onex_installer_render import (
    HandlerOnexInstallerRender,
)
from omnimarket.nodes.node_onex_installer_render_compute.models.model_onex_installer import (
    ModelOnexInstallerRequest,
)
from omnimarket.nodes.node_release_candidate_verify_effect.handlers.verifier_installed_content import (
    verify_installed,
)
from omnimarket.nodes.node_release_candidate_verify_effect.models.enum_release_candidate_finding import (
    EnumReleaseCandidateFinding,
)
from omnimarket.nodes.node_release_candidate_verify_effect.models.model_release_candidate_manifest import (
    ModelManifestDashboardBundle,
    ModelManifestDistribution,
    ModelManifestPlugin,
    ModelManifestPluginFile,
    ModelManifestProtectedScript,
    ModelManifestRecordEntry,
    ModelReleaseCandidateManifest,
)
from omnimarket.nodes.node_release_candidate_verify_effect.models.model_release_candidate_overlay import (
    ModelReleaseCandidateOverlay,
)
from omnimarket.nodes.node_release_candidate_verify_effect.models.model_release_candidate_verify_result import (
    ModelReleaseCandidateFinding,
)
from tests.ci.test_omninode_onex_installer_reinstall_omn25070 import UV_ENVIRONMENT
from tests.onex_cli import ONEX_ARGV

pytestmark = pytest.mark.e2e


def test_dashboard_lifecycle_cli_preserves_profile_and_other_process(
    tmp_path: Path,
) -> None:
    cli = Path(sys.executable)
    home = tmp_path / "home"
    home.mkdir()
    environment = {
        "HOME": str(home),
        "PATH": str(cli.parent) + ":/usr/bin:/bin",
        "LANG": "en_US.UTF-8",
    }
    commands: list[dict[str, Any]] = []

    def invoke(*args: str) -> subprocess.CompletedProcess[str]:
        result = _run([*ONEX_ARGV, *args], environment, home, timeout=210)
        commands.append(
            {
                "argv": args,
                "exit_code": result.returncode,
                "stdout": result.stdout,
                "stderr": result.stderr,
            }
        )
        return result

    empty = invoke("dashboard", "status", "--json")
    assert empty.returncode != 0
    assert json.loads(empty.stdout)["status"] == "unavailable"
    assert not list(home.iterdir()), "Status on an empty home created files"
    # OMN-25070: a new install has no identity until its first delegation; the
    # dashboard mints it instead of refusing with "Run onex local init".
    fresh = invoke("dashboard", "start", "--json")
    assert fresh.returncode == 0, fresh.stdout + fresh.stderr
    assert invoke("dashboard", "stop", "--json").returncode == 0
    assert invoke("local", "init", "--json").returncode == 0
    unrelated = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(90)"], env=environment
    )
    try:
        first = invoke("dashboard", "start", "--json")
        assert first.returncode == 0, first.stdout + first.stderr
        process = json.loads(first.stdout)["evidence"]
        database = home / ".omninode" / "delegation" / "delegation.sqlite"
        metadata = home / ".onex" / "dashboard.json"
        snapshot = (
            database.stat().st_mtime_ns,
            database.read_bytes(),
            metadata.read_bytes(),
        )
        status = invoke("dashboard", "status", "--json")
        assert status.returncode == 0, status.stdout + status.stderr
        assert snapshot == (
            database.stat().st_mtime_ns,
            database.read_bytes(),
            metadata.read_bytes(),
        ), "Status mutated credential metadata"
        repeated = invoke("dashboard", "start", "--json")
        assert repeated.returncode == 0
        assert json.loads(repeated.stdout)["evidence"]["pid"] == process["pid"]
        assert metadata.read_bytes() == snapshot[2]
        stopped = invoke("dashboard", "stop", "--json")
        assert stopped.returncode == 0, stopped.stdout + stopped.stderr
        assert unrelated.poll() is None
        assert invoke("dashboard", "status", "--json").returncode != 0
    finally:
        # Direct owner cleanup also works while the CLI under test is red.
        _run(
            [
                str(cli),
                "-c",
                "from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_dashboard import HandlerSetupDashboard; HandlerSetupDashboard().stop()",
            ],
            environment,
            home,
            timeout=20,
        )
        unrelated.terminate()
        unrelated.wait(timeout=5)
        (tmp_path / "dashboard-cli.json").write_text(json.dumps(commands, indent=2))


def _run(
    command: list[str], environment: dict[str, str], cwd: Path, timeout: int = 90
) -> subprocess.CompletedProcess[str]:
    with subprocess.Popen(
        command,
        env=environment,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    ) as child:
        try:
            stdout, stderr = child.communicate(timeout=timeout)
        finally:
            if child.poll() is None:
                os.killpg(child.pid, signal.SIGKILL)
                child.wait(timeout=10)
    return subprocess.CompletedProcess(command, child.returncode, stdout, stderr)


@pytest.mark.release_proof
@pytest.mark.parametrize("existing_profile", [False, True])
def test_built_package_setup_delegation_dashboard_journey(
    tmp_path: Path, existing_profile: bool
) -> None:
    executable = os.environ.get("ONEX_TEST_CLI")
    artifact_wheel = os.environ.get("ONEX_TEST_WHEEL")
    if not executable or not artifact_wheel:
        if os.environ.get("ONEX_E2E_REQUIRE_COMPLETE") == "1":
            pytest.fail("Packaged journey requires ONEX_TEST_CLI and ONEX_TEST_WHEEL")
        pytest.skip("Packaged journey requires ONEX_TEST_CLI and ONEX_TEST_WHEEL")
    cli, wheel = Path(executable).resolve(), Path(artifact_wheel).resolve()
    assert cli.is_file()
    assert wheel.is_file()
    home, workspace = tmp_path / "home", tmp_path / "workspace"
    home.mkdir()
    workspace.mkdir()
    preserved = home / ".claude" / "settings.json"
    if existing_profile:
        preserved.parent.mkdir()
        preserved.write_text(
            json.dumps({"permissions": {"allow": ["Read"]}, "customer_owned": "keep"})
        )
    preserved_bytes = preserved.read_bytes() if existing_profile else None
    tools = tmp_path / "tool-sentinels"
    tools.mkdir()
    trace = tmp_path / "tool-processes.txt"
    for name in ("git", "ollama"):
        sentinel = tools / name
        sentinel.write_text(
            '#!/bin/sh\nprintf "%s\\n" "$0 $*" >> "$ONEX_TEST_TOOL_TRACE"\n'
            'if [ "$1" = "--onex-test-trace-control" ]; then exit 0; fi\nexit 127\n'
        )
        sentinel.chmod(0o700)
    environment = {
        "HOME": str(home),
        "PATH": str(tools) + ":" + str(cli.parent) + ":/usr/bin:/bin",
        "ONEX_STATE_DIR": str(tmp_path / "state"),
        "ONEX_TEST_TOOL_TRACE": str(trace),
        "LANG": "en_US.UTF-8",
    }
    control = _run(
        [str(tools / "git"), "--onex-test-trace-control"], environment, workspace
    )
    assert control.returncode == 0
    assert "--onex-test-trace-control" in trace.read_text()
    trace.write_text("")
    artifact = tmp_path / "packaged-journey.json"
    artifact.write_text(
        json.dumps(
            {
                "outcome": "failed",
                "phase": "installed-wheel-verification",
                "model_evidence": "protocol fixture only",
            },
            indent=2,
        )
    )
    packages: dict[str, Any] = {}
    wheels = {"omnimarket": wheel}
    for distribution, variable in (
        ("omnibase_core", "ONEX_TEST_CORE_WHEEL"),
        ("omniclaude", "ONEX_TEST_CLAUDE_WHEEL"),
    ):
        value = os.environ.get(variable)
        assert value, f"Packaged customer journey requires {variable}"
        wheels[distribution] = Path(value).resolve()
    for distribution, package_wheel in wheels.items():
        assert package_wheel.is_file(), f"Missing wheel for {distribution}"
        installed = _run(
            [
                str(cli.parent / "python"),
                "-c",
                "import json,pathlib,importlib.metadata as m,importlib,sys,zipfile; "
                "name=sys.argv[2];d=m.distribution('omninode-claude' if name=='omniclaude' else name);module=importlib.import_module(name); "
                "z=zipfile.ZipFile(sys.argv[1]);names=[n for n in z.namelist() if n.startswith(name+'/') and not n.endswith('/')]; "
                "matches=all(d.locate_file(n).read_bytes()==z.read(n) for n in names); "
                "print(json.dumps({'version':d.version,'source':str(pathlib.Path(module.__file__).resolve()),'direct_url':d.read_text('direct_url.json'),'wheel_matches':matches,'files_checked':len(names)}))",
                str(package_wheel),
                distribution,
            ],
            environment,
            workspace,
        )
        assert installed.returncode == 0, installed.stderr
        package = json.loads(installed.stdout)
        assert "/site-packages/" in package["source"], package
        direct = json.loads(package["direct_url"] or "{}")
        assert not direct.get("dir_info", {}).get("editable"), package
        assert package["files_checked"] > 0
        assert package["wheel_matches"], (
            f"Installed {distribution} differs from supplied wheel"
        )
        package["wheel_sha256"] = hashlib.sha256(package_wheel.read_bytes()).hexdigest()
        packages[distribution] = package
    model = "customer-model-not-in-any-registry:fixture"
    requests: list[dict[str, Any]] = []

    class ModelServer(BaseHTTPRequestHandler):
        def log_message(self, *_: object) -> None:
            return

        def respond(self, body: dict[str, Any]) -> None:
            raw = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/v1/models":
                self.respond({"object": "list", "data": [{"id": model}]})
            else:
                self.send_error(404)

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            requests.append({"path": self.path, "model": body.get("model")})
            if self.path != "/v1/chat/completions" or body.get("model") != model:
                self.send_error(400)
                return
            # The readiness probe asks for hello; the normal task needs an
            # answer to its own question rather than that probe response.
            answer = "hello"
            if any(
                message.get("role") == "user"
                and "named connections" in str(message.get("content", "")).lower()
                for message in body.get("messages", [])
            ):
                answer = (
                    "### ANSWER\nNamed connections bind each endpoint to its own credential "
                    "and selected models. A key is resolved only for its configured "
                    "server. Separate identities prevent one endpoint from "
                    "overwriting another server's configuration. The default "
                    "selection chooses the exact named route while retaining "
                    "unrelated registrations."
                )
            self.respond(
                {
                    "id": "fixture-completion",
                    "object": "chat.completion",
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": answer,
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 17,
                        "completion_tokens": 1,
                        "total_tokens": 18,
                    },
                }
            )

    server = ThreadingHTTPServer(("127.0.0.1", 0), ModelServer)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    endpoint = f"http://127.0.0.1:{server.server_port}"
    evidence: dict[str, Any] = {
        "packages": packages,
        "existing_profile": existing_profile,
        "tool_trace_scope": "PATH-resolved git and ollama children; absolute executable paths are outside this sentinel trace",
        "model_evidence": "HTTP protocol fixture, not actual model proof",
        "commands": [],
        "outcome": "failed",
    }
    artifact = tmp_path / "packaged-journey.json"

    def invoke(*args: str, timeout: int = 90) -> subprocess.CompletedProcess[str]:
        result = _run([str(cli), *args], environment, workspace, timeout)
        evidence["commands"].append(
            {
                "argv": list(args),
                "exit_code": result.returncode,
                "stdout": result.stdout,
                "stderr": result.stderr,
            }
        )
        artifact.write_text(json.dumps(evidence, indent=2))
        return result

    try:
        assets = _run(
            [
                str(cli.parent / "python"),
                "-c",
                "import importlib.metadata as m,json,pathlib; e=tuple(m.entry_points(group='onex.claude',name='customer_assets')); assert len(e)==1; a=e[0].load()();p=pathlib.Path(a['marketplace']);print(json.dumps({'marketplace':str(p),'manifest_present':(p/'.claude-plugin'/'marketplace.json').is_file()}))",
            ],
            environment,
            workspace,
        )
        assert assets.returncode == 0, assets.stderr
        bundle = json.loads(assets.stdout)
        assert bundle["manifest_present"]
        assert "/site-packages/" in bundle["marketplace"]
        evidence["claude_local_bundle"] = bundle
        restricted = invoke("models", "only", "local")
        assert restricted.returncode == 0, restricted.stdout + restricted.stderr
        discovered = invoke("models", "discover", "--url", endpoint, "--json")
        assert discovered.returncode == 0, discovered.stderr
        assert json.loads(discovered.stdout)["models"] == [model]
        setup_args = (
            "setup",
            "--no-interactive",
            "--yes",
            "--json",
            "--workspace",
            str(workspace),
            "--component",
            "delegation",
            "--component",
            "dashboard",
            "--connection",
            "fixture-server",
            "--provider",
            "local",
            "--model",
            model,
            "--url",
            endpoint,
        )
        first = invoke(*setup_args, timeout=240)
        assert first.returncode == 0, first.stdout + first.stderr
        journal = json.loads(first.stdout)
        observations = {item["step"]: item for item in journal["observations"]}
        assert observations["models"]["status"] == "success"
        assert observations["dashboard"]["status"] == "success"
        tui_status = _run(
            [
                str(cli.parent / "python"),
                "-c",
                "import asyncio; from omnimarket.nodes.node_onex_setup_effect.cli_tui import load_status; "
                "print(asyncio.run(load_status()).model_dump_json())",
            ],
            environment,
            workspace,
        )
        assert tui_status.returncode == 0, tui_status.stderr
        evidence["tui_status"] = json.loads(tui_status.stdout)
        assert evidence["tui_status"]["models"] == 1, (
            "The TUI footer lost the named model setup just configured"
        )
        delegated = invoke(
            "delegate",
            "Explain why named connections keep model endpoints independent.",
            "--bus",
            "inmemory",
            "--locus",
            "in-process",
            "--criteria",
            "response_non_empty",
            "--criteria",
            "concise",
            "--criteria",
            "final_artifact_only",
            "--criteria-mode",
            "replace-task-class",
            "--json",
        )
        assert delegated.returncode == 0, delegated.stdout + delegated.stderr
        terminal = json.loads(delegated.stdout)
        receipt_paths = list((tmp_path / "state" / "runs").glob("*/receipt.json"))
        assert receipt_paths, "Setup produced no canonical delegation receipt"
        receipts = [json.loads(path.read_text()) for path in receipt_paths]
        accepted = [
            receipt for receipt in receipts if receipt.get("status") == "success"
        ]
        assert accepted, receipts
        receipt = next(row for row in accepted if row["run_id"] == terminal["run_id"])
        result = receipt["receipt"]["result"]
        assert result["model_name"] == model
        assert receipt["endpoint"].startswith(endpoint)
        assert requests
        assert all(row["model"] == model for row in requests)
        correlation = receipt["correlation_id"]
        dashboard = observations["dashboard"]["evidence"]
        # Read the credential through the canonical store in the installed process.
        # It is only sent to the loopback server, never included in the artifact.
        readback = _run(
            [
                str(cli.parent / "python"),
                "-c",
                "import asyncio; from omnimarket.inference.local_byok_credential_adapter import LocalByokCredentialStore; "
                "print(asyncio.run(LocalByokCredentialStore().get_secret('setup.dashboard.session')) or '')",
            ],
            environment,
            workspace,
        )
        assert readback.returncode == 0
        assert readback.stdout.strip()
        token = readback.stdout.strip()
        with httpx.Client(trust_env=False, timeout=15) as client:
            assert client.get(dashboard["url"] + "/projections").status_code == 401
            headers = {"authorization": "Bearer " + token}
            listing = client.get(dashboard["url"] + "/projections", headers=headers)
            assert listing.status_code == 200
            assert listing.json()["tenant"] == result["tenant_id"]
            topic = "onex.snapshot.projection.delegation.decisions.v1"
            served = client.get(
                dashboard["url"] + "/projection/" + quote(topic, safe=""),
                params={"correlation_id": correlation},
                headers=headers,
            )
            assert served.status_code == 200, served.text
            assert any(
                row.get("correlation_id") == correlation
                for row in served.json()["rows"]
            ), served.text
            evidence["served_projection"] = served.json()
        before = (home / ".onex" / "setup.json").read_bytes()
        before_requests = len(requests)
        repeated = invoke(*setup_args, timeout=90)
        assert repeated.returncode == 0, repeated.stdout + repeated.stderr
        assert (home / ".onex" / "setup.json").read_bytes() == before
        assert len(requests) == before_requests, "No-op setup repeated model inference"
        assert all(
            not row["changed"] for row in json.loads(repeated.stdout)["observations"]
        )
        profile_source = tmp_path / "saved-plan.json"
        verify_plan = dict(journal["plan"])
        verify_plan["action"] = "verify"
        profile_source.write_text(json.dumps(verify_plan))
        imported = invoke(
            "config", "import", str(profile_source), "--name", "customer", "--json"
        )
        assert imported.returncode == 0, imported.stdout + imported.stderr
        exported = invoke("config", "export", "--profile", "customer")
        assert exported.returncode == 0, exported.stdout + exported.stderr
        exported_file = tmp_path / "exported-profile.json"
        exported_file.write_text(exported.stdout)
        checked = invoke(
            "setup", "--plan", str(exported_file), "--json", "--no-interactive"
        )
        assert checked.returncode == 0, checked.stdout + checked.stderr
        assert all(
            not row["changed"] for row in json.loads(checked.stdout)["observations"]
        )
        assert len(requests) == before_requests, (
            "Profile verification made an inference request"
        )
        if preserved_bytes is not None:
            assert preserved.read_bytes() == preserved_bytes
        assert token not in artifact.read_text()
        assert token in artifact.read_text() + token, "Secret detector positive control"

        tool_calls = trace.read_text().splitlines()
        assert not any(
            "ollama " in call
            or any(
                "git " + operation in call
                for operation in ("clone", "fetch", "checkout")
            )
            for call in tool_calls
        ), tool_calls
        evidence["path_tool_calls"] = tool_calls
        evidence["path_tool_trace_control"] = (
            "git sentinel recorded the deliberately invoked control"
        )
        evidence.update(
            outcome="passed", run_id=receipt["run_id"], correlation_id=correlation
        )
    finally:
        # The installed lifecycle verifies the recorded PID before stopping it.
        stopped = _run(
            [
                str(cli.parent / "python"),
                "-c",
                "from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_dashboard import HandlerSetupDashboard; HandlerSetupDashboard().stop()",
            ],
            environment,
            workspace,
            timeout=20,
        )
        evidence["dashboard_stop_exit"] = stopped.returncode
        evidence["model_requests"] = requests
        artifact.write_text(json.dumps(evidence, indent=2))
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)


@pytest.mark.parametrize("changed_tenant", [True, False])
def test_dashboard_observation_rejects_changed_current_tenant(
    tmp_path: Path, changed_tenant: bool
) -> None:
    """A still-live server for the previous identity is not current readiness."""
    from omnimarket.inference.local_byok_credential_adapter import (
        LocalByokCredentialStore,
    )
    from omnimarket.local_deployment.tenant_identity import mint_local_tenant_identity
    from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_dashboard import (
        HandlerSetupDashboard,
        _stamp,
    )
    from omnimarket.nodes.node_onex_setup_effect.models.model_setup_dashboard_process import (
        ModelSetupDashboardProcess,
    )
    from omnimarket.nodes.node_onex_setup_effect.models.model_setup_plan import (
        ModelSetupPlan,
    )

    store = LocalByokCredentialStore(db_path=tmp_path / "current.sqlite")
    current = mint_local_tenant_identity(db_path=store.db_path)
    old = mint_local_tenant_identity(db_path=tmp_path / "old.sqlite")
    assert current.tenant_uuid != old.tenant_uuid
    served_tenant = old if changed_tenant else current
    asyncio.run(store.set_secret("test.dashboard.token", "test-secret"))

    class PreviousDashboard(BaseHTTPRequestHandler):
        def log_message(self, *_: object) -> None:
            return

        def do_GET(self) -> None:
            # A current dashboard names the protocol it serves (OMN-25070).
            body = json.dumps(
                {
                    "tenant": str(served_tenant.tenant_uuid),
                    "dashboard_protocol": serve.DASHBOARD_PROTOCOL,
                    "dashboard_pages": load_pin().version,
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), PreviousDashboard)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        handler = HandlerSetupDashboard(onex_home=tmp_path, store=store)
        stamp = _stamp(os.getpid())
        assert stamp
        handler._write(
            ModelSetupDashboardProcess(
                pid=os.getpid(),
                process_stamp=stamp,
                url=f"http://127.0.0.1:{server.server_port}",
                credential_ref="test.dashboard.token",
                tenant_id=str(served_tenant.tenant_uuid),
            )
        )
        snapshot = (store.db_path.read_bytes(), store.db_path.stat().st_mtime_ns)
        observation = handler.observe(
            ModelSetupPlan(workspace=tmp_path, components=("dashboard",))
        )
        if changed_tenant:
            assert observation.status != "success", (
                "Previous tenant still passed readiness"
            )
        else:
            assert observation.status == "success", observation
        assert snapshot == (
            store.db_path.read_bytes(),
            store.db_path.stat().st_mtime_ns,
        ), "Observation mutated the credential store"
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)


def _console_scripts(prefix: Path) -> set[str]:
    """Every console script a distribution installed at `prefix` declares."""
    site = next(prefix.glob("lib/python*/site-packages"))
    return {
        entry.name
        for dist in importlib_metadata.distributions(path=[str(site)])
        for entry in dist.entry_points
        if entry.group == "console_scripts"
    }


def _resolved_on_path(path: str, names: set[str], cwd: Path) -> set[str]:
    """The names a shell with PATH=`path` resolves to a command."""
    resolved = set()
    for name in sorted(names):
        done = _run(
            ["/bin/sh", "-c", 'command -v "$1"', "sh", name], {"PATH": path}, cwd
        )
        # `command -v` also answers for shell builtins and keywords, whatever PATH is;
        # only a path counts as resolved through PATH.
        if done.returncode == 0 and done.stdout.strip().startswith("/"):
            resolved.add(name)
    return resolved


@pytest.mark.release_proof
def test_customer_launchers_only(tmp_path: Path) -> None:
    """AC2: `uv tool install omninode-onex` puts exactly onex on PATH.

    Opt in with ONEX_TEST_ONEX_WHEEL (the built omninode-onex wheel); the
    distributions it pins resolve from PyPI. The control installs omnibase-core
    the same way: it must expose launchers of its own, which shows the
    bin-directory read can see an extra launcher, and no onex, because since the
    2026-11-25 amendment only omninode-onex declares onex.
    """
    supplied = os.environ.get("ONEX_TEST_ONEX_WHEEL")
    if not supplied:
        if os.environ.get("ONEX_E2E_REQUIRE_COMPLETE") == "1":
            pytest.fail("Customer launcher check requires ONEX_TEST_ONEX_WHEEL")
        pytest.skip("Customer launcher check requires ONEX_TEST_ONEX_WHEEL")
    wheel = Path(supplied).resolve()
    assert wheel.is_file()
    uv = os.environ.get("ONEX_TEST_UV") or "uv"

    def install(target: str, name: str) -> tuple[set[str], Path]:
        root = tmp_path / name
        home, tools, bin_dir = root / "home", root / "tools", root / "bin"
        for directory in (home, tools, bin_dir):
            directory.mkdir(parents=True)
        environment = {
            "HOME": str(home),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "UV_TOOL_DIR": str(tools),
            "UV_TOOL_BIN_DIR": str(bin_dir),
        }
        installed = _run(
            [
                uv,
                "tool",
                "install",
                "--python",
                "3.12",
                "--no-build",
                "--find-links",
                str(wheel.parent),
                target,
            ],
            environment,
            root,
            timeout=900,
        )
        assert installed.returncode == 0, installed.stderr
        return {entry.name for entry in bin_dir.iterdir()}, bin_dir

    version = wheel.name.split("-")[1]
    launchers, bin_dir = install(f"omninode-onex=={version}", "customer")
    assert launchers == {"onex"}, launchers
    # Through PATH, as a customer's shell finds commands: of every console script
    # the installed distributions declare, the install's PATH entry resolves onex only.
    declared = _console_scripts(bin_dir.parent / "tools" / "omninode-onex")
    assert declared - {"onex"}, "no other console script to keep off PATH"
    assert _resolved_on_path(str(bin_dir), declared, tmp_path) == {"onex"}
    ran = _run(
        [str(bin_dir / "onex"), "--version"],
        {
            "HOME": str(tmp_path / "customer" / "home"),
            "PATH": "/usr/bin:/bin",
            "LANG": "en_US.UTF-8",
        },
        tmp_path,
    )
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout.startswith("onex version "), ran.stdout
    # --help loads every command's entry point; --version alone does not.
    listed = _run(
        [str(bin_dir / "onex"), "--help"],
        {
            "HOME": str(tmp_path / "customer" / "home"),
            "PATH": "/usr/bin:/bin",
            "LANG": "en_US.UTF-8",
        },
        tmp_path,
    )
    assert listed.returncode == 0, listed.stdout + listed.stderr

    control, control_bin = install("omnibase-core", "control")
    assert control, control
    assert "onex" not in control, control
    # The PATH read sees launchers when there are some.
    assert _resolved_on_path(str(control_bin), control, tmp_path) == control


# --------------------------------------------------------------------------
# OMN-25070 AC1: the guide's install line builds nothing and never calls git.
#
# The line exactly as the install guide prints it on its /docs/install page.
_AC1_GUIDE_LINE = "uv tool install --python 3.12 --no-build omninode-onex"
# The published page the line is read from on the launch platforms; without it
# the test falls back to _AC1_GUIDE_LINE, which a complete run refuses.
_AC1_GUIDE_URL_ENV = "ONEX_TEST_GUIDE_URL"
_AC1_GUIDE_PATTERN = re.compile(
    # The package name, with or without "@latest" (OMN-21261 2026-12-20a: the
    # page prints it without since 2026-12-13), and never a longer name or a pin.
    r"uv tool install [^<>\"'\n\\]*--no-build[^<>\"'\n\\]*omninode-onex(?:@latest)?(?![\w.@=-])"
)
# A transitive dependency that nothing in the closure caps or pins (read on
# omninode-onex 0.0.4: python-dateutil needs six, unbounded). If a release ever
# caps it, the control below stops reaching the stub and fails saying so.
_AC1_SOURCE_ONLY = "six"


def _ac1_guide_line_in(page: str) -> str:
    """The one --no-build install line the guide page shows; any other count fails."""
    found = sorted(set(_AC1_GUIDE_PATTERN.findall(page)))
    if len(found) != 1:
        raise AssertionError(
            f"the guide page shows {len(found)} --no-build install lines: {found}"
        )
    return found[0]


def _ac1_guide_line() -> str:
    """The guide's install line as the published page prints it."""
    url = os.environ.get(_AC1_GUIDE_URL_ENV)
    if not url:
        if os.environ.get("ONEX_E2E_REQUIRE_COMPLETE") == "1":
            pytest.fail(
                f"AC1 runs the line the guide page prints; set {_AC1_GUIDE_URL_ENV}"
            )
        return _AC1_GUIDE_LINE
    with urllib.request.urlopen(url, timeout=30) as response:
        page = response.read().decode("utf-8", "replace")
    return _ac1_guide_line_in(page)


def test_ac1_guide_line_is_read_from_the_page() -> None:
    """The extraction finds the one --no-build line and refuses none or two."""
    page = (
        "<pre>uv tool install omninode-onex@latest</pre>"
        f"<pre>{_AC1_GUIDE_LINE}</pre>"
        f'<script>self.push("{_AC1_GUIDE_LINE}\\n")</script>'
    )
    assert _ac1_guide_line_in(page) == _AC1_GUIDE_LINE
    with pytest.raises(AssertionError):
        _ac1_guide_line_in("<pre>uv tool install omninode-onex@latest</pre>")
    with pytest.raises(AssertionError):
        _ac1_guide_line_in(page.replace("--python 3.12", "--python 3.13", 1))
    # The older "@latest" form is still one line, and a longer package name or a
    # pinned version is not the guide's line at all.
    latest = f"{_AC1_GUIDE_LINE}@latest"
    assert _ac1_guide_line_in(f"<pre>{latest}</pre>") == latest
    with pytest.raises(AssertionError):
        _ac1_guide_line_in(f"<pre>{_AC1_GUIDE_LINE}-extra</pre>")
    with pytest.raises(AssertionError):
        _ac1_guide_line_in(f"<pre>{_AC1_GUIDE_LINE}==1.0</pre>")


def _ac1_source_only_release(links: Path, name: str, sentinel: Path) -> None:
    """A newer `name` published only as a source distribution.

    Its build backend writes `sentinel` and fails, so any build of it shows.
    """
    source = links.parent / "sdist-src" / f"{name}-99.0.0"
    (source / "backend").mkdir(parents=True)
    (source / "pyproject.toml").write_text(
        '[build-system]\nrequires = []\nbuild-backend = "stub_backend"\n'
        'backend-path = ["backend"]\n'
        f'[project]\nname = "{name}"\nversion = "99.0.0"\n'
    )
    (source / "backend" / "stub_backend.py").write_text(
        "import pathlib\n"
        "def _called(*args, **kwargs):\n"
        f"    pathlib.Path({str(sentinel)!r}).write_text('called')\n"
        "    raise SystemExit('the stub build backend was invoked')\n"
        "build_wheel = build_sdist = _called\n"
        "get_requires_for_build_wheel = get_requires_for_build_sdist = _called\n"
        "prepare_metadata_for_build_wheel = _called\n"
    )
    with tarfile.open(links / f"{name}-99.0.0.tar.gz", "w:gz") as archive:
        archive.add(source, arcname=source.name)


def _with_build_number(filename: str) -> str:
    """The same wheel filename with build number 1.

    When PyPI holds the candidate's version too, pip takes PyPI's copy over an equal one
    in --find-links. A build number ranks the candidate above it, so the candidate is
    what gets installed and judged.
    """
    name, version, *tags = filename.split("-")
    assert len(tags) == 3, f"not a wheel filename without a build number: {filename}"
    return "-".join([name, version, "1", *tags])


def _files_differing_from_wheel(prefix: Path, wheel: Path) -> list[str]:
    """Files of `wheel` that are missing or differ in the environment at `prefix`.

    The version in a dist-info cannot tell the candidate from a release of the
    same version on PyPI; the bytes can.
    """
    site = next(prefix.glob("lib/python*/site-packages"))
    with zipfile.ZipFile(wheel) as archive:
        record = next(n for n in archive.namelist() if n.endswith(".dist-info/RECORD"))
        rows = list(csv.reader(io.StringIO(archive.read(record).decode())))
    differing = []
    for path, digest, _ in rows:
        if not digest or path.split("/")[0].endswith(".dist-info"):
            continue
        installed = site / path
        actual = (
            "sha256="
            + base64.urlsafe_b64encode(hashlib.sha256(installed.read_bytes()).digest())
            .rstrip(b"=")
            .decode()
            if installed.is_file()
            else None
        )
        if actual != digest:
            differing.append(path)
    return differing


@pytest.mark.release_proof
def test_no_git_install(tmp_path: Path) -> None:
    """AC1: the guide's line, as printed, installs only published wheels.

    Into an empty HOME with no UV_NO_BUILD, it never calls git, leaves no .git
    directory and gives an onex that runs. A newer release of a transitive
    dependency published only as a source distribution is installed from a
    wheel instead, or the line stops naming it. The control, the same line
    without --no-build, reaches that release's build backend and fails.

    Opt in with ONEX_TEST_ONEX_WHEEL (the candidate omninode-onex wheel); the
    rest of the closure comes from PyPI. Run on each launch platform by
    .github/workflows/onex-installer.yml.
    """
    supplied = os.environ.get("ONEX_TEST_ONEX_WHEEL")
    if not supplied:
        if os.environ.get("ONEX_E2E_REQUIRE_COMPLETE") == "1":
            pytest.fail("The no-git install check requires ONEX_TEST_ONEX_WHEEL")
        pytest.skip("The no-git install check requires ONEX_TEST_ONEX_WHEEL")
    wheel = Path(supplied).resolve()
    assert wheel.is_file()
    uv = shutil.which(os.environ.get("ONEX_TEST_UV") or "uv")
    assert uv, "uv is needed to run the guide's line"

    links = tmp_path / "links"
    links.mkdir()
    # The candidate and the wheels built beside it, which it may pin before
    # they are on PyPI; every other distribution comes from PyPI.
    clean_links = tmp_path / "clean-links"
    clean_links.mkdir()
    for built_wheel in wheel.parent.glob("*.whl"):
        shutil.copy2(built_wheel, links / built_wheel.name)
        shutil.copy2(built_wheel, clean_links / built_wheel.name)
    built = tmp_path / "BUILD_BACKEND_CALLED"
    _ac1_source_only_release(links, _AC1_SOURCE_ONLY, built)
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    git_calls = tmp_path / "GIT_CALLED"
    git = stubs / "git"
    git.write_text(f'#!/bin/sh\necho "$@" >> "{git_calls}"\nexit 1\n')
    git.chmod(0o755)
    # Control: git reached through the same PATH lands in the stub.
    probe = _run(
        ["/bin/sh", "-c", "git --version"],
        {"PATH": f"{stubs}{os.pathsep}/usr/bin:/bin", "HOME": str(tmp_path)},
        tmp_path,
    )
    assert probe.returncode != 0, probe.stdout
    assert git_calls.read_text().strip() == "--version", "the git stub is not on PATH"
    git_calls.unlink()

    def run_line(
        line: str, name: str, index: Path = links
    ) -> tuple[subprocess.CompletedProcess[str], Path]:
        home = tmp_path / name
        home.mkdir()
        argv = shlex.split(line)
        assert argv[0] == "uv", line
        environment = {
            "HOME": str(home),
            "PATH": f"{stubs}{os.pathsep}{Path(uv).parent}{os.pathsep}"
            + os.environ.get("PATH", "/usr/bin:/bin"),
            "LANG": "C.UTF-8",
        }
        done = _run(
            [uv, *argv[1:], "--find-links", str(index)],
            environment,
            home,
            timeout=900,
        )
        return done, home

    candidate_version = wheel.name.split("-")[1]
    # The guide's line names omninode-onex, with or without @latest; either way
    # uv installs the newest release on PyPI or in --find-links alike, so a PyPI
    # release newer than the candidate would be installed in its place. The tested
    # line pins the candidate's version instead, and the files are compared with
    # the candidate wheel below.
    guide_line = _ac1_guide_line()
    package = re.search(r"omninode-onex(?:@latest)?$", guide_line)
    assert package, guide_line
    tested_line = guide_line[: package.start()] + f"omninode-onex=={candidate_version}"
    guide, home = run_line(tested_line, "guide")
    assert not git_calls.exists(), git_calls.read_text()
    assert not built.exists(), "the guide's line built a source distribution"
    repositories = [p for p in home.rglob(".git") if p.is_dir()]
    assert not repositories, repositories
    if guide.returncode != 0:
        # AC1 allows stopping with the source-only dependency named. The line
        # must still give an onex that runs, which a run from the same index
        # without the source-only release shows.
        assert _AC1_SOURCE_ONLY in guide.stdout + guide.stderr, guide.stderr[-2000:]
        guide, home = run_line(tested_line, "guide-clean", clean_links)
        assert guide.returncode == 0, guide.stderr[-2000:]
        assert not git_calls.exists(), git_calls.read_text()
        assert not [p for p in home.rglob(".git") if p.is_dir()]
    tools = home / ".local" / "share" / "uv" / "tools" / "omninode-onex"
    assert list(tools.rglob(f"omninode_onex-{candidate_version}.dist-info")), (
        f"the guide's line did not install the candidate {candidate_version}"
    )
    assert _files_differing_from_wheel(tools, wheel) == [], (
        "the guide's line installed files that are not the candidate's"
    )
    installed = sorted(p.name for p in tools.rglob(f"{_AC1_SOURCE_ONLY}-*.dist-info"))
    assert installed, f"{_AC1_SOURCE_ONLY} is not in the closure; pick another"
    assert all("-99.0.0." not in name for name in installed), installed
    onex = home / ".local" / "bin" / "onex"
    ran = _run(
        [str(onex), "--version"],
        {"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8"},
        home,
    )
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout.startswith("onex version "), ran.stdout

    control_line = tested_line.replace(" --no-build", "")
    assert control_line != tested_line
    control, _ = run_line(control_line, "control")
    assert built.exists(), (
        f"the control never reached {_AC1_SOURCE_ONLY} 99.0.0's build backend: "
        + control.stderr[-2000:]
    )
    assert control.returncode != 0, control.stdout
    assert not git_calls.exists(), git_calls.read_text()


# --------------------------------------------------------------------------
# OMN-25070 AC3: one customer package, through uv and through pipx.
#
# The candidate manifest is built from the candidate wheels themselves (each
# wheel's sha256, RECORD and entry points) and checked against the installed
# environment by the M13 candidate checker (node_release_candidate_verify_effect),
# plus the launcher owner, the == pins and the "no code of its own" rules here.
_AC3_ALLOWLIST = {"onex"}


def _ac3_record_hex(value: str) -> str:
    if not value.startswith("sha256="):
        return ""
    digest = value.removeprefix("sha256=")
    return base64.urlsafe_b64decode(digest + "=" * (-len(digest) % 4)).hex()


class _CaseKeptConfigParser(configparser.ConfigParser):
    """A ConfigParser that keeps the case of option names (entry point names are case-sensitive)."""

    def optionxform(self, optionstr: str) -> str:
        return optionstr


def _ac3_wheel_facts(
    wheel: Path,
) -> tuple[str, str, str, list[tuple[str, str]], dict[str, dict[str, str]], list[str]]:
    """Name, version, dist-info dir, RECORD lines, entry points and Requires-Dist of a wheel."""
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        info = next(n.split("/")[0] for n in names if n.endswith(".dist-info/METADATA"))
        metadata = email.parser.Parser().parsestr(
            archive.read(f"{info}/METADATA").decode()
        )
        record = [
            (row[0], _ac3_record_hex(row[1]))
            for row in csv.reader(io.StringIO(archive.read(f"{info}/RECORD").decode()))
            if row
        ]
        points: dict[str, dict[str, str]] = {}
        if f"{info}/entry_points.txt" in names:
            parser = _CaseKeptConfigParser(interpolation=None, delimiters=("=",))
            parser.read_string(archive.read(f"{info}/entry_points.txt").decode())
            points = {s: dict(parser.items(s)) for s in parser.sections()}
    return (
        metadata["Name"],
        metadata["Version"],
        info,
        record,
        points,
        metadata.get_all("Requires-Dist") or [],
    )


def _ac3_manifest(wheels: list[Path]) -> ModelReleaseCandidateManifest:
    distributions = []
    scripts = []
    for wheel in wheels:
        name, version, _, record, points, _ = _ac3_wheel_facts(wheel)
        distributions.append(
            ModelManifestDistribution(
                name=name,
                version=version,
                wheel_filename=wheel.name,
                wheel_sha256=hashlib.sha256(wheel.read_bytes()).hexdigest(),
                record=tuple(
                    ModelManifestRecordEntry(path=p, sha256=h) for p, h in record
                ),
                entry_points=points,
            )
        )
        for script, target in points.get("console_scripts", {}).items():
            scripts.append(
                ModelManifestProtectedScript(name=script, owner=name, target=target)
            )
    unused = "0" * 64
    return ModelReleaseCandidateManifest(
        manifest_id="omn25070-ac3-candidate",
        distributions=tuple(distributions),
        protected_scripts=tuple(scripts),
        # The plugin and dashboard checks are other verifiers; verify_installed reads neither.
        plugin=ModelManifestPlugin(
            version="unused",
            omniclaude_commit="0000000",
            files=(ModelManifestPluginFile(path="unused", sha256=unused),),
        ),
        dashboard_bundle=ModelManifestDashboardBundle(version="unused", sha256=unused),
    )


def _ac3_repack(wheel: Path, out_dir: Path, scripts: dict[str, str]) -> Path:
    """The same wheel with its console_scripts replaced by `scripts` and its RECORD rewritten."""
    with zipfile.ZipFile(wheel) as source:
        names = source.namelist()
        data = {n: source.read(n) for n in names}
    info = next(n.split("/")[0] for n in names if n.endswith(".dist-info/METADATA"))
    points_name, record_name = f"{info}/entry_points.txt", f"{info}/RECORD"
    parser = _CaseKeptConfigParser(interpolation=None, delimiters=("=",))
    if points_name in data:
        parser.read_string(data[points_name].decode())
    parser.remove_section("console_scripts")
    if scripts:
        parser.add_section("console_scripts")
        for script, target in scripts.items():
            parser.set("console_scripts", script, target)
    text = io.StringIO()
    parser.write(text)
    data[points_name] = text.getvalue().encode()
    if points_name not in names:
        names.insert(names.index(record_name), points_name)
    lines = [
        f"{n},sha256={base64.urlsafe_b64encode(hashlib.sha256(data[n]).digest()).rstrip(b'=').decode()},{len(data[n])}"
        for n in names
        if n != record_name
    ]
    data[record_name] = ("\n".join([*lines, f"{record_name},,"]) + "\n").encode()
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / wheel.name
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target_zip:
        for n in names:
            target_zip.writestr(n, data[n])
    return out


def _ac3_launcher_owners(prefix: Path) -> dict[str, list[tuple[str, str]]]:
    """Every installed distribution that declares each allowlisted launcher, with its target."""
    sites = list(prefix.glob("lib/python*/site-packages"))
    assert len(sites) == 1, sites
    owners: dict[str, list[tuple[str, str]]] = {}
    for dist in importlib_metadata.distributions(path=[str(sites[0])]):
        for point in dist.entry_points:
            if point.group == "console_scripts" and point.name in _AC3_ALLOWLIST:
                owners.setdefault(point.name, []).append(
                    (dist.metadata["Name"], point.value)
                )
    return owners


def _ac3_python(prefix: Path) -> str:
    config = (prefix / "pyvenv.cfg").read_text()
    found = re.search(r"^version(?:_info)?\s*=\s*(\S+)", config, re.MULTILINE)
    assert found, config
    return found.group(1)


# The one name two installed distributions both declare on 0.0.4: omnibase-infra
# and omnimarket each ship a node_baseline_capture, so the infra declaration
# reads as a redirect of the omnimarket one. The omnimarket node is renamed to
# node_baseline_probe_capture for the release 0.0.5 pins; remove this entry then.
_KNOWN_CROSS_PACKAGE_CLASHES: frozenset[str] = (
    frozenset()
)  # OMN-27213: the rename removed the only clash


def _ac3_entry_problems(findings: list[ModelReleaseCandidateFinding]) -> list[str]:
    """The installed-content findings AC3 counts, as sentences.

    AC3 checks files, versions, the launcher and its single owner. The one
    cross-package clash named in _KNOWN_CROSS_PACKAGE_CLASHES is left to the
    M13 candidate check's uniqueness rule (its redirect, and its "declared again
    by" extra); every other finding, an extra entry point of any group included,
    fails AC3.
    """
    return [
        f"{f.kind}: {f.subject} {f.detail}"
        for f in findings
        if not (
            f.subject in _KNOWN_CROSS_PACKAGE_CLASHES
            and (
                f.kind == EnumReleaseCandidateFinding.ENTRY_POINT_REDIRECTED
                or (
                    f.kind == EnumReleaseCandidateFinding.ENTRY_POINT_EXTRA
                    and f.detail.startswith("declared again by ")
                )
            )
        )
    ]


_AC3_OURS = re.compile(
    r"^(omnibase|omnimarket|omninode|omniclaude|omnimemory|onex)", re.I
)


def _ac3_unmanifested(prefix: Path, named: set[str]) -> list[str]:
    """OmniNode distributions installed at `prefix` that the manifest does not name.

    Third-party dependencies are expected and never named; only our own
    distributions must all be in the candidate manifest.
    """
    site = next(prefix.glob("lib/python*/site-packages"))
    wanted = {n.lower().replace("_", "-") for n in named}
    return sorted(
        dist.metadata["Name"]
        for dist in importlib_metadata.distributions(path=[str(site)])
        if _AC3_OURS.match(dist.metadata["Name"])
        and dist.metadata["Name"].lower().replace("_", "-") not in wanted
    )


def test_ac3_unmanifested_names_only_our_own_extra_distributions(
    tmp_path: Path,
) -> None:
    """An OmniNode distribution outside the manifest is named; third-party ones are not."""
    site = tmp_path / "lib" / "python3.12" / "site-packages"
    for name, version in (
        ("omnimarket", "1.0"),
        ("omniclaude", "2.0"),
        ("pydantic", "2.0"),
    ):
        info = site / f"{name}-{version}.dist-info"
        info.mkdir(parents=True)
        (info / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
        )
    assert _ac3_unmanifested(tmp_path, {"omnimarket"}) == ["omniclaude"]
    assert _ac3_unmanifested(tmp_path, {"omnimarket", "omniclaude"}) == []


def _ac3_judge(
    prefix: Path,
    launcher: Path,
    manifest: ModelReleaseCandidateManifest,
    customer: str,
) -> list[str]:
    """Every AC3 rule the installed environment breaks, as sentences; empty when it holds."""
    problems: list[str] = []
    if not _ac3_python(prefix).startswith("3.12"):
        problems.append(f"installed under Python {_ac3_python(prefix)}, not 3.12")
    owners = _ac3_launcher_owners(prefix)
    wanted = {s.name: s for s in manifest.protected_scripts}
    for script in sorted(_AC3_ALLOWLIST):
        declared = owners.get(script, [])
        expected = wanted.get(script)
        if len(declared) != 1:
            problems.append(
                f"{script} is declared by {len(declared)} distributions: {declared}"
            )
        elif expected is None or declared[0] != (expected.owner, expected.target):
            problems.append(
                f"{script} is declared as {declared[0]}, manifest {expected}"
            )
    if not launcher.exists():
        problems.append(f"no {launcher.name} on PATH")
    else:
        overlay = ModelReleaseCandidateOverlay.model_validate(
            yaml.safe_load(_AC3_OVERLAY.read_text())
        )
        findings, _, _ = verify_installed(manifest, overlay, str(prefix), str(launcher))
        problems.extend(_ac3_entry_problems(findings))
    published = {d.name: d for d in manifest.distributions}
    for extra in _ac3_unmanifested(prefix, set(published)):
        problems.append(f"{extra} is installed but not named in the candidate manifest")
    pins = {
        re.split(r"[=<>!~ ;\[]", r, maxsplit=1)[0].lower().replace("_", "-"): r
        for r in next(
            (dist.metadata.get_all("Requires-Dist") or [])
            for dist in importlib_metadata.distributions(
                path=[str(next(prefix.glob("lib/python*/site-packages")))]
            )
            if dist.metadata["Name"] == customer
        )
    }
    for name, dist in published.items():
        if name == customer:
            continue
        key = name.lower().replace("_", "-")
        if (
            pins.get(key, "").replace(" ", "") != f"{name}=={dist.version}"
            and pins.get(key, "").replace(" ", "").lower() != f"{key}=={dist.version}"
        ):
            problems.append(
                f"{customer} pins {name} as {pins.get(key)!r}, manifest =={dist.version}"
            )
    code = [
        e.path
        for e in published[customer].record
        if not e.path.split("/")[0].endswith(".dist-info")
    ]
    if code:
        problems.append(f"{customer} carries files of its own: {code[:5]}")
    return problems


# The pipx the overlay's pipx-pip and pipx-uv launcher templates were recorded from.
_AC3_PIPX_VERSION = "1.18.19"

_AC3_OVERLAY = (
    Path(__file__).resolve().parents[2]
    / "src/omnimarket/nodes/node_release_candidate_verify_effect/overlay.default.yaml"
)


def test_files_differing_from_wheel_sees_a_same_version_substitute(
    tmp_path: Path,
) -> None:
    """A same-version release with other bytes is told from the candidate wheel.

    Failure mode: an install of PyPI's release of the candidate's version
    passes because only the version string is compared.
    """

    def record_row(name: str, data: bytes) -> str:
        encoded = base64.urlsafe_b64encode(hashlib.sha256(data).digest())
        digest = encoded.rstrip(b"=").decode()
        return f"{name},sha256={digest},{len(data)}"

    wheel = tmp_path / "demo-1.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("demo/__init__.py", "VALUE = 1\n")
        archive.writestr(
            "demo-1.0.dist-info/RECORD",
            record_row("demo/__init__.py", b"VALUE = 1\n")
            + "\ndemo-1.0.dist-info/RECORD,,\n",
        )
    site = tmp_path / "prefix" / "lib" / "python3.12" / "site-packages" / "demo"
    site.mkdir(parents=True)
    prefix = tmp_path / "prefix"
    assert _files_differing_from_wheel(prefix, wheel) == ["demo/__init__.py"]
    (site / "__init__.py").write_text("VALUE = 2\n")
    assert _files_differing_from_wheel(prefix, wheel) == ["demo/__init__.py"]
    (site / "__init__.py").write_text("VALUE = 1\n")
    assert _files_differing_from_wheel(prefix, wheel) == []


def test_ac3_pipx_pin_is_the_recorded_version() -> None:
    """The pipx the test runs is the one the overlay's pipx templates came from.

    Failure mode: the overlay is re-recorded from another pipx, or the test's
    pin is bumped alone, and the launcher check compares text written by a
    different pipx than the one that installed.
    """
    overlay = yaml.safe_load(_AC3_OVERLAY.read_text())
    recorded = {
        t["installer_version"]
        for t in overlay["launcher_templates"]
        if t["installer"] == "pipx"
    }
    assert recorded == {_AC3_PIPX_VERSION}, recorded


def _ac3_finding(
    kind: EnumReleaseCandidateFinding, subject: str, detail: str
) -> ModelReleaseCandidateFinding:
    return ModelReleaseCandidateFinding(kind=kind, subject=subject, detail=detail)


def test_ac3_judge_counts_an_unmanifested_entry_point() -> None:
    """The AC3 judge counts an extra entry point that is not the named clash.

    Failure modes: the judge drops every ENTRY_POINT_EXTRA (an install that
    adds an onex.cli or onex.nodes entry the manifest lacks passes); or it
    still excuses node_baseline_capture after the OMN-27213 rename removed that
    clash, so a new clash under the old name would pass AC3 unseen. Both forms
    of EXTRA the verifier writes are fed in.
    """
    extra = EnumReleaseCandidateFinding.ENTRY_POINT_EXTRA
    clash = _ac3_finding(
        extra, "onex.nodes:node_baseline_capture", "declared again by omnibase-infra"
    )
    redirect = _ac3_finding(
        EnumReleaseCandidateFinding.ENTRY_POINT_REDIRECTED,
        "onex.nodes:node_baseline_capture",
        "x:y declared by omnibase-infra, manifest a:b",
    )
    # OMN-27213: nothing is excused now, so both forms of the old clash count.
    assert len(_ac3_entry_problems([clash, redirect])) == 2
    for unmanifested in (
        _ac3_finding(extra, "onex.cli:rogue", "pkg.cli:main declared by omninode-onex"),
        _ac3_finding(
            extra, "onex.nodes:node_rogue", "pkg.node:run declared by omnimarket"
        ),
        _ac3_finding(
            extra, "onex.nodes:node_rogue", "declared again by omnibase-infra"
        ),
        _ac3_finding(
            extra, "onex.cli:node_baseline_capture", "declared again by other"
        ),
    ):
        assert _ac3_entry_problems([clash, redirect, unmanifested]) != [], unmanifested
    for other in (
        EnumReleaseCandidateFinding.ENTRY_POINT_MISSING,
        EnumReleaseCandidateFinding.ENTRY_POINT_REDIRECTED,
    ):
        assert _ac3_entry_problems([_ac3_finding(other, "onex.cli:onex", "")]) != []


def _stale_clash_excuses(
    excused: frozenset[str],
    pyproject: Path,
    distributions: list[importlib_metadata.Distribution],
) -> list[str]:
    """Excused `group:name` clashes that are no longer a clash, as sentences.

    An excuse holds only while omnimarket's own pyproject declares the entry
    point and at least one other installed distribution declares it too.
    """
    tables = tomllib.loads(pyproject.read_text())["project"]["entry-points"]
    stale = []
    for key in sorted(excused):
        group, name = key.split(":", 1)
        ours = name in tables.get(group, {})
        others = sorted(
            dist.metadata["Name"]
            for dist in distributions
            if (dist.metadata["Name"] or "").lower() != "omnimarket"
            and any(ep.group == group and ep.name == name for ep in dist.entry_points)
        )
        if not (ours and others):
            stale.append(
                f"{key}: omnimarket declares it: {ours}; other installed"
                f" distributions declaring it: {others or 'none'}. Remove it from"
                " _KNOWN_CROSS_PACKAGE_CLASHES."
            )
    return stale


def test_ac3_excused_clash_is_still_a_clash() -> None:
    """AC48: the excuse in _KNOWN_CROSS_PACKAGE_CLASHES cannot outlive its clash.

    Failure mode: the omnimarket node is renamed (OMN-27213) or omnibase-infra
    drops its node, and the excuse stays, so a new clash under the same name
    would pass AC3 unseen. Negative control: a name only omnimarket declares
    is reported as stale.
    """
    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    installed = list(importlib_metadata.distributions())
    assert (
        _stale_clash_excuses(_KNOWN_CROSS_PACKAGE_CLASHES, pyproject, installed) == []
    )
    only_ours = frozenset({"onex.nodes:node_baseline_compare"})
    assert _stale_clash_excuses(only_ours, pyproject, installed) != []


_AC3_FIRST_PARTY = ("omnibase-", "omnimarket", "omninode-")
_AC3_REQUIREMENT = re.compile(
    r"([A-Za-z0-9][A-Za-z0-9._-]*)(==|<=|<)([A-Za-z0-9.+!*-]+)"
)


def _ac3_split_requirements(
    requires: list[str],
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """The wheel's exact pins and its upper-bound caps; any other shape fails.

    OMN-21261 2026-12-20b: since onex 0.0.6 the package caps three OpenTelemetry
    distributions (`<1.46.0`) so pip and pipx resolve the newest onex. A cap is
    taken as a constraint the install must meet, never as a pin; a first-party
    distribution must still be pinned exactly.
    """
    pinned: list[tuple[str, str]] = []
    capped: list[tuple[str, str]] = []
    for requirement in requires:
        spec = requirement.split(";")[0].replace(" ", "")
        found = _AC3_REQUIREMENT.fullmatch(spec)
        assert found, f"not an exact pin or an upper-bound cap: {requirement}"
        name, operator, version = found.groups()
        if operator == "==":
            pinned.append((name, version))
            continue
        first_party = name.lower().replace("_", "-").startswith(_AC3_FIRST_PARTY)
        assert not first_party, f"a first-party distribution is capped: {requirement}"
        capped.append((name, operator + version))
    return pinned, capped


def _ac3_caps_unmet(prefix: Path, capped: list[tuple[str, str]]) -> list[str]:
    """Each capped distribution installed under `prefix` whose version breaks its cap."""
    unmet = []
    for name, cap in capped:
        normal = re.sub(r"[-_.]+", "_", name).lower()
        infos = [
            info
            for info in prefix.rglob("*.dist-info")
            if info.name.lower().startswith(f"{normal}-")
        ]
        if len(infos) != 1:
            unmet.append(f"{name}: {len(infos)} installed copies")
            continue
        version = infos[0].name[len(normal) + 1 : -len(".dist-info")]
        if Version(version) not in SpecifierSet(cap):
            unmet.append(f"{name} {version} breaks {cap}")
    return unmet


def test_ac3_requirements_split_into_pins_and_caps() -> None:
    """Today's list splits into 6 pins and 3 caps; the other shapes are refused."""
    requires = [
        "omnibase-core==0.47.93",
        "omnibase-infra==0.38.105",
        "omnibase-spi==0.23.16",
        "omnimarket==0.4.357",
        "omninode-memory==0.18.20",
        "omninode-claude==0.28.1",
        "opentelemetry-api<1.46.0",
        "opentelemetry-sdk<1.46.0",
        "opentelemetry-exporter-otlp-proto-http<1.46.0",
    ]
    pinned, capped = _ac3_split_requirements(requires)
    assert len(pinned) == 6
    assert ("omnimarket", "0.4.357") in pinned
    assert capped == [
        ("opentelemetry-api", "<1.46.0"),
        ("opentelemetry-sdk", "<1.46.0"),
        ("opentelemetry-exporter-otlp-proto-http", "<1.46.0"),
    ]
    for refused in (
        "opentelemetry-api>=1.0",
        "six",
        "omnimarket<0.5",
        "omninode_claude<1",
    ):
        with pytest.raises(AssertionError):
            _ac3_split_requirements([refused])


def test_ac3_caps_are_read_from_the_installed_versions(tmp_path: Path) -> None:
    """A version under its cap passes; one at the cap, or a missing one, is named."""
    site = tmp_path / "lib" / "site-packages"
    (site / "opentelemetry_api-1.45.0.dist-info").mkdir(parents=True)
    (site / "opentelemetry_sdk-1.46.0.dist-info").mkdir(parents=True)
    unmet = _ac3_caps_unmet(
        tmp_path,
        [
            ("opentelemetry-api", "<1.46.0"),
            ("opentelemetry-sdk", "<1.46.0"),
            ("opentelemetry-exporter-otlp-proto-http", "<1.46.0"),
        ],
    )
    assert unmet == [
        "opentelemetry-sdk 1.46.0 breaks <1.46.0",
        "opentelemetry-exporter-otlp-proto-http: 0 installed copies",
    ]


@pytest.mark.release_proof
def test_one_package_uv_and_pipx(tmp_path: Path) -> None:
    """AC3: uv and pipx each install omninode-onex under 3.12 with only onex on PATH.

    Into an empty HOME whose default interpreter for uv and pipx is 3.11, with
    AC1's source-only fixture beside the candidate. The install matches the
    candidate manifest built from the wheels. Controls: a core that alone
    declares onex leaves no onex on PATH; a core that declares it too breaks
    the one-owner rule; pipx's uv backend without --python 3.12 fails.
    """
    supplied = os.environ.get("ONEX_TEST_ONEX_WHEEL")
    if not supplied:
        if os.environ.get("ONEX_E2E_REQUIRE_COMPLETE") == "1":
            pytest.fail("The one-package check requires ONEX_TEST_ONEX_WHEEL")
        pytest.skip("The one-package check requires ONEX_TEST_ONEX_WHEEL")
    wheel = Path(supplied).resolve()
    uv = shutil.which(os.environ.get("ONEX_TEST_UV") or "uv")
    assert uv, "uv is needed"
    customer, version, _, _, _, requires = _ac3_wheel_facts(wheel)

    # The candidate: the customer wheel and the wheel of every distribution it pins.
    links = tmp_path / "links"
    links.mkdir()
    for built in wheel.parent.glob("*.whl"):
        shutil.copy2(built, links / _with_build_number(built.name))
    pinned, capped = _ac3_split_requirements(requires)
    assert pinned, requires
    for name, pin in pinned:
        normal = name.lower().replace("-", "_")
        if not list(links.glob(f"{normal}-{pin}-*.whl")):
            got = _run(
                [
                    uv,
                    "tool",
                    "run",
                    "--from",
                    "pip",
                    "pip",
                    "download",
                    "--no-deps",
                    "--only-binary=:all:",
                    "--python-version",
                    "3.12",
                    "-d",
                    str(links),
                    f"{name}=={pin}",
                ],
                {
                    "HOME": str(tmp_path),
                    "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                },
                tmp_path,
                timeout=300,
            )
            assert got.returncode == 0, got.stderr
    candidate = [wheel] + [
        next(links.glob(f"{name.lower().replace('-', '_')}-{pin}-*.whl"))
        for name, pin in pinned
    ]
    manifest = _ac3_manifest(candidate)
    built = tmp_path / "BUILD_BACKEND_CALLED"
    _ac1_source_only_release(links, _AC1_SOURCE_ONLY, built)

    # Python 3.11 as the default interpreter for uv and pipx.
    pythons = tmp_path / "pythons"
    base_env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "LANG": "C.UTF-8",
        "UV_PYTHON_INSTALL_DIR": str(pythons),
    }
    got = _run(
        [uv, "python", "install", "3.11"],
        {**base_env, "HOME": str(tmp_path)},
        tmp_path,
        timeout=600,
    )
    assert got.returncode == 0, got.stderr
    found = _run(
        [uv, "python", "find", "3.11"], {**base_env, "HOME": str(tmp_path)}, tmp_path
    )
    python311 = found.stdout.strip()
    assert found.returncode == 0, found.stderr
    assert python311, found.stderr

    def home_env(name: str, **extra: str) -> tuple[dict[str, str], Path]:
        home = tmp_path / name
        home.mkdir()
        home.chmod(0o755)  # an empty home only its owner can change, as pipx requires
        return {
            **base_env,
            "HOME": str(home),
            "UV_PYTHON": python311,
            "PIPX_DEFAULT_PYTHON": python311,
            **extra,
        }, home

    # uv
    env, home = home_env("uv")
    done = _run(
        [
            uv,
            "tool",
            "install",
            "--python",
            "3.12",
            "--no-build",
            f"{customer}=={version}",
            "--find-links",
            str(links),
        ],
        env,
        home,
        timeout=900,
    )
    assert done.returncode == 0, done.stderr
    bin_dir = home / ".local" / "bin"
    assert {p.name for p in bin_dir.iterdir()} == _AC3_ALLOWLIST
    assert not built.exists(), "the uv line built a source distribution"
    prefix = home / ".local" / "share" / "uv" / "tools" / customer
    assert _ac3_judge(prefix, bin_dir / "onex", manifest, customer) == []
    assert _ac3_caps_unmet(prefix, capped) == []
    assert _files_differing_from_wheel(prefix, wheel) == []
    ran = _run(
        [str(bin_dir / "onex"), "--version"],
        {"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8"},
        home,
    )
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert ran.stdout.startswith("onex version "), ran.stdout

    # Both tools take Python 3.11 as their default here. uv is read through the
    # interpreter a new venv gets with no --python: uv python find with no
    # request ignores UV_PYTHON and names the newest managed Python, which is
    # 3.12 once the uv line above has installed one beside 3.11.
    default_env, default_home = home_env("defaults")
    uv_venv = tmp_path / "uv-default-venv"
    uv_default = _run([uv, "venv", "-q", str(uv_venv)], default_env, default_home)
    assert uv_default.returncode == 0, uv_default.stdout + uv_default.stderr
    assert _ac3_python(uv_venv).startswith("3.11"), _ac3_python(uv_venv)

    # pipx, the line as written with the candidate's links added to its pip
    # arguments, once through each backend: pip writes the pip launcher, uv the
    # pipx-uv one, so each launcher template is checked.
    # pipx refuses to save its metadata in a directory another account can
    # change, so it runs with the usual single-user umask whatever the host's is.
    # pipx is the version the overlay's pipx launcher templates were recorded
    # from (_AC3_PIPX_VERSION), not whichever release uv finds first.
    pipx = [
        "/bin/sh",
        "-c",
        'umask 022; exec "$0" "$@"',
        uv,
        "tool",
        "run",
        "--from",
        f"pipx=={_AC3_PIPX_VERSION}",
        "pipx",
    ]
    pipx_default = _run(
        [*pipx, "environment", "--value", "PIPX_DEFAULT_PYTHON"],
        default_env,
        default_home,
        timeout=300,
    )
    # pipx prints the versioned install path, uv the minor-version link to it.
    assert (
        Path(pipx_default.stdout.strip().splitlines()[0]).resolve()
        == Path(python311).resolve()
    ), pipx_default.stdout + pipx_default.stderr
    for backend in ("pip", "uv"):
        pipx_env, pipx_home = home_env(f"pipx-{backend}", PIPX_DEFAULT_BACKEND=backend)
        pipx_env.update(
            PIPX_HOME=str(pipx_home / "pipx"),
            PIPX_BIN_DIR=str(pipx_home / "bin"),
            PIPX_MAN_DIR=str(pipx_home / "man"),
        )
        done = _run(
            [
                *pipx,
                "install",
                "--python",
                "3.12",
                f"--pip-args=--only-binary=:all: --find-links {links}",
                f"{customer}=={version}",
            ],
            pipx_env,
            pipx_home,
            timeout=900,
        )
        assert done.returncode == 0, backend + ": " + done.stdout + done.stderr
        assert {p.name for p in (pipx_home / "bin").iterdir()} == _AC3_ALLOWLIST
        assert not built.exists(), (
            f"the pipx line ({backend}) built a source distribution"
        )
        venv = pipx_home / "pipx" / "venvs" / customer
        assert list(venv.rglob(f"{customer.replace('-', '_')}-{version}.dist-info")), (
            backend
        )
        assert _ac3_judge(venv, pipx_home / "bin" / "onex", manifest, customer) == [], (
            backend
        )
        assert _ac3_caps_unmet(venv, capped) == [], backend
        assert _files_differing_from_wheel(venv, wheel) == [], backend

    # Control: pipx through its uv backend without --python 3.12 fails.
    ctl_env, ctl_home = home_env("pipx-no-python", PIPX_DEFAULT_BACKEND="uv")
    ctl_env.update(
        PIPX_HOME=str(ctl_home / "pipx"),
        PIPX_BIN_DIR=str(ctl_home / "bin"),
        PIPX_MAN_DIR=str(ctl_home / "man"),
    )
    done = _run(
        [
            *pipx,
            "install",
            f"--pip-args=--only-binary=:all: --find-links {links}",
            f"{customer}=={version}",
        ],
        ctl_env,
        ctl_home,
        timeout=900,
    )
    assert done.returncode != 0, (
        "pipx without --python 3.12 installed under the 3.11 default"
    )
    assert ">=3.12" in done.stdout + done.stderr, done.stdout + done.stderr
    # pipx records the interpreter it chose; the refusal came from the 3.11 default.
    pipx_log = "\n".join(
        log.read_text()
        for log in sorted((ctl_home / "pipx" / "logs").glob("cmd_*.log"))
        if not log.name.endswith("_errors.log")
    )
    assert re.search(r"uv venv --python \S*python3\.11\b", pipx_log), pipx_log[-2000:]

    # Controls on the launcher owner, with repacked wheels of the same versions.
    core = next(p for p in candidate if p.name.startswith("omnibase_core-"))
    target = next(s.target for s in manifest.protected_scripts if s.name == "onex")
    for case, customer_scripts, core_scripts in (
        ("core-only", {}, {"onex": target}),
        ("both", {"onex": target}, {"onex": target}),
    ):
        repacked = tmp_path / "repacked" / case
        case_customer = _ac3_repack(wheel, repacked, customer_scripts)
        case_core = _ac3_repack(core, repacked, core_scripts)
        env, home = home_env(case)
        done = _run(
            [
                uv,
                "tool",
                "install",
                "--python",
                "3.12",
                "--no-build",
                str(case_customer),
                "--with",
                str(case_core),
                "--find-links",
                str(links),
            ],
            env,
            home,
            timeout=900,
        )
        case_bin = home / ".local" / "bin"
        case_prefix = home / ".local" / "share" / "uv" / "tools" / customer
        if case == "core-only":
            # uv refuses a tool whose own package declares no launcher, naming it,
            # so a core-only onex never reaches PATH.
            assert done.returncode != 0, (
                "uv installed a customer package with no onex launcher"
            )
            assert f"Failed to install entrypoints for `{customer}`" in done.stderr, (
                done.stderr
            )
            assert not (case_bin / "onex").exists(), "a core-only onex reached PATH"
        else:
            assert done.returncode == 0, done.stderr
            problems = _ac3_judge(case_prefix, case_bin / "onex", manifest, customer)
            assert any("declared by 2 distributions" in p for p in problems), problems


# --------------------------------------------------------------------------
# OMN-25070 amendment 6 (2026-12-08): the opencode-style installer, AC25 to AC31.
#
# The real rendered script runs in an empty home against a stand-in uv and a
# local package index (a JSON file served over file://), so each case is
# offline and exact. The approved screens are records/OMN-25070-mockups-2026-12-08
# in the OmniNode workflow records; the exact criteria are on OMN-25070.
#
# Failure modes each test catches (the amendment's list): the installer pins a
# version instead of reading the index, or installs an unnamed version when the
# index cannot be read; a download goes to github.com release downloads; the bar
# stalls while uv is quiet, goes backwards, or shows 100% before the end; extra
# lines on the fresh-install screen (platform, checksum, package lists, cards,
# questions); escape codes or redraws without a terminal; the PATH line added
# twice, added to the wrong file, forced into a read-only file, or a person's
# own line edited; GITHUB_PATH ignored; an older, equal or failed install not
# shown as the approved screen; uv's reason hidden; technical detail missing
# from ~/.onex/install.log or missing from --verbose.
#
# Amended 2026-12-24 (OMN-26620 AC228): uv prepares the new onex in a folder of its
# own, so the stand-in makes a whole environment where it is told to. The bar shows
# what is done and no longer moves by the clock: the time beside it does.
# --------------------------------------------------------------------------

_A6_REQUEST_FILE = (
    Path(__file__).resolve().parents[2]
    / "packages"
    / "omninode-onex"
    / "installer.json"
)
_A6_TUI_DESIGN = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_onex_setup_effect"
    / "tui_design.yaml"
)
_A6_ASTRAL = "https://releases.astral.sh/github/uv/releases/download"
_A6_DOCS = "https://dev.omninode.ai/docs"
_A6_TOOLS = (
    "bash", "curl", "tar", "mktemp", "awk", "sed", "grep", "uname", "basename",
    "cat", "cp", "mv", "mkdir", "rm", "chmod", "dirname", "env", "gzip", "tail",
    "cut", "tr", "head", "sha256sum", "shasum", "perl", "ldd", "sysctl", "date",
    "sleep", "touch", "wc", "printf", "id", "ps", "kill", "rmdir",
)  # fmt: skip
_A6_PACKAGES = ("omnibase-core==0.47.90", "omnimarket==0.4.340")

_A6_FAKE_UV = r"""#!/bin/sh
case "$1 $2" in
    "--version ") echo "uv 0.13.8" ;;
    "tool dir")
        if [ "$3" = "--bin" ]; then echo "$FAKE_BIN"; else echo "$FAKE_TOOLS"; fi
        ;;
    "tool list") cat "$FAKE_TOOLS/omninode-onex/list" 2>/dev/null ;;
    "tool uninstall")
        echo "$*" >> "$FAKE_STATE/uninstalls"
        rm -rf "$FAKE_TOOLS/omninode-onex" "$FAKE_BIN/onex"
        ;;
    "tool install")
        echo "$*" >> "$FAKE_STATE/installs"
        for last; do :; done
        version="${last##*==}"
        if [ -n "$FAKE_INSTALL_SLEEP" ]; then sleep "$FAKE_INSTALL_SLEEP"; fi
        if [ -e "$FAKE_STATE/install.fails" ]; then
            cat "$FAKE_STATE/install.fails" >&2
            exit 2
        fi
        echo "Resolved 3 packages in 12ms" >&2
        echo " + omnibase-core==0.47.90" >&2
        echo " + omnimarket==0.4.340" >&2
        echo " + omninode-onex==$version" >&2
        "$FAKE_STATE/environment" "$version" "$UV_TOOL_DIR/omninode-onex" "$UV_TOOL_BIN_DIR" onex
        ;;
esac
"""

_A6_FAKE_ONEX = r"""#!/bin/sh
case "$*" in
    --version) echo "onex version @V@" ;;
    --help) echo help ;;
esac
"""

# A recording curl: every URL it is asked for is written down, the package
# index and the uv archive are served from local files, and anything else is
# an unreachable host.
_A6_RECORDING_CURL = r"""#!/bin/sh
out=""
url=""
while [ $# -gt 0 ]; do
    case "$1" in
        -o|--output) out="$2"; shift 2; continue ;;
        -w|--write-out|-H|--header|--connect-timeout|--max-time|-m|--retry|\
        --retry-delay|--retry-max-time|-A|--user-agent|--proto|-r|--range|-C|\
        --continue-at|-z|-e|--referer) shift 2; continue ;;
        -*) shift; continue ;;
        *) url="$1"; shift ;;
    esac
done
echo "$url" >> "$FAKE_STATE/urls"
case "$url" in
    https://pypi.org/pypi/omninode-onex/json) source="$FAKE_INDEX_JSON" ;;
    */uv-*.tar.gz) source="$FAKE_UV_ARCHIVE" ;;
    *) echo "curl: (6) Could not resolve host" >&2; exit 6 ;;
esac
if [ -n "$out" ]; then cp "$source" "$out"; else cat "$source"; fi
"""

_A6_FAKE_CORE = """
import click


class _Lazy(click.Group):
    def list_commands(self, ctx):
        return ["models", "setup"]

    def get_command(self, ctx, name):
        return click.Command(name)


cli = _Lazy()
"""


def _a6_native_target() -> str:
    system, machine = os.uname().sysname, os.uname().machine
    arch = "aarch64" if machine in ("arm64", "aarch64") else "x86_64"
    return f"{arch}-apple-darwin" if system == "Darwin" else f"{arch}-unknown-linux-gnu"


def _a6_request() -> ModelOnexInstallerRequest:
    return ModelOnexInstallerRequest.model_validate_json(
        _A6_REQUEST_FILE.read_text(encoding="utf-8")
    )


def _a6_screen(raw: str) -> list[str]:
    """What a person reads at the end: escape codes dropped, each line as last
    redrawn after a carriage return, runs of spaces collapsed, blanks dropped."""
    text = re.sub(r"\x1b\][^\x07]*\x07", "", raw)
    text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text)
    lines = []
    for line in text.replace("\r\n", "\n").split("\n"):
        line = line.split("\r")[-1]
        line = " ".join(line.split())
        if line:
            lines.append(line)
    return lines


class _A6Machine:
    """One empty home, a stand-in uv and a local package index."""

    def __init__(
        self,
        root: Path,
        latest: str = "9.9.2",
        *,
        request: ModelOnexInstallerRequest | None = None,
        uv_on_path: bool = True,
        shell: str = "/bin/zsh",
    ) -> None:
        self.script = (
            HandlerOnexInstallerRender().handle(request or _a6_request()).script
        )
        self.root = root
        self.digest = ""
        self.home = root / "home"
        self.bin = self.home / ".local" / "bin"
        self.state = root / "state"
        self.stubs = root / "stubs"
        tools = root / "tools"
        index = root / "index" / "omninode-onex"
        for directory in (self.bin, self.state, self.stubs, tools, index):
            directory.mkdir(parents=True)
        for name in _A6_TOOLS:
            found = shutil.which(name)
            if found:
                (tools / name).symlink_to(found)
        self.index_json = index / "json"
        self.publish(latest)
        (self.state / "onex.template").write_text(_A6_FAKE_ONEX)
        self.stub("environment", UV_ENVIRONMENT, self.state)
        if uv_on_path:
            self.stub("uv", _A6_FAKE_UV)
        package = root / "fakecore" / "omnibase_core"
        (package / "cli").mkdir(parents=True)
        (package / "__init__.py").write_text("")
        (package / "cli" / "__init__.py").write_text("")
        (package / "cli" / "cli_commands.py").write_text(_A6_FAKE_CORE)
        python = f"PYTHONPATH='{root / 'fakecore'}' exec '{sys.executable}' \"$@\"\n"
        self.stub("python", f"#!/bin/sh\n{python}", self.state)
        self.env = {
            "HOME": str(self.home),
            "PATH": f"{self.stubs}:{tools}",
            "SHELL": shell,
            "LANG": "en_US.UTF-8",
            "TERM": "xterm-256color",
            "FAKE_BIN": str(self.bin),
            "FAKE_TOOLS": str(root / "tool-envs"),
            "FAKE_STATE": str(self.state),
            "ONEX_INSTALL_INDEX_URL": (root / "index").as_uri(),
        }

    def publish(self, version: str) -> None:
        """The index's latest omninode-onex, as PyPI's JSON API reports it."""
        self.index_json.write_text(json.dumps({"info": {"version": version}}))

    def stub(self, name: str, body: str, directory: Path | None = None) -> Path:
        path = (directory or self.stubs) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
        path.chmod(0o755)
        return path

    def preinstall(self, version: str) -> None:
        place = Path(self.env["FAKE_TOOLS"]) / "omninode-onex"
        subprocess.run(
            [self.state / "environment", version, place, self.bin, "onex"],
            env=self.env,
            check=True,
        )

    def installs(self) -> list[str]:
        path = self.state / "installs"
        return path.read_text().splitlines() if path.exists() else []

    def run(self, *args: str, timeout: int = 60) -> subprocess.CompletedProcess[str]:
        """``curl ... | bash -s -- <args>`` with no terminal."""
        return subprocess.run(
            ["/bin/bash", "-s", "--", *args],
            input=self.script,
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
            start_new_session=True,
        )

    def run_in_terminal(
        self, *args: str, timeout: int = 90, keys: dict[str, bytes] | None = None
    ) -> tuple[int, str, list[tuple[float, str]]]:
        """The same in a real terminal; also every chunk with the time it came.

        ``keys``: the programs that a menu needs are there, and each key is pressed
        when its words are shown. Without them the installer asks nothing and writes
        lines.
        """
        waiting = list((keys or {}).items())
        if waiting:
            for name in ("stty", "dd", "od"):
                (self.root / "tools" / name).symlink_to(str(shutil.which(name)))
        script_file = self.state / "install.sh"
        script_file.write_text(self.script)
        pid, master = pty.fork()
        if pid == 0:
            fd = os.open(script_file, os.O_RDONLY)
            os.dup2(fd, 0)
            os.close(fd)
            os.execve("/bin/bash", ["bash", "-s", "--", *args], self.env)
        chunks: list[tuple[float, str]] = []
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            ready, _, _ = select.select([master], [], [], 0.1)
            if not ready:
                continue
            try:
                chunk = os.read(master, 4096)
            except OSError:
                break
            if not chunk:
                break
            chunks.append((time.monotonic(), chunk.decode(errors="replace")))
            if waiting and waiting[0][0] in "".join(text for _, text in chunks):
                time.sleep(0.5)  # keys that come before the menu are thrown away
                os.write(master, waiting.pop(0)[1])
        else:
            os.kill(pid, 9)
        _, status = os.waitpid(pid, 0)
        os.close(master)
        raw = "".join(text for _, text in chunks)
        return os.waitstatus_to_exitcode(status), raw, chunks


def _a6_downloading_machine(root: Path) -> _A6Machine:
    """No uv on PATH: the installer downloads it, through the recording curl."""
    target = _a6_native_target()
    if target == "x86_64-apple-darwin":
        pytest.skip("Intel Macs are not supported yet; the installer refuses first")
    payload = root / "payload" / f"uv-{target}"
    payload.mkdir(parents=True)
    (payload / "uv").write_text(_A6_FAKE_UV)
    (payload / "uv").chmod(0o755)
    archive = root / "payload" / f"uv-{target}.tar.gz"
    with tarfile.open(archive, "w:gz") as handle:
        handle.add(payload, arcname=f"uv-{target}")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    request = _a6_request()
    request = request.model_copy(
        update={"uv_sha256": {**request.uv_sha256, target: digest}}
    )
    machine = _A6Machine(root, request=request, uv_on_path=False)
    machine.stub("curl", _A6_RECORDING_CURL)
    machine.env.pop("ONEX_INSTALL_INDEX_URL")
    machine.env["FAKE_INDEX_JSON"] = str(machine.index_json)
    machine.env["FAKE_UV_ARCHIVE"] = str(archive)
    machine.digest = digest
    return machine


def _a6_installed(machine: _A6Machine, version: str = "9.9.2") -> list[str]:
    """The lines of an install without a menu, each step with the time it took."""
    return [
        f"Installing onex {version} into {machine.env['FAKE_TOOLS']}",
        "Installing onex's packages: done (0:NN)",
        "Checking that onex starts: done (0:NN)",
        "Turning on the command ~/.local/bin/onex: done",
        f"onex {version} is installed. It took 0:NN.",
        "To start: onex",
        "Successfully added onex to $PATH in ~/.zshrc",
        "Open a new terminal first so onex is on your PATH.",
        f"For more information visit {_A6_DOCS}",
    ]


def _a6_untimed(raw: str) -> list[str]:
    return [re.sub(r"\b0:\d\d\b", "0:NN", line) for line in _a6_screen(raw)]


def test_installer_screen_matches_mockup(tmp_path: Path) -> None:
    """AC25 as of OMN-26620 AC235: a fresh install in a terminal that cannot show the
    menu writes these lines and nothing else. The menu has tests of its own."""
    machine = _A6Machine(tmp_path)
    code, raw, _ = machine.run_in_terminal()
    assert code == 0, raw
    assert _a6_untimed(raw) == _a6_installed(machine), raw


def test_installer_screen_matches_mockup_without_a_terminal(tmp_path: Path) -> None:
    """AC25 with amendment 4's AC20 kept: piped, no escape codes, no redraw, no
    question, the same lines, and the PATH line still added."""
    machine = _A6Machine(tmp_path)
    result = machine.run()
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "\x1b" not in output
    assert "\r" not in output
    assert _a6_untimed(output) == _a6_installed(machine), output
    assert (machine.home / ".zshrc").exists()


def test_installer_no_github_download(tmp_path: Path) -> None:
    """AC26: uv comes from Astral's mirror with the pinned sha256, and no URL the
    installer fetches is a github.com release download."""
    assert (
        json.loads(_A6_REQUEST_FILE.read_text())["uv_download_base_url"] == _A6_ASTRAL
    )
    assert "github.com" not in HandlerOnexInstallerRender().handle(_a6_request()).script
    machine = _a6_downloading_machine(tmp_path)
    result = machine.run()
    assert result.returncode == 0, result.stdout + result.stderr
    urls = (machine.state / "urls").read_text().splitlines()
    assert any(url.startswith(f"{_A6_ASTRAL}/0.13.8/uv-") for url in urls), urls
    hosts = [urlsplit(url).hostname or "" for url in urls]
    assert not [
        host for host in hosts if host == "github.com" or host.endswith(".github.com")
    ], urls


def test_installer_bar_keeps_moving(tmp_path: Path) -> None:
    """AC27: while uv is quiet for 12 s, the time beside the bar still goes on at least
    every 5 s, the bar never goes backwards, and it shows 100% only after the install
    has finished."""
    machine = _A6Machine(tmp_path)
    machine.env["FAKE_INSTALL_SLEEP"] = "12"
    code, raw, chunks = machine.run_in_terminal(
        keys={"enter choose": b"\r", "Start onex": b"\x1b"}
    )
    assert code == 0, raw
    seen: list[tuple[float, tuple[int, str]]] = []
    for when, text in chunks:
        for percent, waited in re.findall(
            r"(\d{1,3})%(?:[^\r\n%]*?(\d+:\d\d))?",
            re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text),
        ):
            if not seen or seen[-1][1] != (int(percent), waited):
                seen.append((when, (int(percent), waited)))
    percents = [value for value, _ in itertools.groupby(done for _, (done, _) in seen)]
    assert percents == sorted(percents), percents
    assert percents[-1] == 100, percents
    assert percents.count(100) == 1, percents
    times = [when for when, _ in seen]
    gaps = [later - earlier for earlier, later in itertools.pairwise(times)]
    assert max(gaps) <= 5.0, (gaps, seen)
    assert times[-1] - times[0] >= 12.0, (times, percents)


def test_installer_follows_index_latest(tmp_path: Path) -> None:
    """AC28: no version written in the installer; the index's latest is installed
    unless --version names one."""
    assert "version" not in json.loads(_A6_REQUEST_FILE.read_text())
    script = HandlerOnexInstallerRender().handle(_a6_request()).script
    assert not re.search(r'^ONEX_VERSION="[^"]', script, re.MULTILINE)

    newer = _A6Machine(tmp_path / "newer", latest="9.9.2")
    result = newer.run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert newer.installs()[-1].endswith("omninode-onex==9.9.2"), newer.installs()

    pinned = _A6Machine(tmp_path / "pinned", latest="9.9.2")
    result = pinned.run("--version", "9.9.1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert pinned.installs()[-1].endswith("omninode-onex==9.9.1"), pinned.installs()
    assert _a6_untimed(result.stdout + result.stderr) == _a6_installed(pinned, "9.9.1")


def test_installer_follows_index_latest_never_guesses(tmp_path: Path) -> None:
    """AC28, failure mode 1: an index that cannot be read stops the install with
    one error line and the log, and nothing is installed."""
    machine = _A6Machine(tmp_path)
    machine.env["ONEX_INSTALL_INDEX_URL"] = (tmp_path / "no-such-index").as_uri()
    result = machine.run()
    screen = _a6_screen(result.stdout + result.stderr)
    assert result.returncode != 0, screen
    assert len([line for line in screen if line.startswith("Error:")]) == 1, screen
    assert "Details: ~/.onex/install.log" in screen, screen
    assert machine.installs() == []


def _a6_path_lines(path: Path, bin_dir: Path) -> list[str]:
    return [line for line in path.read_text().splitlines() if str(bin_dir) in line]


def test_installer_path_line_once_and_never_a_person_s_own(tmp_path: Path) -> None:
    """AC29 and amendment 4's AC18: one PATH line across re-runs, marked as the
    installer's, and a person's own lines left exactly as they were."""
    machine = _A6Machine(tmp_path)
    own = 'export FOO=1\n# my own line\nexport PATH="$HOME/bin:$PATH"\n'
    (machine.home / ".zshrc").write_text(own)
    assert machine.run().returncode == 0
    machine.publish("9.9.3")
    second = machine.run()
    assert second.returncode == 0, second.stdout + second.stderr
    text = (machine.home / ".zshrc").read_text()
    assert text.startswith(own), text
    assert len(_a6_path_lines(machine.home / ".zshrc", machine.bin)) == 1, text
    added = text[len(own) :]
    assert "onex" in added, text
    assert "#" in added, text
    assert "Successfully added" not in second.stdout + second.stderr


@pytest.mark.parametrize("shell", ["bash", "zsh-zdotdir", "fish"])
def test_installer_path_line_goes_to_the_shell_s_own_file(
    tmp_path: Path, shell: str
) -> None:
    """AC29 and amendment 4's AC18: the file each shell reads, named on screen."""
    machine = _A6Machine(
        tmp_path,
        shell={"bash": "/bin/bash", "fish": "/usr/bin/fish"}.get(shell, "/bin/zsh"),
    )
    if shell == "bash":
        name = ".bash_profile" if sys.platform == "darwin" else ".bashrc"
        target = machine.home / name
        shown = f"~/{name}"
    elif shell == "zsh-zdotdir":
        zdotdir = machine.home / ".config" / "zsh"
        zdotdir.mkdir(parents=True)
        machine.env["ZDOTDIR"] = str(zdotdir)
        target = zdotdir / ".zshrc"
        shown = "~/.config/zsh/.zshrc"
    else:
        target = machine.home / ".config" / "fish" / "config.fish"
        shown = "~/.config/fish/config.fish"
    result = machine.run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert target.exists(), list(machine.home.rglob("*"))
    assert len(_a6_path_lines(target, machine.bin)) == 1, target.read_text()
    if shell == "fish":
        assert "fish_add_path" in target.read_text()
    assert f"Successfully added onex to $PATH in {shown}" in _a6_screen(
        result.stdout + result.stderr
    )


def test_installer_path_line_skipped_when_told_or_read_only(tmp_path: Path) -> None:
    """AC29: --no-modify-path changes no file and prints the line to add; a
    read-only file is not forced; a bin folder already on PATH changes nothing.
    The control, the same machine with none of these, writes the line."""
    control = _A6Machine(tmp_path / "control")
    assert control.run().returncode == 0
    assert len(_a6_path_lines(control.home / ".zshrc", control.bin)) == 1

    to_add = 'export PATH="{told_bin}:$PATH"'
    told = _A6Machine(tmp_path / "told")
    result = told.run("--no-modify-path")
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (told.home / ".zshrc").exists()
    assert to_add.format(told_bin=told.bin) in _a6_screen(result.stdout + result.stderr)

    locked = _A6Machine(tmp_path / "locked")
    rc = locked.home / ".zshrc"
    rc.write_text("# mine\n")
    rc.chmod(0o444)
    result = locked.run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert rc.read_text() == "# mine\n"
    assert to_add.format(told_bin=locked.bin) in _a6_screen(
        result.stdout + result.stderr
    )

    present = _A6Machine(tmp_path / "present")
    present.env["PATH"] = f"{present.bin}:{present.env['PATH']}"
    result = present.run()
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert not (present.home / ".zshrc").exists()
    assert "Successfully added" not in output
    assert "Open a new terminal first" not in output


def test_installer_path_line_github_actions(tmp_path: Path) -> None:
    """AC29: in GitHub Actions the bin folder is added to GITHUB_PATH."""
    machine = _A6Machine(tmp_path)
    github_path = tmp_path / "github_path"
    github_path.write_text("")
    machine.env.update({"GITHUB_ACTIONS": "true", "GITHUB_PATH": str(github_path)})
    result = machine.run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert str(machine.bin) in github_path.read_text().splitlines()


def test_installer_case_screens_older_and_same(tmp_path: Path) -> None:
    """AC30: an older onex is updated and named; the same version changes nothing."""
    older = _A6Machine(tmp_path / "older", latest="9.9.2")
    older.preinstall("0.0.3")
    result = older.run()
    screen = _a6_untimed(result.stdout + result.stderr)
    assert result.returncode == 0, screen
    assert screen == ["Installed version: onex 0.0.3.", *_a6_installed(older)], screen

    same = _A6Machine(tmp_path / "same", latest="9.9.2")
    same.preinstall("9.9.2")
    result = same.run()
    screen = _a6_screen(result.stdout + result.stderr)
    assert result.returncode == 0, screen
    assert screen == [
        "Installed version: onex 9.9.2.",
        "Version 9.9.2 already installed",
    ], screen
    assert same.installs() == []


def test_installer_case_screens_failure(tmp_path: Path) -> None:
    """AC30 and amendment 4's AC16 in its new form: one error line and what to do,
    the log named, exit not 0, and uv's own reason kept in the log."""
    machine = _A6Machine(tmp_path)
    (machine.state / "install.fails").write_text(
        "error: Failed to fetch: https://pypi.org/simple/omnibase-core/\n"
        "  Caused by: dns error: failed to lookup address information\n"
    )
    code, raw, _ = machine.run_in_terminal()
    screen = _a6_screen(raw)
    assert code != 0, screen
    errors = [line for line in screen if line.startswith("Error:")]
    assert len(errors) == 1, screen
    after = screen[screen.index(errors[0]) + 1 :]
    assert after, screen
    assert not after[0].startswith("Details:"), screen
    assert "Details: ~/.onex/install.log" in after, screen
    assert "dns error" in (machine.home / ".onex" / "install.log").read_text()
    assert "dns error" not in raw


def test_installer_case_screens_help(tmp_path: Path) -> None:
    """AC30: --help shows the installer options, the main onex CLI commands and
    every onex TUI / command, /update included, and works when piped."""
    machine = _A6Machine(tmp_path)
    result = machine.run("--help")
    assert result.returncode == 0, result.stderr
    screen = _a6_screen(result.stdout + result.stderr)
    for line in (
        "onex Installer",
        "Usage: install.sh [options]",
        "-h, --help Show this help",
        "-v, --version <version> Install a specific version (e.g. 0.0.3)",
        "--no-modify-path Don't change shell config files (.zshrc, .bashrc)",
        "--uninstall Remove onex; your settings are kept",
        "--verbose Show every step",
        "After install, in a terminal (onex CLI):",
        "onex Open the onex TUI",
        "onex update Update onex; settings and login stay",
        "Inside the onex TUI, type / for:",
    ):
        assert line in screen, (line, screen)
    commands = yaml.safe_load(_A6_TUI_DESIGN.read_text())["customer_commands"]
    names = [entry[0] for entry in commands]
    assert "update" in names, names
    listed = " ".join(screen)
    for name in names:
        assert f"/{name}" in listed, (name, screen)
    assert machine.installs() == []


def test_installer_log_and_verbose(tmp_path: Path) -> None:
    """AC31: platform, uv, checksum and each package go to ~/.onex/install.log and
    not to the screen; --verbose shows the same detail on screen."""
    quiet = _a6_downloading_machine(tmp_path / "quiet")
    result = quiet.run()
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    log = (quiet.home / ".onex" / "install.log").read_text()
    detail = (_a6_native_target(), "0.13.8", quiet.digest, *_A6_PACKAGES)
    for item in detail:
        assert item in log, (item, log)
        assert item not in output, (item, output)

    loud = _a6_downloading_machine(tmp_path / "loud")
    result = loud.run("--verbose")
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    for item in (_a6_native_target(), "0.13.8", loud.digest, *_A6_PACKAGES):
        assert item in output, (item, output)


_A6_BROKEN_ONEX = """#!/bin/sh
echo "Traceback: onex cannot start" >&2
exit 1
"""


def _a6_installed_for_uninstall(root: Path, *, delegation_on: bool) -> _A6Machine:
    """An installer install of onex 9.9.2 whose onex no longer starts."""
    machine = _A6Machine(root)
    machine.preinstall("9.9.2")
    machine.stub("onex", _A6_BROKEN_ONEX, machine.bin)
    onex_home = machine.home / ".onex"
    onex_home.mkdir()
    (onex_home / "config.yaml").write_text("theme: dark\n")
    (onex_home / "install-receipt.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "bin_dir": str(machine.bin),
                "uv": None,
                "path_file": str(machine.home / ".zshrc"),
            },
            indent=2,
        )
        + "\n"
    )
    (machine.home / ".zshrc").write_text(
        "# mine\n\n# >>> onex installer >>>\n"
        f'export PATH="{machine.bin}:$PATH"\n# <<< onex installer <<<\n'
    )
    claude = machine.home / ".claude"
    claude.mkdir()
    (claude / "settings.json").write_text(
        json.dumps({"enabledPlugins": {"onex@omninode-tools": delegation_on}})
    )
    return machine


def test_onex_uninstall_from_the_install_line(tmp_path: Path) -> None:
    """AC34: `curl ... | bash -s -- --uninstall` removes onex and the installer's
    PATH line even when onex itself no longer starts, and keeps ~/.onex."""
    machine = _a6_installed_for_uninstall(tmp_path, delegation_on=False)
    result = machine.run("--uninstall")
    screen = _a6_screen(result.stdout + result.stderr)
    assert result.returncode == 0, screen
    assert screen[0] == "Installed version: onex 9.9.2.", screen
    assert screen[1:] == [
        "Uninstalling onex",
        "onex is uninstalled. Your settings in ~/.onex are kept.",
    ], screen
    assert not (machine.bin / "onex").exists()
    assert (machine.home / ".zshrc").read_text() == "# mine\n"
    assert (machine.home / ".onex" / "config.yaml").read_text() == "theme: dark\n"
    assert machine.installs() == []


def test_onex_uninstall_from_the_install_line_removes_the_uv_it_added(
    tmp_path: Path,
) -> None:
    """AC34: with onex broken, the install line's --uninstall also removes the uv
    the installer added (the one its record names) and keeps the person's own uv."""
    machine = _a6_installed_for_uninstall(tmp_path, delegation_on=False)
    added = machine.home / ".local" / "share" / "omninode" / "uv" / "uv"
    added.parent.mkdir(parents=True)
    shutil.copy2(machine.stubs / "uv", added)
    record = machine.home / ".onex" / "install-receipt.json"
    data = json.loads(record.read_text())
    data["uv"] = str(added)
    record.write_text(json.dumps(data, indent=2) + "\n")
    result = machine.run("--uninstall")
    screen = _a6_screen(result.stdout + result.stderr)
    assert result.returncode == 0, screen
    assert screen[-1] == "onex is uninstalled. Your settings in ~/.onex are kept.", (
        screen
    )
    assert not added.exists()
    assert not added.parent.exists()
    assert (machine.stubs / "uv").exists()
    assert (machine.home / ".zshrc").read_text() == "# mine\n"


def test_onex_uninstall_from_the_install_line_keeps_delegation_safe(
    tmp_path: Path,
) -> None:
    """AC34 and failure mode 9: with Claude Code delegation on and an onex that
    cannot switch it off, nothing is removed and the person is told what to do."""
    machine = _a6_installed_for_uninstall(tmp_path, delegation_on=True)
    before = (machine.home / ".zshrc").read_text()
    result = machine.run("--uninstall")
    screen = _a6_screen(result.stdout + result.stderr)
    assert result.returncode != 0, screen
    errors = [line for line in screen if line.startswith("Error:")]
    assert len(errors) == 1, screen
    assert "Claude Code" in " ".join(screen), screen
    assert (machine.bin / "onex").exists()
    assert (machine.home / ".zshrc").read_text() == before


def test_installer_ctrl_c_changes_nothing(tmp_path: Path) -> None:
    """Amendment 4's AC17, kept by amendment 6: Ctrl+C while uv works stops at
    once, says nothing was changed, stops uv, and leaves no onex and no PATH line."""
    machine = _A6Machine(tmp_path)
    machine.env["FAKE_INSTALL_SLEEP"] = "30"
    script_file = machine.state / "install.sh"
    script_file.write_text(machine.script)
    pid, master = pty.fork()
    if pid == 0:
        signal.signal(signal.SIGINT, signal.SIG_DFL)  # a test run may ignore it
        fd = os.open(script_file, os.O_RDONLY)
        os.dup2(fd, 0)
        os.close(fd)
        os.execve("/bin/bash", ["bash", "-s"], machine.env)
    raw = b""
    pressed = None
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        ready, _, _ = select.select([master], [], [], 0.1)
        if pressed is None and machine.installs():
            time.sleep(1)
            os.write(master, b"\x03")
            pressed = time.monotonic()
        if not ready:
            continue
        try:
            chunk = os.read(master, 4096)
        except OSError:
            break
        if not chunk:
            break
        raw += chunk
    else:
        os.kill(pid, 9)
    _, status = os.waitpid(pid, 0)
    os.close(master)
    ended = time.monotonic()
    screen = _a6_screen(raw.decode(errors="replace"))
    assert pressed is not None, screen
    assert os.waitstatus_to_exitcode(status) != 0, screen
    assert "Stopped. Nothing was changed." in screen, screen
    assert ended - pressed < 10, (ended - pressed, screen)
    assert not (machine.bin / "onex").exists()
    assert not (machine.home / ".zshrc").exists()


# ---------------------------------------------------------------------------
# OMN-25070 AC4, amendment 6: the curl installer on a real machine
# (-k curl_installer_same_release).
#
# The installer names no onex version: it installs the latest one on the package
# index, and fetches uv from releases.astral.sh. This section serves the rendered
# script, a local package index whose latest omninode-onex is the candidate wheel,
# and the pinned uv archive from a loopback stand-in for our domain, then pipes
# the script from curl into bash in an empty HOME with no uv on PATH.
# ---------------------------------------------------------------------------

_CURL_LAUNCHERS = {"onex"}
_CURL_TOOLS = (
    "bash", "curl", "tar", "mktemp", "awk", "sed", "grep", "uname", "basename",
    "cat", "cp", "mv", "mkdir", "rm", "chmod", "dirname", "env", "gzip",
    "sha256sum", "shasum", "perl", "ldd", "sysctl", "ln", "ls", "head", "tr",
    "readlink", "id", "cut", "tail", "date", "sleep", "sort", "wc", "tty",
    "stty", "tput", "kill", "ps", "find", "xargs", "touch", "printf", "sh",
)  # fmt: skip
_CURL_PROXY_KEYS = (
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy",
    "no_proxy", "SSL_CERT_FILE", "SSL_CERT_DIR",
)  # fmt: skip


def _curl_config() -> dict[str, Any]:
    config: dict[str, Any] = json.loads(_A6_REQUEST_FILE.read_text(encoding="utf-8"))
    return config


def _curl_target() -> str:
    """The uv release target of this host; an unsupported host skips, or fails
    when the whole journey is required (ONEX_E2E_REQUIRE_COMPLETE=1)."""
    system, machine = os.uname().sysname, os.uname().machine
    if system == "Linux" and machine == "x86_64":
        return "x86_64-unknown-linux-gnu"
    if system == "Linux" and machine in {"aarch64", "arm64"}:
        return "aarch64-unknown-linux-gnu"
    if system == "Darwin" and machine == "arm64":
        return "aarch64-apple-darwin"
    message = f"the curl installer journey does not run on {system} {machine}"
    if os.environ.get("ONEX_E2E_REQUIRE_COMPLETE") == "1":
        pytest.fail(message)
    pytest.skip(message)


def _curl_uv_archive(target: str, cache: Path) -> Path:
    """The pinned uv archive, from the mirror the installer itself names."""
    supplied = os.environ.get("ONEX_TEST_UV_TARBALL_DIR")
    if supplied:
        path = Path(supplied) / f"uv-{target}.tar.gz"
        assert path.is_file(), f"missing uv archive: {path}"
        return path
    config = _curl_config()
    base = config["uv_download_base_url"]
    assert urlsplit(base).hostname == "releases.astral.sh", base
    response = httpx.get(
        f"{base}/{config['uv_version']}/uv-{target}.tar.gz",
        follow_redirects=True,
        timeout=120,
    )
    response.raise_for_status()
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / f"uv-{target}.tar.gz"
    path.write_bytes(response.content)
    return path


def _curl_wheel(tmp_path: Path) -> tuple[Path, Path, str]:
    """The candidate wheel, a directory holding all wheels of its build and its
    version: it may pin the omnimarket built beside it, which PyPI gets first. The
    journey needs ONEX_TEST_ONEX_WHEEL, so a missing one skips, or fails when
    required."""
    supplied = os.environ.get("ONEX_TEST_ONEX_WHEEL")
    if supplied is None:
        message = "the curl installer journey needs ONEX_TEST_ONEX_WHEEL"
        if os.environ.get("ONEX_E2E_REQUIRE_COMPLETE") == "1":
            pytest.fail(message)
        pytest.skip(message)
    wheel = Path(supplied)
    assert wheel.is_file(), wheel
    links = tmp_path / "links"
    links.mkdir()
    for built in wheel.parent.glob("*.whl"):
        shutil.copy2(built, links / built.name)
    return wheel, links, wheel.name.split("-")[1]


def _curl_git_stub(directory: Path, log: Path) -> None:
    stub = directory / "git"
    stub.write_text(f'#!/bin/sh\necho "git $*" >> "{log}"\nexit 97\n')
    stub.chmod(0o755)


class _CurlSite:
    """The loopback stand-in for our domain: the script, the package index, uv."""

    def __init__(
        self,
        tmp_path: Path,
        archive: Path,
        target: str,
        *,
        latest: str,
        uname_stub: str | None = None,
    ) -> None:
        self.home = tmp_path / "home"
        self.home.mkdir()
        site = tmp_path / "site"
        uv_dir = site / "uv" / _curl_config()["uv_version"]
        index = site / "index" / "omninode-onex"
        for directory in (uv_dir, index):
            directory.mkdir(parents=True)
        script = HandlerOnexInstallerRender().handle(_a6_request()).script
        (site / "install.sh").write_text(script, encoding="utf-8")
        (index / "json").write_text(json.dumps({"info": {"version": latest}}))
        shutil.copy2(archive, uv_dir / f"uv-{target}.tar.gz")
        stubs = tmp_path / "stubs"
        stubs.mkdir()
        self.git_log = tmp_path / "git-called.log"
        _curl_git_stub(stubs, self.git_log)
        tools = tmp_path / "tools"
        tools.mkdir()
        for name in _CURL_TOOLS:
            found = shutil.which(name)
            if found is not None and not (name == "uname" and uname_stub):
                (tools / name).symlink_to(found)
        if uname_stub is not None:
            (tools / "uname").write_text(f"#!/bin/sh\n{uname_stub}\n")
            (tools / "uname").chmod(0o755)
        handler = type("_Handler", (_CurlHandler,), {"root": site})
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        scratch = tmp_path / "tmp"
        scratch.mkdir()
        self.env: dict[str, str] = {
            "HOME": str(self.home),
            "PATH": f"{stubs}:{tools}",
            "LANG": "C.UTF-8",
            "ONEX_INSTALL_UV_BASE_URL": f"{self.base}/uv",
            "ONEX_INSTALL_INDEX_URL": f"{self.base}/index",
            "TMPDIR": str(scratch),
        }
        for key in _CURL_PROXY_KEYS:
            if key in os.environ:
                self.env[key] = os.environ[key]
        if any(k in self.env for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy")):
            for key in ("NO_PROXY", "no_proxy"):
                known = self.env.get(key, "")
                self.env[key] = f"{known},127.0.0.1" if known else "127.0.0.1"

    def run(self, timeout: int = 900) -> subprocess.CompletedProcess[str]:
        """The install line: the script fetched by curl and piped into bash."""
        return subprocess.run(
            ["/bin/bash", "-c", f"curl -fsSL {self.base}/install.sh | bash"],
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class _CurlHandler(BaseHTTPRequestHandler):
    """Serves the files under ``root`` and nothing else."""

    root: Path

    def do_GET(self) -> None:
        path = self.root / self.path.split("?", 1)[0].lstrip("/")
        if not path.is_file():
            self.send_error(404)
            return
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        """No per-request log lines."""


@pytest.mark.release_proof
def test_curl_installer_same_release(tmp_path: Path) -> None:
    """AC4 (amendment 6): the candidate's script, fetched over HTTP from a local
    stand-in for our domain and piped from curl into bash in an empty HOME with no
    uv on PATH and a git stub, installs the pinned uv from the mirror after its
    sha256 matches, follows the package index's latest version (the candidate,
    which the script never names), runs the install with --no-build, never calls
    git and leaves exactly onex in uv's bin directory. The candidate wheel comes
    through find-links and every other distribution from PyPI."""
    _, links, version = _curl_wheel(tmp_path)
    target = _curl_target()
    archive = _curl_uv_archive(target, tmp_path / "cache")
    config = _curl_config()
    assert (
        hashlib.sha256(archive.read_bytes()).hexdigest() == config["uv_sha256"][target]
    )
    assert "version" not in config, "the installer manifest must name no version"
    site = _CurlSite(tmp_path, archive, target, latest=version)
    site.env["ONEX_INSTALL_FIND_LINKS"] = str(links)
    try:
        result = site.run()
    finally:
        site.stop()
    assert result.returncode == 0, f"stdout={result.stdout!r} stderr={result.stderr!r}"
    assert not site.git_log.exists(), site.git_log.read_text()
    assert [p for p in tmp_path.rglob(".git") if p.is_dir()] == []
    assert (
        f"omninode-onex=={version}" in (site.home / ".onex" / "install.log").read_text()
    )
    private = site.home / ".local" / "share" / "omninode" / "uv" / "uv"
    assert private.is_file()
    uv_reported = subprocess.run(
        [str(private), "--version"], capture_output=True, text=True, check=False
    ).stdout
    assert config["uv_version"] in uv_reported
    bin_dir = site.home / ".local" / "bin"
    assert {p.name for p in bin_dir.iterdir()} == _CURL_LAUNCHERS
    onex = subprocess.run(
        [str(bin_dir / "onex"), "--version"],
        env=site.env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert onex.returncode == 0, onex.stderr
    assert version in onex.stdout + onex.stderr


@pytest.mark.release_proof
def test_curl_installer_same_release_refuses_a_changed_uv(tmp_path: Path) -> None:
    """A uv archive whose sha256 differs from the pinned one is refused before
    anything is installed."""
    target = _curl_target()
    archive = _curl_uv_archive(target, tmp_path / "cache")
    assert (
        hashlib.sha256(archive.read_bytes()).hexdigest()
        == _curl_config()["uv_sha256"][target]
    ), "the unmodified archive must match its pin, or this control proves nothing"
    changed = tmp_path / f"changed-uv-{target}.tar.gz"
    changed.write_bytes(archive.read_bytes() + b"0")
    site = _CurlSite(tmp_path, changed, target, latest="9.9.2")
    try:
        result = site.run(timeout=300)
    finally:
        site.stop()
    assert result.returncode != 0
    assert "does not match its published sha256" in result.stderr
    assert not (site.home / ".local" / "share" / "omninode" / "uv" / "uv").exists()
    assert not (site.home / ".local" / "bin" / "onex").exists()
    assert not site.git_log.exists()


@pytest.mark.release_proof
def test_curl_installer_same_release_leaves_a_foreign_onex_alone(
    tmp_path: Path,
) -> None:
    """A foreign onex already in uv's bin directory (for example from pipx) makes
    the installer exit non-zero before installing, naming the file and the fix,
    and the file is left as it was; the plain uv install line fails on the same
    file, which shows the refusal is the installer's care and not a fixture."""
    _, links, version = _curl_wheel(tmp_path)
    target = _curl_target()
    archive = _curl_uv_archive(target, tmp_path / "cache")
    site = _CurlSite(tmp_path, archive, target, latest=version)
    site.env["ONEX_INSTALL_FIND_LINKS"] = str(links)
    foreign = site.home / ".local" / "bin" / "onex"
    foreign.parent.mkdir(parents=True)
    foreign.write_text(
        "#!/bin/sh\n# installed by pipx for another package\necho foreign\n"
    )
    foreign.chmod(0o700)
    before = foreign.read_bytes()
    try:
        result = site.run()
    finally:
        site.stop()
    assert result.returncode != 0
    assert str(foreign) in result.stderr
    assert "pipx uninstall" in result.stderr
    assert foreign.read_bytes() == before
    private = site.home / ".local" / "share" / "omninode" / "uv" / "uv"
    assert private.is_file()
    line = subprocess.run(
        [
            str(private), "tool", "install", "--python", "3.12", "--no-build",
            f"omninode-onex=={version}", "--find-links", str(links),
        ],
        env=site.env,
        capture_output=True,
        text=True,
        check=False,
        timeout=900,
    )  # fmt: skip
    assert line.returncode != 0
    assert "Executable already exists: onex" in line.stderr, line.stderr[-2000:]
    assert foreign.read_bytes() == before
    assert not site.git_log.exists()


@pytest.mark.release_proof
def test_curl_installer_same_release_refuses_windows_naming_wsl(
    tmp_path: Path,
) -> None:
    """Any other system is refused as not supported yet, naming WSL, before a
    download."""
    target = _curl_target()
    archive = _curl_uv_archive(target, tmp_path / "cache")
    uname = 'case "$1" in -m) echo x86_64 ;; *) echo MINGW64_NT-10.0-22631 ;; esac'
    site = _CurlSite(tmp_path, archive, target, latest="9.9.2", uname_stub=uname)
    try:
        result = site.run(timeout=120)
    finally:
        site.stop()
    assert result.returncode != 0
    assert "WSL" in result.stderr
    assert "not supported yet" in result.stderr
    assert not (site.home / ".local" / "share" / "omninode" / "uv").exists()
    assert not site.git_log.exists()
