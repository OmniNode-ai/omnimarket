# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Local APR composition and authenticated loopback service lifecycle."""

from __future__ import annotations

import fcntl
import os
import secrets
import socket
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnibase_infra.models.dispatch.model_system_clock import SYSTEM_CLOCK
from pydantic import BaseModel, ConfigDict

from omnimarket.handlers.node_overlay_reader import OVERLAY_ROOTS_ENV, load_node_overlay
from omnimarket.handlers.node_overlay_resolved_roots import registry_root_from
from omnimarket.models.agent_performance_review.model_agent_performance_review_error import (
    AgentPerformanceReviewError,
    EnumAgentPerformanceReviewErrorCode,
    ModelAgentPerformanceReviewError,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_form import (
    ModelAgentPerformanceReviewFormFacts,
    ModelAgentPerformanceReviewFormOverlay,
    ModelAgentPerformanceReviewSettingsPathOverlay,
    ModelAgentPerformanceReviewStoreOverlay,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_form_entry import (
    ModelAgentPerformanceReviewFormRequest,
    ModelAgentPerformanceReviewFormResult,
)
from omnimarket.models.overlay_roots import (
    EnumOverlayRootSource,
    ModelOverlayRootsRequest,
)
from omnimarket.nodes.node_agent_performance_review_form_effect.form_host.address import (
    form_address,
)
from omnimarket.nodes.node_agent_performance_review_store_effect.handlers.handler_store import (
    HandlerAgentPerformanceReviewStore,
)
from omnimarket.nodes.node_agent_performance_review_store_effect.sqlite_store.private_files import (
    ensure_private_directory,
)
from omnimarket.nodes.node_overlay_roots_resolve_effect.handlers.handler_overlay_roots_resolve import (
    HandlerOverlayRootsResolve,
)
from omnimarket.protocols.protocol_call_deadline import ProtocolCallDeadline

if TYPE_CHECKING:
    from omnimarket.nodes.node_agent_performance_review_finish_orchestrator.handlers.handler_finish_task import (
        HandlerAgentPerformanceReviewFinishTask,
    )
    from omnimarket.nodes.node_agent_performance_review_start_orchestrator.handlers.handler_start_task import (
        HandlerAgentPerformanceReviewStartTask,
    )


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    store: ModelAgentPerformanceReviewStoreOverlay
    form: ModelAgentPerformanceReviewFormOverlay
    facts: ModelAgentPerformanceReviewFormFacts


class MonotonicCallDeadline:
    def __init__(self, timeout_s: float = 30.0) -> None:
        if not 0 < timeout_s <= 300:
            raise ValueError("Invalid call timeout")
        self.timeout_s = timeout_s

    def expires_at(self) -> float:
        return time.monotonic() + self.timeout_s


def default_settings_path() -> Path:
    """Use the form contract's default or the value published by the settings store."""
    node = "node_agent_performance_review_form_effect"
    declaration = _node_contract(node)["config"]["settings_path"]
    name = declaration["env_var"]
    request = ModelOverlayRootsRequest(
        home=str(Path.home()),
        registry_root=registry_root_from(),
        declared_roots=tuple(
            filter(None, os.environ.get(OVERLAY_ROOTS_ENV, "").split(os.pathsep))
        ),
    )
    roots = HandlerOverlayRootsResolve().handle(request).roots
    store_roots = [
        root.path for root in roots if root.source == EnumOverlayRootSource.STORE
    ]
    overlay = load_node_overlay(
        node,
        fields=frozenset({name}),
        environ={OVERLAY_ROOTS_ENV: os.pathsep.join(store_roots)},
    )
    effective = ModelAgentPerformanceReviewSettingsPathOverlay.model_validate(
        {name: declaration["default"]} | overlay
    )
    path = Path(effective.settings_path).expanduser()
    # Older trial launchers set this variable. A different value must never silently
    # select a new database or strand a review at its previously issued link.
    legacy = os.environ.get("OMNIMARKET_APR_SETTINGS")
    if legacy is not None and (not legacy.strip() or Path(legacy).expanduser() != path):
        raise ValueError(
            f"To keep existing reviews, publish the same {name} path in the {node} "
            "settings-store overlay before removing the old environment override"
        )
    return path


def _error(code: EnumAgentPerformanceReviewErrorCode) -> AgentPerformanceReviewError:
    return AgentPerformanceReviewError(ModelAgentPerformanceReviewError(code=code))


def _private_read(path: Path) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        st = os.fstat(fd)
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_uid != os.geteuid()
            or stat.S_IMODE(st.st_mode) != 0o600
        ):
            raise ValueError("Expected an owner-only file")
        with os.fdopen(fd, "rb", closefd=False) as f:
            return f.read(1024 * 1024)
    finally:
        os.close(fd)


def _private_create(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb", closefd=False) as f:
            f.write(data)
            f.flush()
            os.fsync(fd)
    finally:
        os.close(fd)


def load_settings(path: Path | None = None) -> Settings:
    try:
        return Settings.model_validate_json(
            _private_read(path or default_settings_path())
        )
    except (OSError, ValueError):
        raise _error(
            EnumAgentPerformanceReviewErrorCode.FORM_HOST_UNAVAILABLE
        ) from None


def _atomic_create(path: Path, data: bytes) -> None:
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(8)}.tmp")
    _private_create(temporary, data)
    try:
        os.link(temporary, path, follow_symlinks=False)
    finally:
        temporary.unlink()


def _exists_without_following(path: Path) -> bool:
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def load_settings_if_present(path: Path) -> Settings | None:
    """Observe absent settings without creating a directory, key, or lock."""
    if not _exists_without_following(path):
        return None
    return load_settings(path)


def initialize(path: Path | None = None, *, data_dir: Path | None = None) -> Path:
    path = (path or default_settings_path()).expanduser().absolute()
    data_dir = (
        data_dir or Path("~/.local/share/omnimarket/apr").expanduser()
    ).absolute()
    ensure_private_directory(path.parent)
    lock_path = path.with_name(f".{path.name}.init.lock")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
            raise ValueError("Invalid initialization lock")
        os.fchmod(fd, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        if _exists_without_following(path):
            existing = load_settings(path)
            identity_key(existing)
            return path
        ensure_private_directory(data_dir)
        key = data_dir / "form-identity.key"
        try:
            _atomic_create(key, secrets.token_bytes(32))
        except FileExistsError:
            if len(_private_read(key)) != 32:
                raise ValueError("Invalid local form identity key") from None
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        settings = Settings(
            store=ModelAgentPerformanceReviewStoreOverlay(
                data_dir=data_dir, sqlite_busy_timeout_ms=3000
            ),
            form=ModelAgentPerformanceReviewFormOverlay(
                bind_host="127.0.0.1",
                port=port,
                startup_timeout_s=10.0,
                probe_timeout_s=1.0,
                read_timeout_s=5.0,
                max_body_bytes=65536,
            ),
            facts=ModelAgentPerformanceReviewFormFacts(
                process_stamp_argv=("ps",), review_path_prefix="/review/"
            ),
        )
        _atomic_create(path, (settings.model_dump_json(indent=2) + "\n").encode())
        return path
    finally:
        os.close(fd)


class LocalStore(HandlerAgentPerformanceReviewStore):
    """Convenience wrapper for CLI and form process composition."""

    def __init__(self, settings: Settings) -> None:
        super().__init__(overlay=settings.store, clock=SYSTEM_CLOCK)


def identity_key(settings: Settings) -> bytes:
    key = _private_read(settings.store.data_dir / "form-identity.key")
    if len(key) != 32:
        raise ValueError("Invalid local form identity key")
    return key


def _probe(settings: Settings, deadline: float | None = None) -> bool:
    from omnimarket.nodes.node_agent_performance_review_form_effect.form_host.control import (
        identify,
    )

    timeout = settings.form.probe_timeout_s
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _error(EnumAgentPerformanceReviewErrorCode.TIMEOUT)
        timeout = min(timeout, remaining)
    return identify(settings, identity_key(settings), timeout) is not None


@contextmanager
def _lock(settings: Settings, deadline: float | None) -> Iterator[None]:
    ensure_private_directory(settings.store.data_dir)
    fd = os.open(
        settings.store.data_dir / "form.lock",
        os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
        0o600,
    )
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
            raise _error(EnumAgentPerformanceReviewErrorCode.FORM_HOST_UNAVAILABLE)
        os.fchmod(fd, 0o600)
        while True:
            if deadline is not None and time.monotonic() >= deadline:
                raise _error(EnumAgentPerformanceReviewErrorCode.TIMEOUT)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(0.02)
        yield
    finally:
        os.close(fd)


class LocalFormHost:
    def __init__(
        self, settings: Settings, settings_path: Path, *, inherit_guard: bool = False
    ):
        self.settings, self.settings_path = settings, settings_path
        self.inherit_guard = inherit_guard

    def handle(
        self, request: ModelAgentPerformanceReviewFormRequest
    ) -> ModelAgentPerformanceReviewFormResult:
        if request.operation != "start":
            raise _error(EnumAgentPerformanceReviewErrorCode.FORM_HOST_UNAVAILABLE)
        settings = self.settings
        try:
            with _lock(settings, request.deadline):
                if not _probe(settings, request.deadline):
                    from omnimarket.nodes.node_agent_performance_review_form_effect.form_host.control import (
                        prepare_control,
                    )

                    prepare_control(settings)
                    proc = subprocess.Popen(
                        [
                            sys.executable,
                            "-m",
                            "omnimarket.nodes.node_agent_performance_review_form_effect.cli",
                            "--settings",
                            str(self.settings_path),
                            "serve-guarded" if self.inherit_guard else "serve",
                        ],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                        close_fds=True,
                    )
                    try:
                        until = min(
                            time.monotonic() + settings.form.startup_timeout_s,
                            request.deadline
                            if request.deadline is not None
                            else float("inf"),
                        )
                        while time.monotonic() < until:
                            if (
                                _probe(settings, request.deadline)
                                or proc.poll() is not None
                            ):
                                break
                            time.sleep(0.05)
                        if (
                            not _probe(settings, request.deadline)
                            or proc.poll() is not None
                        ):
                            raise _error(
                                EnumAgentPerformanceReviewErrorCode.FORM_HOST_UNAVAILABLE
                            )
                    except Exception:
                        if proc.poll() is None:
                            with suppress(OSError):
                                proc.terminate()
                        raise
                if (
                    request.deadline is not None
                    and time.monotonic() >= request.deadline
                ):
                    raise _error(EnumAgentPerformanceReviewErrorCode.TIMEOUT)
                return ModelAgentPerformanceReviewFormResult(
                    status="running",
                    address=form_address(settings.form, settings.facts),
                )
        except AgentPerformanceReviewError:
            raise
        except (OSError, ValueError, subprocess.SubprocessError):
            raise _error(
                EnumAgentPerformanceReviewErrorCode.FORM_HOST_UNAVAILABLE
            ) from None


def stop(settings: Settings, deadline: float | None = None) -> bool:
    with _lock(settings, deadline):
        from omnimarket.nodes.node_agent_performance_review_form_effect.form_host.control import (
            identify,
        )

        timeout = settings.form.probe_timeout_s
        if deadline is not None:
            timeout = min(timeout, max(0.0, deadline - time.monotonic()))
            if timeout <= 0:
                raise _error(EnumAgentPerformanceReviewErrorCode.TIMEOUT)
        authenticated_pid = identify(
            settings, identity_key(settings), timeout, operation="stop"
        )
        if authenticated_pid is None:
            return False
        until = min(
            time.monotonic() + settings.form.startup_timeout_s, deadline or float("inf")
        )
        while time.monotonic() < until:
            if not _probe(settings, deadline):
                return True
            time.sleep(0.05)
        raise _error(EnumAgentPerformanceReviewErrorCode.TIMEOUT)


def _node_contract(node: str) -> dict[str, Any]:
    from importlib.resources import files

    import yaml

    contract: object = yaml.safe_load(
        files(f"omnimarket.nodes.{node}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    if not isinstance(contract, dict):
        raise ValueError(f"Expected a mapping in {node} contract")
    return contract


def _resolve(
    contract: dict[str, Any], providers: dict[type, object]
) -> dict[str, object | None]:
    """Register explicitly scoped providers and resolve the contract's bindings."""
    from omnibase_core.models.container.model_onex_container import ModelONEXContainer
    from omnibase_core.models.contracts.subcontracts.model_protocol_dependency import (
        ModelProtocolDependency,
    )
    from omnibase_core.resolution import resolve_protocol_dependencies
    from omnibase_core.utils.util_run_coro_sync import run_coro_sync

    container = ModelONEXContainer()
    try:
        for protocol, provider in providers.items():
            run_coro_sync(
                container.service_registry.register_instance(protocol, provider)
            )
        dependencies = [
            ModelProtocolDependency.model_validate(row)
            for row in contract.get("protocol_dependencies", [])
        ]
        return resolve_protocol_dependencies(
            dependencies, container, node_id=contract["name"]
        )
    finally:
        container.close()


def _builder(contract: dict[str, Any]) -> Callable[..., object]:
    from importlib import import_module

    module, name = contract["runtime"]["build"].split(":", 1)
    builder: object = getattr(import_module(module), name)
    if not callable(builder):
        raise TypeError(f"Contract builder {module}:{name} is not callable")
    return builder


def _providers(
    settings_path: Path | None,
    deadline: ProtocolCallDeadline | None,
    *,
    inherit_guard: bool = False,
) -> dict[type, object]:
    from omnibase_spi.protocols.core.protocol_clock import ProtocolClock

    from omnimarket.protocols.protocol_agent_performance_review_form_host import (
        ProtocolAgentPerformanceReviewFormHost,
    )
    from omnimarket.protocols.protocol_agent_performance_review_store import (
        ProtocolAgentPerformanceReviewStore,
    )

    path = (settings_path or default_settings_path()).absolute()
    settings = load_settings(path)
    store_contract = _node_contract("node_agent_performance_review_store_effect")
    store_deps = _resolve(store_contract, {ProtocolClock: SYSTEM_CLOCK})
    store = _builder(store_contract)(overlay=settings.store, **store_deps)
    form_contract = _node_contract("node_agent_performance_review_form_effect")
    lifecycle = LocalFormHost(settings, path, inherit_guard=inherit_guard)
    form_deps = _resolve(
        form_contract, {ProtocolAgentPerformanceReviewFormHost: lifecycle}
    )
    form = _builder(form_contract)(**form_deps)
    return {
        ProtocolAgentPerformanceReviewStore: store,
        ProtocolAgentPerformanceReviewFormHost: form,
        ProtocolClock: SYSTEM_CLOCK,
        ProtocolCallDeadline: deadline
        if deadline is not None
        else MonotonicCallDeadline(),
    }


def mcp_providers(*, settings_path: Path | None = None) -> dict[type, object]:
    """Compose the four APR providers for contract-discovered MCP nodes."""
    return _providers(settings_path, None, inherit_guard=True)


def _parts(
    settings_path: Path | None,
    deadline: ProtocolCallDeadline | None,
    operation: str,
    *,
    inherit_guard: bool = False,
) -> tuple[dict[str, Any], dict[str, object | None]]:
    providers = _providers(settings_path, deadline, inherit_guard=inherit_guard)
    contract = _node_contract(f"node_agent_performance_review_{operation}_orchestrator")
    return contract, _resolve(contract, providers)


def _build_orchestrator[T](
    operation: str,
    handler_type: type[T],
    settings_path: Path | None,
    deadline: ProtocolCallDeadline | None,
    *,
    inherit_guard: bool = False,
) -> T:
    contract, dependencies = _parts(
        settings_path, deadline, operation, inherit_guard=inherit_guard
    )
    handler = _builder(contract)(**dependencies)
    if not isinstance(handler, handler_type):
        raise TypeError(f"Unexpected handler for the {operation} orchestrator")
    return handler


def build_start(
    *, settings_path: Path | None = None, deadline: ProtocolCallDeadline | None = None
) -> HandlerAgentPerformanceReviewStartTask:
    from omnimarket.nodes.node_agent_performance_review_start_orchestrator.handlers.handler_start_task import (
        HandlerAgentPerformanceReviewStartTask,
    )

    return _build_orchestrator(
        "start", HandlerAgentPerformanceReviewStartTask, settings_path, deadline
    )


def build_finish(
    *, settings_path: Path | None = None, deadline: ProtocolCallDeadline | None = None
) -> HandlerAgentPerformanceReviewFinishTask:
    from omnimarket.nodes.node_agent_performance_review_finish_orchestrator.handlers.handler_finish_task import (
        HandlerAgentPerformanceReviewFinishTask,
    )

    return _build_orchestrator(
        "finish", HandlerAgentPerformanceReviewFinishTask, settings_path, deadline
    )
