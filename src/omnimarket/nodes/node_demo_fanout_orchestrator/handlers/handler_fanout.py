# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler for node_demo_fanout_orchestrator [OMN-12235].

ORCHESTRATOR node. Accepts a list of tasks and model configs, fans out one
``onex delegate`` per live task and model in parallel, and collects per-model
results with token counts and latency measurements. The node sends no model
request of its own.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path

from omnimarket.events.demo import ModelDemoInferenceResult
from omnimarket.handlers.routing.routing_tiers_path import (
    load_delegation_routing_overlay,
)
from omnimarket.nodes.node_demo_fanout_orchestrator.models.model_fanout_request import (
    ModelDemoFanoutRequest,
    ModelDemoFanoutResult,
    ModelDemoModelConfig,
    ModelDemoProviderFixture,
)

#: The demo's prompts are free-form, so one permissive task class serves them all.
_DELEGATE_TASK_TYPE = "reasoning"


def _onex_executable() -> str:
    beside = Path(sys.executable).with_name("onex")
    if beside.is_file():
        return str(beside)
    return shutil.which("onex") or "onex"


def _run_subprocess(
    argv: Sequence[str], stdin: str, timeout: float
) -> tuple[int, str, str]:
    done = subprocess.run(
        list(argv),
        input=stdin,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    return done.returncode, done.stdout, done.stderr


def _receipt_result(stdout: str) -> dict[str, object] | None:
    """The ``result`` of the typed receipt ``onex delegate --json`` prints."""
    for line in reversed(stdout.splitlines()):
        if not line.startswith("{"):
            continue
        try:
            receipt = json.loads(line)
        except ValueError:
            continue
        result = receipt.get("result") if isinstance(receipt, dict) else None
        if isinstance(result, dict) and "response" in result:
            return result
    return None


class HandlerDemoFanoutOrchestrator:
    """ORCHESTRATOR — fan-out LLM inference across multiple model configs."""

    async def handle(self, request: ModelDemoFanoutRequest) -> ModelDemoFanoutResult:
        jobs = [
            self._infer_one(
                task=task,
                task_index=task_index,
                config=config,
                request=request,
            )
            for task_index, task in enumerate(request.tasks)
            for config in request.model_configs
        ]
        results = await asyncio.gather(*jobs)
        return ModelDemoFanoutResult(
            run_id=request.run_id,
            correlation_id=request.correlation_id,
            results=list(results),
        )

    async def _infer_one(
        self,
        *,
        task: str,
        task_index: int,
        config: ModelDemoModelConfig,
        request: ModelDemoFanoutRequest,
    ) -> ModelDemoInferenceResult:
        if request.dry_run or config.provider == "deterministic_fixture":
            return self._fixture_result(
                task=task,
                task_index=task_index,
                config=config,
                fixture=request.provider_fixtures.get(config.model_id),
            )

        backend_id = self._resolve_backend_id(config)
        return await asyncio.to_thread(
            self._run_delegated,
            task=task,
            task_index=task_index,
            config=config,
            backend_id=backend_id,
        )

    def _fixture_result(
        self,
        *,
        task: str,
        task_index: int,
        config: ModelDemoModelConfig,
        fixture: ModelDemoProviderFixture | None,
    ) -> ModelDemoInferenceResult:
        outputs = fixture.outputs if fixture else []
        output = (
            outputs[task_index % len(outputs)]
            if outputs
            else (
                f"[dry-run:{config.model_id}] completed task {task_index + 1}: {task}"
            )
        )
        prompt_tokens = fixture.prompt_tokens if fixture else _estimate_tokens(task)
        completion_tokens = (
            fixture.completion_tokens if fixture else _estimate_tokens(output)
        )
        latency_ms = fixture.latency_ms if fixture else 0.0
        return ModelDemoInferenceResult(
            model_id=config.model_id,
            provider=config.provider,
            task_index=task_index,
            task_text=task,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            latency_ms=latency_ms,
            output_text=output,
        )

    @staticmethod
    def _resolve_backend_id(config: ModelDemoModelConfig) -> str:
        """The request's backend, else the routing record's first local backend."""
        if config.backend_id is not None:
            return config.backend_id
        local = load_delegation_routing_overlay().local_endpoints
        if local is None:
            raise RuntimeError(
                f"Live demo fan-out has no backend for {config.model_id}: the request "
                "names no backend_id and the delegation routing record declares no "
                "local backend; rerun with dry_run=true to use deterministic "
                "provider fixtures."
            )
        return local.backends[0].backend_id

    def _run_delegated(
        self,
        *,
        task: str,
        task_index: int,
        config: ModelDemoModelConfig,
        backend_id: str,
    ) -> ModelDemoInferenceResult:
        argv = [
            _onex_executable(),
            "delegate",
            "--json",
            "--backend-id",
            backend_id,
            "--task-type",
            _DELEGATE_TASK_TYPE,
            "--max-tokens",
            str(config.max_tokens),
            "-",
        ]
        output = ""
        prompt_tokens = completion_tokens = 0
        error: str | None = None
        started = time.perf_counter()
        try:
            code, stdout, stderr = _run_subprocess(argv, task, config.timeout_seconds)
        except (OSError, subprocess.TimeoutExpired) as exc:
            error = f"{type(exc).__name__}: {exc}"
        else:
            result = _receipt_result(stdout)
            if code != 0:
                tail = (stderr.strip().splitlines() or [""])[-1][:300]
                error = f"onex delegate exited with status {code}: {tail}"
            elif result is None:
                error = "onex delegate printed no receipt with a response"
            if result is not None:
                output = str(result["response"])
                metrics = result.get("metrics")
                if isinstance(metrics, dict):
                    prompt_tokens = int(metrics.get("input_tokens") or 0)
                    completion_tokens = int(metrics.get("output_tokens") or 0)
        latency_ms = (time.perf_counter() - started) * 1000.0
        return ModelDemoInferenceResult(
            model_id=config.model_id,
            provider=config.provider,
            task_index=task_index,
            task_text=task,
            prompt_tokens=prompt_tokens or _estimate_tokens(task),
            completion_tokens=completion_tokens or _estimate_tokens(output),
            latency_ms=latency_ms,
            output_text=output,
            error=error,
        )


def _estimate_tokens(text: str) -> int:
    return max(1, len(text.split())) if text.strip() else 0
