# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The bus-bound harness delegation handler of the delegation call effect (OMN-26219).

``handle(request) -> result`` over ``ModelHarnessBackendCallRequest``. The ports are
built on first use from the lane overlay's bound dependencies, so auto-wiring can
construct this handler unbound and an unbound overlay refuses at the first call, not
at start-up (the same shape as ``HandlerDelegationTarget``). Which harness backends
exist, their models and their order come from the delegation routing overlay; the
Claude Code environment and credential references come from the ``delegation_adapters``
document, under the call site this contract's ``harness_backend_call`` block names.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import json
import logging
import os
import signal
import tempfile
import time
import tomllib
from collections.abc import Callable, Iterator, Mapping
from decimal import Decimal
from importlib import resources
from pathlib import Path
from typing import Any, Literal
from uuid import NAMESPACE_URL, UUID, uuid5

import yaml

from omnimarket.enums.enum_harness_login_reason import EnumHarnessLoginReason
from omnimarket.events.provider_quota import EnumProviderQuotaSource
from omnimarket.handlers.container.container_claude_api_call import (
    bind_claude_api_call,
)
from omnimarket.handlers.container.container_overlay_dependencies import (
    declared_handler_dependencies,
    overlay_documents,
    packaged_factory,
    process_environment,
    require_dependencies,
)
from omnimarket.handlers.routing.harness_sign_in import this_host_short_name
from omnimarket.inference import provider_quota_state
from omnimarket.inference.provider_quota_observation import (
    EmitEffectQuotaObservationSink,
    ProtocolProviderQuotaObservationSink,
)
from omnimarket.models.delegation.wire.model_bifrost_delegation_config import (
    EnumDelegationHarness,
    ModelDelegationBackendConfig,
)
from omnimarket.nodes.node_llm_delegation_call_effect.codex_harness_policy import (
    PACKAGE,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_codex_harness_attempt import (
    HandlerCodexHarnessAttempt,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_delegation_target import (
    load_delegation_config,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_answer_gate import (
    HandlerHarnessAnswerGate,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_backend_call import (
    HandlerHarnessBackendCall,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_process_runner import (
    HandlerHarnessProcessRunner,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_lab_agent_local_rung import (
    HandlerLabAgentLocalRung,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_harness_backend_call import (
    HarnessExitCause,
    ModelHarnessAttemptRecord,
    ModelHarnessBackendCallRequest,
    ModelHarnessBackendCallResult,
    ModelHarnessRunReceipt,
)
from omnimarket.projection.protocol_database import DatabaseAdapter
from omnimarket.protocols.protocol_claude_api_backend_call import (
    ProtocolClaudeApiBackendCall,
)
from omnimarket.protocols.protocol_harness_backend_call import ProtocolHarnessRunner
from omnimarket.protocols.protocol_harness_sign_in import ProtocolHarnessSignIn
from omnimarket.protocols.protocol_overlay_document import ProtocolOverlayDocument
from omnimarket.protocols.protocol_process_environment import (
    ProtocolProcessEnvironment,
)

logger = logging.getLogger(__name__)

ClaudeApiBinding = Callable[..., ProtocolClaudeApiBackendCall]

_CONTRACT_BLOCK = "harness_backend_call"

# OMN-28950: the settings store overlay that holds a grok-build backend's row, shared with the Claude tiers.
_TIER_SETTINGS_DOCUMENT = "claude_harness_tiers"

# The launching hook's own git location and session marks, which a child must not inherit.
_NOT_INHERITED = {
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "PYTHONPATH",
    "CLAUDECODE",
}


def _child_environment(environment: ProtocolProcessEnvironment) -> dict[str, str]:
    return {
        key: value
        for key, value in environment.environment().items()
        if key not in _NOT_INHERITED
    }


def _count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _answering_model(record: dict[str, Any]) -> str | None:
    """The model the record reports it ran: the ``modelUsage`` key with the most output."""
    usage = record.get("modelUsage")
    if not isinstance(usage, dict) or not usage:
        return None

    def output(name: str) -> int:
        row = usage[name]
        return (_count(row.get("outputTokens")) or 0) if isinstance(row, dict) else 0

    return str(max(usage, key=output))


def _ran_on_this_machine() -> str:
    return f"harness on {this_host_short_name()}"


# OMN-28950: Grok Build runs on its signed-in plan alone. Any of these in the environment refuses the run by name.
_GROK_API_KEY_ENV = ("XAI_API_KEY", "GROK_CODE_XAI_API_KEY")
# Variables that would swap the stored plan sign-in for another credential source; the child never inherits them.
_GROK_OTHER_LOGIN_PREFIXES = ("GROK_AUTH_", "GROK_OIDC_")
# Lower-case text by which the CLI says it wants a sign-in rather than answering.
_GROK_SIGN_IN_MARKERS = (
    "not logged in",
    "not signed in",
    "grok login",
    "authentication failed",
    "auth.x.ai",
)
# Read-only tools in an empty directory: a delegated prompt drafts text and touches nothing on the host.
_GROK_FIXED_FLAGS = (
    "--output-format",
    "json",
    "--tools",
    "read_file,grep,list_dir",
    "--permission-mode",
    "dontAsk",
    "--sandbox",
    "strict",
    "--disable-web-search",
    "--no-subagents",
    "--no-auto-update",
)


def _grok_home(env: Mapping[str, str]) -> Path | None:
    if env.get("GROK_HOME"):
        return Path(env["GROK_HOME"])
    return Path(env["HOME"]) / ".grok" if env.get("HOME") else None


def _grok_signed_in(env: Mapping[str, str]) -> bool:
    """Whether the CLI's sign-in file exists. The file is never opened: it holds the tokens."""
    home = _grok_home(env)
    return home is not None and (home / "auth.json").is_file()


def _grok_config_names_a_key(env: Mapping[str, str]) -> bool:
    """A ``[model.*]`` ``api_key`` or ``env_key`` in the CLI's config outranks the signed-in plan."""
    home = _grok_home(env)
    if home is None or not (home / "config.toml").is_file():
        return False
    try:
        config = tomllib.loads((home / "config.toml").read_text())
    except (OSError, ValueError):
        return True  # unreadable: a key in it cannot be ruled out
    models = config.get("model")
    return isinstance(models, dict) and any(
        isinstance(row, dict) and ("api_key" in row or "env_key" in row)
        for row in models.values()
    )


@contextlib.contextmanager
def _job_slot(directory: Path, limit: int) -> Iterator[bool]:
    """Hold one of ``limit`` host-wide slots without waiting; ``False`` when all are taken."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    for number in range(limit):
        with open(directory / f"slot-{number}", "w") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            yield True
            return
    yield False


def _grok_receipt(
    stdout: str, stderr: str, *, code: int | None, started: float
) -> ModelHarnessRunReceipt:
    """The receipt of one ``grok --output-format json`` run.

    Tokens and cost are all the plan use the CLI reports; it states no remaining allowance, and on a plan
    sign-in it often states no cost, which then stays null.
    """
    wall = time.monotonic() - started
    try:
        loaded = json.loads(stdout)
    except json.JSONDecodeError:
        loaded = None
    record: dict[str, Any] = loaded if isinstance(loaded, dict) else {}
    failed = bool(code) or record.get("type") == "error" or not record
    said = f"{record.get('message', '')}\n{stderr}".lower()
    if failed and any(marker in said for marker in _GROK_SIGN_IN_MARKERS):
        return _grok_not_signed_in(wall, code=code)
    answer = str(record.get("text", ""))
    cause: HarnessExitCause = "completed"
    if code:
        cause = "process_failed"
    elif record.get("type") == "error":
        cause = "turn_failed"
    elif not answer.strip():
        cause = "invalid_output"
    raw_usage = record.get("usage")
    usage: dict[str, Any] = raw_usage if isinstance(raw_usage, dict) else {}
    cost: Decimal | None = None
    reported = record.get("total_cost_usd")
    if isinstance(reported, (int, float)) and not isinstance(reported, bool):
        value = Decimal(str(reported))
        cost = value if value.is_finite() and value >= 0 else None
    return ModelHarnessRunReceipt(
        answer=answer if cause == "completed" else "",
        tokens_in=_count(usage.get("input_tokens")),
        tokens_out=_count(usage.get("output_tokens")),
        cost_usd=cost,
        wall_seconds=wall,
        exit_cause=cause,
        exit_code=code,
        model=_answering_model(record),
    )


def _grok_not_signed_in(
    wall: float, *, code: int | None = None
) -> ModelHarnessRunReceipt:
    return ModelHarnessRunReceipt(
        wall_seconds=wall,
        exit_cause="not_logged_in",
        exit_code=code,
        detail="Grok Build has no usable sign-in here",
        login_reasons=(EnumHarnessLoginReason.SUBSCRIPTION_LOGIN_UNUSABLE,),
    )


def _contract_block() -> dict[str, Any]:
    contract = yaml.safe_load(
        resources.files(PACKAGE).joinpath("contract.yaml").read_text()
    )
    block = contract[_CONTRACT_BLOCK]
    assert isinstance(block, dict)
    return block


def harness_attempt_event_id(request_id: UUID, attempt: int) -> str:
    """The emit-safe id of attempt ``attempt`` of ``request_id``; stable across replays.

    The emit request refuses ``:`` in an id, so the attempt counter is folded into a
    UUID rather than appended to the request id.
    """
    return str(uuid5(NAMESPACE_URL, f"harness-attempt:{request_id}:{attempt}"))


class HandlerHarnessCostPublisher:
    """Publishes the one cost record each attempt leaves, on the topic the contract declares."""

    def __init__(self, topic: str) -> None:
        self._topic = topic

    def record(self, attempt: ModelHarnessAttemptRecord) -> None:
        from omnimarket.events.emit_effect_topic_publisher import (
            EmitEffectTopicPublisher,
        )

        key = str(attempt.request_id)
        EmitEffectTopicPublisher().publish(
            topic=self._topic,
            event_type="delegation.harness.attempt.recorded",
            payload=attempt.model_dump(mode="json"),
            event_id=harness_attempt_event_id(attempt.request_id, attempt.attempt),
            correlation_id=key,
            partition_key=key,
        )


class HandlerHarnessDelegation:
    """Canonical typed handler: one delegation through the declared harness backends."""

    def __init__(
        self,
        event_bus: Any = None,
        dependencies: Mapping[str, object] | None = None,
        call: HandlerHarnessBackendCall | None = None,
        in_process: bool = False,
        claude_api: ClaudeApiBinding = bind_claude_api_call,
        quota_snapshot: Callable[[], provider_quota_state.ModelProviderQuotaSnapshot]
        | None = None,
        quota_sink: Callable[
            [], ProtocolProviderQuotaObservationSink
        ] = EmitEffectQuotaObservationSink,
    ) -> None:
        self._bus = event_bus
        self._dependencies = dependencies
        self._call = call
        # OMN-27099: a pin to a declared Claude API backend is one call to the provider, not a process.
        self._bind_claude_api = claude_api
        self._claude_api: ProtocolClaudeApiBackendCall | None = None
        # OMN-28300: True when the caller's own process runs the harness, not the deployed runtime.
        self._in_process = in_process
        self._quota_snapshot = (
            quota_snapshot
            if quota_snapshot is not None
            else self._runtime_quota_snapshot
        )
        self._quota_sink = quota_sink

    @staticmethod
    def _runtime_quota_snapshot() -> provider_quota_state.ModelProviderQuotaSnapshot:
        """Resolve the deployed lane's reader only when a metered rung needs it."""
        return provider_quota_state.read_provider_quota_snapshot(
            provider_quota_state.resolve_provider_quota_reader(), tenant_id=None
        )

    @classmethod
    def for_local_dispatch(
        cls,
        snapshot: Callable[[], provider_quota_state.ModelProviderQuotaSnapshot],
        sink: ProtocolProviderQuotaObservationSink,
        evidence_store: DatabaseAdapter,
    ) -> HandlerHarnessDelegation:
        """Share the local dispatcher's existing reader, sink and evidence store."""
        record = packaged_factory(PACKAGE, _CONTRACT_BLOCK, "local_record_factory")
        recorded = record(inner=sink, store=lambda: evidence_store)
        return cls(
            in_process=True, quota_snapshot=snapshot, quota_sink=lambda: recorded
        )

    @classmethod
    def for_local_store(
        cls, evidence_store: Callable[[], DatabaseAdapter]
    ) -> HandlerHarnessDelegation:
        """A broker client running a pin itself records and reads its local evidence profile."""

        def snapshot() -> provider_quota_state.ModelProviderQuotaSnapshot:
            record: Any = packaged_factory(
                PACKAGE, _CONTRACT_BLOCK, "local_record_factory"
            )
            reader = record.reader_for(evidence_store())
            return provider_quota_state.read_provider_quota_snapshot(
                reader, tenant_id=None
            )

        def sink() -> ProtocolProviderQuotaObservationSink:
            record = packaged_factory(PACKAGE, _CONTRACT_BLOCK, "local_record_factory")
            recording: ProtocolProviderQuotaObservationSink = record(
                inner=EmitEffectQuotaObservationSink(), store=evidence_store
            )
            return recording

        return cls(in_process=True, quota_snapshot=snapshot, quota_sink=sink)

    def front_grok_build(
        self,
        *,
        inner: ProtocolHarnessRunner,
        environment: ProtocolProcessEnvironment,
        settings: ProtocolOverlayDocument,
        slots: Path | None = None,
    ) -> HandlerHarnessDelegation:
        """This handler as the harness process port: ``grok-build`` runs here, every other harness by ``inner``."""
        self._inner = inner
        self._environment = environment
        self._settings = settings
        # One directory per user, so every process of the host counts against the same limit.
        self._slots = slots or (
            Path(tempfile.gettempdir()) / f"onex-grok-build-slots-{os.getuid()}"
        )
        return self

    async def run(
        self,
        backend: ModelDelegationBackendConfig,
        prompt: str,
        timeout_seconds: float,
    ) -> ModelHarnessRunReceipt:
        if backend.harness is not EnumDelegationHarness.GROK_BUILD:
            return await self._inner.run(backend, prompt, timeout_seconds)
        return await self._run_grok(backend, prompt, timeout_seconds)

    async def missing_sign_in(
        self, backend: ModelDelegationBackendConfig
    ) -> tuple[EnumHarnessLoginReason, ...]:
        """Why this process holds no sign-in for ``backend``; nothing is launched to find out."""
        if backend.harness is not EnumDelegationHarness.GROK_BUILD:
            if isinstance(self._inner, ProtocolHarnessSignIn):
                return await self._inner.missing_sign_in(backend)
            return ()
        row, _name = self._grok_row(backend.backend_id)
        if row and row.get("runtime_signed_in") is False and not self._in_process:
            return (EnumHarnessLoginReason.RUNTIME_DECLARED_SIGNED_OUT,)
        env = _child_environment(self._environment)
        if any(env.get(name) for name in _GROK_API_KEY_ENV) or _grok_signed_in(env):
            return ()  # ``_run_grok`` refuses a key by its name
        return (EnumHarnessLoginReason.SUBSCRIPTION_LOGIN_UNUSABLE,)

    def _grok_row(self, backend_id: str) -> tuple[dict[str, Any] | None, str]:
        name = f"{_TIER_SETTINGS_DOCUMENT}.tiers.{backend_id}"
        document = (
            self._settings.read(_TIER_SETTINGS_DOCUMENT)
            if self._settings is not None
            else None
        )
        tiers = document.get("tiers") if isinstance(document, dict) else None
        row = tiers.get(backend_id) if isinstance(tiers, dict) else None
        if not isinstance(row, dict) or not row.get("credential_order"):
            return None, name
        return row, name

    async def _run_grok(
        self, backend: ModelDelegationBackendConfig, prompt: str, timeout_seconds: float
    ) -> ModelHarnessRunReceipt:
        """One Grok Build run on the signed-in plan (OMN-28950): refused before any launch unless all holds."""
        env = _child_environment(self._environment)
        named = [name for name in _GROK_API_KEY_ENV if env.get(name)]
        if named or _grok_config_names_a_key(env):
            what = ", ".join(named) or "an api_key or env_key in the Grok config.toml"
            return ModelHarnessRunReceipt(
                wall_seconds=0.0,
                exit_cause="api_key_login_refused",
                detail=f"{what} is set: Grok Build runs on the signed-in plan only",
            )
        row, name = self._grok_row(backend.backend_id)
        limit = row.get("max_concurrent_jobs") if row else None
        if row is None or type(limit) is not int or limit < 1:
            return ModelHarnessRunReceipt(
                wall_seconds=0.0,
                exit_cause="credential_refused",
                detail=f"the setting {name} with max_concurrent_jobs is absent",
            )
        if list(row["credential_order"]) != ["subscription"]:
            return ModelHarnessRunReceipt(
                wall_seconds=0.0,
                exit_cause="credential_refused",
                detail=f"the setting {name} may name the subscription sign-in only",
            )
        if not _grok_signed_in(env):
            return _grok_not_signed_in(0.0)
        if not backend.model_name:
            return ModelHarnessRunReceipt(wall_seconds=0.0, exit_cause="launch_failed")
        for key in [k for k in env if k.startswith(_GROK_OTHER_LOGIN_PREFIXES)]:
            env.pop(key)
        env["GROK_MEMORY"] = "0"
        with _job_slot(self._slots / backend.backend_id, limit) as held:
            if not held:
                return ModelHarnessRunReceipt(
                    wall_seconds=0.0,
                    exit_cause="startup_refused",
                    detail=f"all {limit} jobs of {name}.max_concurrent_jobs are running",
                )
            return await self._launch_grok(
                env, backend.model_name, prompt, timeout_seconds
            )

    async def _launch_grok(
        self,
        env: dict[str, str],
        model: str,
        prompt: str,
        timeout_seconds: float,
    ) -> ModelHarnessRunReceipt:
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="harness-call-") as cwd:
            prompt_file = Path(cwd) / "prompt.txt"
            prompt_file.write_text(prompt)
            # stderr goes to a file so that what was said is still readable after a deadline kill.
            errors = Path(cwd) / "stderr.txt"
            argv = [
                "grok",
                "--prompt-file",
                str(prompt_file),
                "--model",
                model,
                "--cwd",
                cwd,
                *_GROK_FIXED_FLAGS,
            ]
            with errors.open("wb") as error_handle:
                try:
                    process = await asyncio.create_subprocess_exec(
                        *argv,
                        cwd=cwd,
                        env=env,
                        # No terminal: a sign-in prompt reads end of file instead of waiting.
                        stdin=asyncio.subprocess.DEVNULL,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=error_handle,
                        start_new_session=True,
                    )
                except OSError:
                    return ModelHarnessRunReceipt(
                        wall_seconds=time.monotonic() - started,
                        exit_cause="launch_failed",
                    )
                try:
                    stdout, _ = await asyncio.wait_for(
                        process.communicate(), timeout=timeout_seconds
                    )
                except (TimeoutError, asyncio.CancelledError):
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
                    await process.wait()
                    current = asyncio.current_task()
                    if current is not None and current.cancelling():
                        raise
                    said = errors.read_text(errors="replace").lower()
                    wall = time.monotonic() - started
                    if any(marker in said for marker in _GROK_SIGN_IN_MARKERS):
                        return _grok_not_signed_in(wall)
                    return ModelHarnessRunReceipt(
                        wall_seconds=wall,
                        exit_cause="timeout",
                        host=_ran_on_this_machine(),
                    )
            receipt = _grok_receipt(
                stdout.decode(errors="replace"),
                errors.read_text(errors="replace"),
                code=process.returncode,
                started=started,
            )
        return receipt.model_copy(update={"host": _ran_on_this_machine()})

    @property
    def handler_type(self) -> Literal["NODE_HANDLER"]:
        return "NODE_HANDLER"

    @property
    def handler_category(self) -> Literal["EFFECT"]:
        return "EFFECT"

    def _bind(self) -> HandlerHarnessBackendCall:
        if self._call is None:
            bound = (
                self._dependencies
                if self._dependencies is not None
                else require_dependencies(declared_handler_dependencies(PACKAGE))
            )
            documents = overlay_documents(bound)
            block = _contract_block()
            config = load_delegation_config(documents)
            site = config["call_sites"][block["agents_call_site"]]
            agents = site.get("agents", {})
            environment = process_environment(bound)
            self._call = HandlerHarnessBackendCall(
                runner=self.front_grok_build(
                    inner=HandlerHarnessProcessRunner(
                        environment=environment,
                        agents=agents,
                        settings=documents,
                        codex=HandlerCodexHarnessAttempt(dependencies=bound),
                        local_rung=HandlerLabAgentLocalRung(),
                        in_process=self._in_process,
                    ),
                    environment=environment,
                    settings=documents,
                ),
                gate=HandlerHarnessAnswerGate(),
                cost_sink=HandlerHarnessCostPublisher(block["attempt_topic"]),
                quota=packaged_factory(PACKAGE, _CONTRACT_BLOCK, "quota_factory")(
                    agents=agents,
                    snapshot=self._quota_snapshot,
                    sink=self._quota_sink(),
                    source=(
                        EnumProviderQuotaSource.INPROCESS_EFFECT
                        if self._in_process
                        else EnumProviderQuotaSource.RUNTIME_ORCHESTRATOR
                    ),
                ),
            )
        return self._call

    async def handle(
        self, request: ModelHarnessBackendCallRequest
    ) -> ModelHarnessBackendCallResult:
        if request.pinned_backend_id is not None:
            if self._claude_api is None:
                self._claude_api = self._bind_claude_api(
                    gate=HandlerHarnessAnswerGate(),
                    cost_sink=HandlerHarnessCostPublisher(
                        _contract_block()["attempt_topic"]
                    ),
                )
            if self._claude_api.backend(request.pinned_backend_id) is not None:
                return await self._claude_api.handle(request)
        return await self._bind().handle(request)


__all__ = ["HandlerHarnessCostPublisher", "HandlerHarnessDelegation"]
