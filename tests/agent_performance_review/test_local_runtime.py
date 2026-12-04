# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Exercise production APR composition against its own disposable process and SQLite."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import urlopen

import pytest

from omnimarket.models.agent_performance_review.enum_agent_performance_review_category import (
    EnumAgentPerformanceReviewCategory,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_form_entry import (
    ModelAgentPerformanceReviewFormRequest,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_requests import (
    ModelAgentPerformanceReviewFinishRequest,
    ModelAgentPerformanceReviewStartRequest,
)
from omnimarket.nodes.node_agent_performance_review_form_effect.runtime_agent_performance_review_local import (
    LocalFormHost,
    build_finish,
    build_start,
    initialize,
    load_settings,
    stop,
)

pytestmark = pytest.mark.unit


def test_real_local_lifecycle_and_review_link(tmp_path: Path) -> None:
    path = tmp_path / "settings" / "apr.json"
    initialize(path, data_dir=tmp_path / "data")
    settings = load_settings(path)
    assert path.stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "data" / "form-identity.key").stat().st_mode & 0o777 == 0o600
    try:
        host = LocalFormHost(settings, path)

        def start():
            return host.handle(
                ModelAgentPerformanceReviewFormRequest(operation="start")
            ).address

        with ThreadPoolExecutor(max_workers=3) as pool:
            addresses = list(pool.map(lambda _: start(), range(3)))
        assert addresses[0] == addresses[1] == addresses[2]
        req = ModelAgentPerformanceReviewStartRequest(
            request_id="local",
            title="Title",
            goal="Goal",
            success_criteria=("Done",),
            category=EnumAgentPerformanceReviewCategory.WRITING,
        )
        started = build_start(settings_path=path).handle(req)
        finished = build_finish(settings_path=path).handle(
            ModelAgentPerformanceReviewFinishRequest(
                task_id=started.task_id, event_id="done", result="Done"
            )
        )
        assert started.review_url == finished.review_url
        with urlopen(finished.review_url, timeout=3) as response:
            assert response.status == 200
            assert b"<!doctype html>" in response.read()
        with urlopen(finished.review_url + "api/card", timeout=3) as response:
            assert b"Title" in response.read()
        import socket

        from omnimarket.nodes.node_agent_performance_review_form_effect.form_host.control import (
            control_socket_path,
        )

        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(3)
            client.connect(str(control_socket_path(settings)))
            client.sendall(
                b'{"nonce":"000000000000000000000000000000000000000000000000", "operation":"stop", "proof":"invalid"}\n'
            )
            assert client.recv(100) == b""
        with urlopen(finished.review_url + "api/card", timeout=3) as response:
            assert response.status == 200
        assert stop(settings)
        reopened = build_start(settings_path=path).handle(req)
        assert reopened.review_url == finished.review_url
        with urlopen(reopened.review_url + "api/card", timeout=3) as response:
            assert b"Title" in response.read()
    finally:
        assert stop(settings)


@pytest.mark.parametrize("flag", ["--settings", "--overlay"])
def test_click_entry_initializes_private_settings(tmp_path: Path, flag: str) -> None:
    from click.testing import CliRunner

    from omnimarket.nodes.node_agent_performance_review_form_effect.cli import (
        performance_review_group,
    )

    settings = tmp_path / "settings" / "apr.json"
    result = CliRunner().invoke(
        performance_review_group,
        [flag, str(settings), "init", "--data-dir", str(tmp_path / "data")],
    )
    assert result.exit_code == 0, result.output
    assert settings.is_file()


def test_untrusted_listener_is_never_adopted(tmp_path: Path) -> None:
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from omnimarket.models.agent_performance_review.model_agent_performance_review_error import (
        AgentPerformanceReviewError,
        EnumAgentPerformanceReviewErrorCode,
    )

    path = tmp_path / "settings" / "apr.json"
    initialize(path, data_dir=tmp_path / "data")
    settings = load_settings(path)

    class Stranger(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *args):
            pass

    server = HTTPServer((settings.form.bind_host, settings.form.port), Stranger)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with pytest.raises(AgentPerformanceReviewError) as exc:
            LocalFormHost(settings, path).handle(
                ModelAgentPerformanceReviewFormRequest(operation="start")
            )
        assert (
            exc.value.error.code
            == EnumAgentPerformanceReviewErrorCode.FORM_HOST_UNAVAILABLE
        )
        assert not (tmp_path / "data" / "form-process.json").exists()
    finally:
        server.shutdown()
        thread.join(timeout=3)
        server.server_close()


@pytest.mark.parametrize("kind", ["store", "form"])
def test_native_effect_contract_loads_and_binds(kind: str) -> None:
    from importlib import import_module
    from typing import get_type_hints

    from omnibase_core.contracts.contract_loader import load_contract
    from omnibase_core.models.contracts.subcontracts.model_protocol_dependency import (
        ModelProtocolDependency,
    )

    nodes = Path(__file__).resolve().parents[2] / "src" / "omnimarket" / "nodes"
    node = f"node_agent_performance_review_{kind}_effect"
    contract = load_contract(nodes / node / "contract.yaml")
    assert contract["name"] == node
    for dependency in contract["protocol_dependencies"]:
        ModelProtocolDependency.model_validate(dependency)
    module = import_module(contract["handler"]["module"])
    handler = getattr(module, contract["handler"]["class"])
    hints = get_type_hints(handler.handle)
    assert hints["request"].__name__ == contract["input_model"]["name"]
    assert hints["return"].__name__ == contract["output_model"]["name"]
    runtime, builder = contract["runtime"]["build"].split(":")
    assert callable(getattr(import_module(runtime), builder))


def test_unguarded_daemon_rejected_before_store_open(tmp_path: Path) -> None:
    import subprocess
    import sys

    from omnimarket.nodes.node_agent_performance_review_form_effect.form_host.control import (
        control_socket_path,
    )

    path = tmp_path / "settings" / "apr.json"
    initialize(path, data_dir=tmp_path / "data")
    settings = load_settings(path)
    process = subprocess.run(
        [
            sys.executable,
            "-m",
            "omnimarket.nodes.node_agent_performance_review_form_effect.cli",
            "--settings",
            str(path),
            "serve-guarded",
        ],
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert process.returncode != 0
    assert b"network guard is required" in process.stderr
    assert not control_socket_path(settings).exists()
    assert not list((tmp_path / "data").glob("*.sqlite*"))


def test_startup_timeout_terminates_the_spawned_child(
    tmp_path: Path, monkeypatch
) -> None:
    from omnimarket.models.agent_performance_review.model_agent_performance_review_error import (
        AgentPerformanceReviewError,
        EnumAgentPerformanceReviewErrorCode,
        ModelAgentPerformanceReviewError,
    )
    from omnimarket.nodes.node_agent_performance_review_form_effect import (
        runtime_agent_performance_review_local as runtime,
    )

    path = tmp_path / "settings" / "apr.json"
    initialize(path, data_dir=tmp_path / "data")
    settings = load_settings(path)

    class Child:
        terminated = False

        def poll(self):
            return None

        def terminate(self):
            self.terminated = True

    child = Child()
    calls = iter([False, None])

    def probe(*_args):
        if next(calls) is False:
            return False
        raise AgentPerformanceReviewError(
            ModelAgentPerformanceReviewError(
                code=EnumAgentPerformanceReviewErrorCode.TIMEOUT
            )
        )

    monkeypatch.setattr(runtime, "_probe", probe)
    monkeypatch.setattr(runtime.subprocess, "Popen", lambda *_a, **_kw: child)
    with pytest.raises(AgentPerformanceReviewError) as exc:
        LocalFormHost(settings, path).handle(
            ModelAgentPerformanceReviewFormRequest(operation="start")
        )
    assert exc.value.error.code == EnumAgentPerformanceReviewErrorCode.TIMEOUT
    assert child.terminated


def test_uninitialized_status_and_stop_are_read_only(tmp_path: Path) -> None:
    from click.testing import CliRunner

    from omnimarket.nodes.node_agent_performance_review_form_effect.cli import (
        performance_review_group,
    )

    path = tmp_path / "missing" / "settings.json"
    runner = CliRunner()
    for command in ("status", "stop"):
        result = runner.invoke(
            performance_review_group, ["--settings", str(path), command]
        )
        assert result.exit_code == 0, result.output
        assert result.output.strip() == "not running"
    assert list(tmp_path.iterdir()) == []


def test_concurrent_initialization_publishes_one_stable_configuration(
    tmp_path: Path,
) -> None:
    path = tmp_path / "settings" / "apr.json"
    data = tmp_path / "data"
    with ThreadPoolExecutor(max_workers=8) as pool:
        paths = list(pool.map(lambda _: initialize(path, data_dir=data), range(8)))
    assert paths == [path] * 8
    initial = load_settings(path)
    initial_key = (data / "form-identity.key").read_bytes()
    assert len(initial_key) == 32
    assert initialize(path, data_dir=data) == path
    assert load_settings(path) == initial
    assert (data / "form-identity.key").read_bytes() == initial_key
    assert not list(path.parent.glob("*.tmp"))


def test_settings_and_key_symlinks_are_rejected(tmp_path: Path) -> None:
    from click.testing import CliRunner

    from omnimarket.nodes.node_agent_performance_review_form_effect.cli import (
        performance_review_group,
    )

    parent = tmp_path / "config"
    parent.mkdir()
    path = parent / "apr.json"
    path.symlink_to(tmp_path / "missing.json")
    runner = CliRunner()
    for command in ("status", "stop", "init"):
        result = runner.invoke(
            performance_review_group, ["--settings", str(path), command]
        )
        assert result.exit_code != 0
    path.unlink()
    data = tmp_path / "data"
    data.mkdir(mode=0o700)
    (data / "form-identity.key").symlink_to(tmp_path / "missing-key")
    with pytest.raises(OSError, match="Too many levels"):
        initialize(path, data_dir=data)
    assert not path.exists()


def test_actual_contracts_drive_all_four_dependency_bindings(
    tmp_path: Path, monkeypatch
) -> None:
    from omnimarket.nodes.node_agent_performance_review_finish_orchestrator.handlers.handler_finish_task import (
        HandlerAgentPerformanceReviewFinishTask,
    )
    from omnimarket.nodes.node_agent_performance_review_form_effect import (
        runtime_agent_performance_review_local as runtime,
    )
    from omnimarket.nodes.node_agent_performance_review_start_orchestrator.handlers.handler_start_task import (
        HandlerAgentPerformanceReviewStartTask,
    )

    path = tmp_path / "settings" / "apr.json"
    initialize(path, data_dir=tmp_path / "data")
    seen = []
    resolve = runtime._resolve

    def observe(contract, providers):
        result = resolve(contract, providers)
        seen.append((contract["name"], set(result)))
        return result

    monkeypatch.setattr(runtime, "_resolve", observe)
    assert isinstance(
        runtime.build_start(settings_path=path), HandlerAgentPerformanceReviewStartTask
    )
    assert isinstance(
        runtime.build_finish(settings_path=path),
        HandlerAgentPerformanceReviewFinishTask,
    )
    assert seen == [
        ("node_agent_performance_review_store_effect", {"clock"}),
        ("node_agent_performance_review_form_effect", {"lifecycle"}),
        (
            "node_agent_performance_review_start_orchestrator",
            {"store", "form_host", "clock", "deadline"},
        ),
        ("node_agent_performance_review_store_effect", {"clock"}),
        ("node_agent_performance_review_form_effect", {"lifecycle"}),
        (
            "node_agent_performance_review_finish_orchestrator",
            {"store", "form_host", "clock", "deadline"},
        ),
    ]


def test_lifecycle_lock_timeout_does_not_start_server(tmp_path: Path) -> None:
    import time

    from omnimarket.models.agent_performance_review.model_agent_performance_review_error import (
        AgentPerformanceReviewError,
        EnumAgentPerformanceReviewErrorCode,
    )
    from omnimarket.nodes.node_agent_performance_review_form_effect import (
        runtime_agent_performance_review_local as runtime,
    )

    path = tmp_path / "settings" / "apr.json"
    initialize(path, data_dir=tmp_path / "data")
    settings = load_settings(path)
    with (
        runtime._lock(settings, None),
        pytest.raises(AgentPerformanceReviewError) as exc,
    ):
        LocalFormHost(settings, path).handle(
            ModelAgentPerformanceReviewFormRequest(
                operation="start", deadline=time.monotonic() + 0.05
            )
        )
    assert exc.value.error.code == EnumAgentPerformanceReviewErrorCode.TIMEOUT


def test_old_or_unproven_control_listener_is_not_reused(tmp_path: Path) -> None:
    import socket
    import threading

    from omnimarket.models.agent_performance_review.model_agent_performance_review_error import (
        AgentPerformanceReviewError,
        EnumAgentPerformanceReviewErrorCode,
    )
    from omnimarket.nodes.node_agent_performance_review_form_effect.form_host.control import (
        control_socket_path,
    )
    from omnimarket.nodes.node_agent_performance_review_store_effect.sqlite_store.private_files import (
        ensure_private_directory,
    )

    path = tmp_path / "settings" / "apr.json"
    initialize(path, data_dir=tmp_path / "data")
    settings = load_settings(path)
    endpoint = control_socket_path(settings)
    ensure_private_directory(endpoint.parent)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(endpoint))
    endpoint.chmod(0o600)
    listener.listen(4)
    listener.settimeout(0.2)
    stop_event = threading.Event()

    def serve_old():
        while not stop_event.is_set():
            try:
                conn, _ = listener.accept()
            except TimeoutError:
                continue
            with conn:
                conn.settimeout(0.2)
                try:
                    conn.recv(1024)
                    conn.sendall(b'{"version":1,"pid":123,"proof":"legacy"}\n')
                except OSError:
                    pass

    thread = threading.Thread(target=serve_old, daemon=True)
    thread.start()
    try:
        with pytest.raises(AgentPerformanceReviewError) as exc:
            LocalFormHost(settings, path).handle(
                ModelAgentPerformanceReviewFormRequest(operation="start")
            )
        assert (
            exc.value.error.code
            == EnumAgentPerformanceReviewErrorCode.FORM_HOST_UNAVAILABLE
        )
        assert endpoint.exists()
    finally:
        stop_event.set()
        thread.join(timeout=3)
        listener.close()
        endpoint.unlink()


def test_discovery_providers_are_real_and_use_guarded_lifecycle(tmp_path: Path) -> None:
    from omnibase_spi.protocols.core.protocol_clock import ProtocolClock

    from omnimarket.nodes.node_agent_performance_review_form_effect.handlers.handler_form_host import (
        HandlerAgentPerformanceReviewFormHost,
    )
    from omnimarket.nodes.node_agent_performance_review_form_effect.runtime_agent_performance_review_local import (
        mcp_providers,
    )
    from omnimarket.nodes.node_agent_performance_review_store_effect.handlers.handler_store import (
        HandlerAgentPerformanceReviewStore,
    )
    from omnimarket.protocols.protocol_agent_performance_review_form_host import (
        ProtocolAgentPerformanceReviewFormHost,
    )
    from omnimarket.protocols.protocol_agent_performance_review_store import (
        ProtocolAgentPerformanceReviewStore,
    )
    from omnimarket.protocols.protocol_call_deadline import ProtocolCallDeadline

    path = tmp_path / "settings" / "apr.json"
    initialize(path, data_dir=tmp_path / "data")
    providers = mcp_providers(settings_path=path)
    assert set(providers) == {
        ProtocolAgentPerformanceReviewStore,
        ProtocolAgentPerformanceReviewFormHost,
        ProtocolClock,
        ProtocolCallDeadline,
    }
    assert isinstance(
        providers[ProtocolAgentPerformanceReviewStore],
        HandlerAgentPerformanceReviewStore,
    )
    form = providers[ProtocolAgentPerformanceReviewFormHost]
    assert isinstance(form, HandlerAgentPerformanceReviewFormHost)
    assert form._lifecycle.inherit_guard is True


def test_first_initialization_converges_across_processes(tmp_path: Path) -> None:
    import subprocess
    import sys

    path = tmp_path / "settings" / "apr.json"
    data = tmp_path / "data"
    script = (
        "from pathlib import Path; import sys; "
        "from omnimarket.nodes.node_agent_performance_review_form_effect."
        "runtime_agent_performance_review_local import initialize; "
        "initialize(Path(sys.argv[1]), data_dir=Path(sys.argv[2]))"
    )

    def run_once(_index: int):
        return subprocess.run(
            [sys.executable, "-c", script, str(path), str(data)],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(run_once, range(4)))
    assert all(result.returncode == 0 for result in results), [
        r.stderr for r in results
    ]
    first = load_settings(path)
    assert first.form.port > 0
    assert len((data / "form-identity.key").read_bytes()) == 32
    assert load_settings(path) == first


def test_contract_resolution_refuses_missing_required_provider() -> None:
    from omnibase_core.errors.model_onex_error import ModelOnexError

    from omnimarket.nodes.node_agent_performance_review_form_effect import (
        runtime_agent_performance_review_local as runtime,
    )

    contract = runtime._node_contract(
        "node_agent_performance_review_start_orchestrator"
    )
    with pytest.raises(ModelOnexError, match="Failed to resolve required protocol"):
        runtime._resolve(contract, {})


@pytest.fixture
def isolated_apr_settings_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolate APR settings checks from the developer's home and environment."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name in (
        "OMNIMARKET_APR_SETTINGS",
        "ONEX_SKILL_OVERLAY_ROOTS",
        "OMNIBASE_PATH",
        "OMNI_HOME",
    ):
        monkeypatch.delenv(name, raising=False)
    return home


def _write_apr_settings_snapshot(home: Path, value: object) -> None:
    import yaml

    path = (
        home
        / ".local/state/onex/overlay-store"
        / "node_agent_performance_review_form_effect"
        / "overlay.yaml"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"OMNIMARKET_APR_SETTINGS": value}))
    path.chmod(0o600)


def test_default_settings_path_uses_packaged_contract_and_home(
    isolated_apr_settings_home: Path,
) -> None:
    from omnimarket.nodes.node_agent_performance_review_form_effect import (
        runtime_agent_performance_review_local as runtime,
    )

    contract = runtime._node_contract("node_agent_performance_review_form_effect")
    assert contract["config"]["settings_path"] == {
        "env_var": "OMNIMARKET_APR_SETTINGS",
        "default": "~/.config/omnimarket/apr.json",
    }
    assert runtime.default_settings_path() == (
        isolated_apr_settings_home / ".config/omnimarket/apr.json"
    )


def test_default_settings_path_consumes_contract_not_a_python_default(
    isolated_apr_settings_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_agent_performance_review_form_effect import (
        runtime_agent_performance_review_local as runtime,
    )

    contract = runtime._node_contract("node_agent_performance_review_form_effect")
    contract["config"]["settings_path"]["default"] = "~/.config/other/apr.json"
    monkeypatch.setattr(runtime, "_node_contract", lambda _name: contract)
    assert runtime.default_settings_path() == (
        isolated_apr_settings_home / ".config/other/apr.json"
    )


def test_settings_store_snapshot_overrides_contract_default(
    isolated_apr_settings_home: Path,
) -> None:
    from omnimarket.nodes.node_agent_performance_review_form_effect import (
        runtime_agent_performance_review_local as runtime,
    )

    expected = isolated_apr_settings_home / "custom" / "apr.json"
    _write_apr_settings_snapshot(isolated_apr_settings_home, str(expected))
    assert runtime.default_settings_path() == expected


@pytest.mark.parametrize("value", ["", "   ", "relative/apr.json", 5, None, []])
def test_settings_store_rejects_invalid_path_values(
    isolated_apr_settings_home: Path, value: object
) -> None:
    from omnimarket.nodes.node_agent_performance_review_form_effect import (
        runtime_agent_performance_review_local as runtime,
    )

    _write_apr_settings_snapshot(isolated_apr_settings_home, value)
    with pytest.raises(
        ValueError, match=r"(?i)(OMNIMARKET_APR_SETTINGS|absolute|non-empty)"
    ):
        runtime.default_settings_path()


def test_private_overlay_clone_is_not_a_settings_store_snapshot(
    isolated_apr_settings_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_agent_performance_review_form_effect import (
        runtime_agent_performance_review_local as runtime,
    )

    private = (
        isolated_apr_settings_home
        / Path(
            runtime._node_contract("node_overlay_roots_resolve_effect")["config"][
                "canonical_clone_relpaths"
            ][0]
        ).parent
        / "node_agent_performance_review_form_effect/overlay.yaml"
    )
    private.parent.mkdir(parents=True)
    private.write_text("OMNIMARKET_APR_SETTINGS: /unrelated/private/apr.json\n")
    assert runtime.default_settings_path() == (
        isolated_apr_settings_home / ".config/omnimarket/apr.json"
    )


def test_legacy_environment_can_confirm_but_not_override_store(
    isolated_apr_settings_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_agent_performance_review_form_effect import (
        runtime_agent_performance_review_local as runtime,
    )

    expected = isolated_apr_settings_home / "custom" / "apr.json"
    _write_apr_settings_snapshot(isolated_apr_settings_home, str(expected))
    monkeypatch.setenv("OMNIMARKET_APR_SETTINGS", str(expected))
    assert runtime.default_settings_path() == expected
    monkeypatch.setenv("OMNIMARKET_APR_SETTINGS", str(expected.parent / "other.json"))
    with pytest.raises(ValueError, match=r"(?i)(overlay|settings.store|migrat)"):
        runtime.default_settings_path()


def test_legacy_environment_cannot_override_contract_default(
    isolated_apr_settings_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_agent_performance_review_form_effect import (
        runtime_agent_performance_review_local as runtime,
    )

    default = isolated_apr_settings_home / ".config/omnimarket/apr.json"
    monkeypatch.setenv("OMNIMARKET_APR_SETTINGS", str(default))
    assert runtime.default_settings_path() == default
    monkeypatch.setenv(
        "OMNIMARKET_APR_SETTINGS", str(isolated_apr_settings_home / "other.json")
    )
    with pytest.raises(ValueError, match=r"(?i)(overlay|settings.store|migrat)"):
        runtime.default_settings_path()


def test_settings_store_snapshots_are_scoped_to_each_home(
    isolated_apr_settings_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_agent_performance_review_form_effect import (
        runtime_agent_performance_review_local as runtime,
    )

    first = isolated_apr_settings_home
    second = first.parent / "another-home"
    second.mkdir()
    first_path = first / "data" / "apr.json"
    second_path = second / "data" / "apr.json"
    _write_apr_settings_snapshot(first, str(first_path))
    _write_apr_settings_snapshot(second, str(second_path))
    assert runtime.default_settings_path() == first_path
    monkeypatch.setenv("HOME", str(second))
    assert runtime.default_settings_path() == second_path
