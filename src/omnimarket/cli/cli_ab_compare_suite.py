# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Multi-run AB compare demo CLI."""

from __future__ import annotations

import asyncio
import io
import json
import sys
import time
import uuid
from contextlib import redirect_stdout
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import click

from omnimarket.handlers.container.container_overlay_dependencies import (
    packaged_contract_value,
)
from omnimarket.nodes.node_llm_delegation_call_effect import HandlerLlmDelegationCall

if TYPE_CHECKING:
    from omnimarket.nodes.node_ab_compare_orchestrator.handlers.handler_ab_compare_orchestrator import (
        _ResolvedModel,
    )
    from omnimarket.nodes.node_ab_compare_orchestrator.models.model_ab_compare_result import (
        ModelAbCompareResult,
        ModelComparisonRow,
    )

_DEFAULT_TASKS: tuple[str, ...] = (
    "Write a Python function slugify(text: str) -> str that lowercases text, "
    "replaces non-alphanumeric runs with hyphens, and strips leading/trailing hyphens.",
    "Write a Python function parse_ints(lines: list[str]) -> list[int] that extracts "
    "the first signed integer from each line and skips lines without one.",
)


@dataclass(frozen=True)
class ModelAggregate:
    """Aggregate one model across several comparison runs."""

    model_key: str
    display_name: str
    runs: int
    successes: int
    errors: int
    total_tokens: int
    total_cost_usd: float
    avg_latency_ms: float


@dataclass
class _AggregateBucket:
    """Mutable accumulator for one model's aggregate row."""

    model_key: str
    display_name: str
    runs: int = 0
    successes: int = 0
    errors: int = 0
    total_tokens: int = 0
    total_cost_usd: float = 0.0
    latency_sum_ms: int = 0


def _split_models(models: str) -> list[str]:
    if models.strip().lower() == "all":
        return ["all"]
    model_list = [model for model in (m.strip() for m in models.split(",")) if model]
    if not model_list:
        raise click.BadParameter(
            "At least one model ID is required.", param_hint="--models"
        )
    return model_list


def _load_tasks(tasks: tuple[str, ...], tasks_file: Path | None) -> list[str]:
    loaded: list[str] = []
    if tasks_file is not None:
        for line in tasks_file.read_text(encoding="utf-8").splitlines():
            text = line.strip()
            if text and not text.startswith("#"):
                loaded.append(text)
    loaded.extend(task.strip() for task in tasks if task.strip())
    if not loaded:
        loaded.extend(_DEFAULT_TASKS)
    return loaded


async def _run_suite_async(
    *,
    tasks: list[str],
    models: list[str],
    system_prompt: str | None,
    quality_check: bool,
) -> list[ModelAbCompareResult]:
    from omnimarket.nodes.node_ab_compare_orchestrator.handlers.handler_ab_compare_orchestrator import (
        HandlerAbCompareOrchestrator,
    )
    from omnimarket.nodes.node_ab_compare_orchestrator.models.model_ab_compare_start import (
        ModelAbCompareStart,
    )

    handler = HandlerAbCompareOrchestrator()
    results: list[ModelAbCompareResult] = []
    for index, task in enumerate(tasks, start=1):
        command = ModelAbCompareStart(
            task=task,
            models=models,
            correlation_id=f"ab-suite-{index}-{uuid.uuid4()}",
            system_prompt=system_prompt,
            quality_check=quality_check,
        )
        results.append(await handler.handle(command))
    return results


async def _call_registry_model_direct(
    *,
    model: _ResolvedModel,
    task: str,
    system_prompt: str,
    quality_check: bool,
    max_tokens: int,
) -> ModelComparisonRow:
    from omnimarket.nodes.node_ab_compare_orchestrator.handlers.handler_ab_compare_orchestrator import (
        _calculate_cost,
        _run_quality_check,
    )
    from omnimarket.nodes.node_ab_compare_orchestrator.models.model_ab_compare_result import (
        ModelComparisonRow,
    )

    started = time.monotonic()
    reply = await asyncio.to_thread(
        HandlerLlmDelegationCall().complete_chat,
        base_url=model.endpoint_url,
        model_id=model.model_id_resolved,
        prompt=task,
        system_prompt=system_prompt,
        task_type="ab_compare",
        max_tokens=max_tokens,
        timeout_seconds=float(
            packaged_contract_value(
                "omnimarket.nodes.node_ab_compare_orchestrator",
                "timeouts",
                "llm_call_timeout_seconds",
            )
        ),
        api_key=model.api_key,
    )
    latency_ms = int((time.monotonic() - started) * 1000)
    if not reply.success:
        failure = reply.failure_class.value if reply.failure_class else "unknown"
        return ModelComparisonRow(
            model_key=model.model_id,
            display_name=model.display_name,
            latency_ms=latency_ms,
            error=f"{failure}: {reply.error_message}",
        )

    prompt_tokens = reply.tokens_in
    completion_tokens = reply.tokens_out
    generated_text = reply.content or ""
    quality = (
        _run_quality_check(generated_text) if quality_check and generated_text else ""
    )

    return ModelComparisonRow(
        model_key=model.model_id,
        display_name=model.display_name,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
        cost_usd=_calculate_cost(model, prompt_tokens, completion_tokens),
        latency_ms=latency_ms,
        quality=quality,
    )


async def _run_direct_suite_async(
    *,
    tasks: list[str],
    models: list[str],
    system_prompt: str | None,
    quality_check: bool,
    max_tokens: int,
) -> list[ModelAbCompareResult]:
    from omnimarket.nodes.node_ab_compare_orchestrator.handlers.handler_ab_compare_orchestrator import (
        _DEFAULT_SYSTEM_PROMPT,
        _load_registry,
        _resolve_models,
    )
    from omnimarket.nodes.node_ab_compare_orchestrator.models.model_ab_compare_result import (
        ModelAbCompareResult,
    )

    resolved, skipped = _resolve_models(_load_registry(), models)
    prompt = system_prompt or _DEFAULT_SYSTEM_PROMPT
    results: list[ModelAbCompareResult] = []

    for index, task in enumerate(tasks, start=1):
        correlation_id = f"ab-suite-{index}-{uuid.uuid4()}"
        rows = await asyncio.gather(
            *(
                _call_registry_model_direct(
                    model=model,
                    task=task,
                    system_prompt=prompt,
                    quality_check=quality_check,
                    max_tokens=max_tokens,
                )
                for model in resolved
            )
        )
        run_skipped = list(skipped)
        rows.sort(key=lambda row: (row.error != "", row.cost_usd, row.latency_ms))
        results.append(
            ModelAbCompareResult(
                comparison=rows,
                correlation_id=correlation_id,
                status="COMPLETED" if not run_skipped else "PARTIAL",
                models_skipped=run_skipped,
            )
        )

    return results


def _run_suite(
    *,
    tasks: list[str],
    models: list[str],
    system_prompt: str | None,
    quality_check: bool,
    transport: str,
    max_tokens: int,
) -> list[ModelAbCompareResult]:
    async def _run() -> list[ModelAbCompareResult]:
        if transport == "direct":
            return await _run_direct_suite_async(
                tasks=tasks,
                models=models,
                system_prompt=system_prompt,
                quality_check=quality_check,
                max_tokens=max_tokens,
            )
        results = await _run_suite_async(
            tasks=tasks,
            models=models,
            system_prompt=system_prompt,
            quality_check=quality_check,
        )
        return results

    return asyncio.run(_run())


def _aggregate(results: list[ModelAbCompareResult]) -> list[ModelAggregate]:
    buckets: dict[str, _AggregateBucket] = {}
    for result in results:
        for row in result.comparison:
            bucket = buckets.setdefault(
                row.model_key,
                _AggregateBucket(
                    model_key=row.model_key,
                    display_name=row.display_name,
                ),
            )
            bucket.runs += 1
            if row.error:
                bucket.errors += 1
                continue
            bucket.successes += 1
            bucket.total_tokens += row.total_tokens
            bucket.total_cost_usd += row.cost_usd
            bucket.latency_sum_ms += row.latency_ms

    aggregates: list[ModelAggregate] = []
    for bucket in buckets.values():
        successes = bucket.successes
        avg_latency = bucket.latency_sum_ms / successes if successes > 0 else 0.0
        aggregates.append(
            ModelAggregate(
                model_key=bucket.model_key,
                display_name=bucket.display_name,
                runs=bucket.runs,
                successes=successes,
                errors=bucket.errors,
                total_tokens=bucket.total_tokens,
                total_cost_usd=bucket.total_cost_usd,
                avg_latency_ms=avg_latency,
            )
        )
    return sorted(
        aggregates,
        key=lambda item: (item.errors, -item.successes, item.total_cost_usd),
    )


def _row_status(error: str) -> str:
    return "error" if error else "ok"


def _render_table(tasks: list[str], results: list[ModelAbCompareResult]) -> None:
    click.echo("MULTI-RUN AB MODEL COMPARISON")
    click.echo(f"runs={len(results)}")
    click.echo("")

    for index, (task, result) in enumerate(zip(tasks, results, strict=True), start=1):
        click.echo(f"RUN {index}: {task}")
        click.echo(f"correlation_id={result.correlation_id} status={result.status}")
        header = f"{'model':<24} {'status':<7} {'tokens':>8} {'cost':>10} {'time':>8}"
        click.echo(header)
        click.echo("-" * len(header))
        for row in result.comparison:
            tokens = f"{row.total_tokens:,}" if not row.error else "-"
            cost = f"${row.cost_usd:.6f}" if not row.error else "error"
            latency = f"{row.latency_ms}ms" if not row.error else "-"
            click.echo(
                f"{row.display_name:<24} {_row_status(row.error):<7} "
                f"{tokens:>8} {cost:>10} {latency:>8}"
            )
        if result.models_skipped:
            click.echo(f"skipped={', '.join(result.models_skipped)}")
        click.echo("")

    click.echo("AGGREGATE BY MODEL")
    header = (
        f"{'model':<24} {'ok/runs':>8} {'errors':>6} "
        f"{'tokens':>8} {'cost':>10} {'avg_time':>10}"
    )
    click.echo(header)
    click.echo("-" * len(header))
    for item in _aggregate(results):
        click.echo(
            f"{item.display_name:<24} {item.successes:>2}/{item.runs:<5} "
            f"{item.errors:>6} {item.total_tokens:>8,} "
            f"${item.total_cost_usd:>9.6f} {item.avg_latency_ms:>9.0f}ms"
        )


def _render_json(tasks: list[str], results: list[ModelAbCompareResult]) -> None:
    payload = {
        "tasks": tasks,
        "results": [result.model_dump(mode="json") for result in results],
        "aggregate": [item.__dict__ for item in _aggregate(results)],
    }
    click.echo(json.dumps(payload, indent=2))


def _write_output(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


@click.command()
@click.option(
    "--task",
    "tasks",
    multiple=True,
    help="Task prompt to compare. Can be provided multiple times.",
)
@click.option(
    "--tasks-file",
    type=click.Path(path_type=Path, exists=True, dir_okay=False),
    default=None,
    help="Optional newline-delimited task prompt file.",
)
@click.option(
    "--models",
    default="all",
    show_default=True,
    help="Comma-separated model IDs, or 'all'.",
)
@click.option("--system-prompt", default=None, help="Optional system prompt override.")
@click.option(
    "--quality-check",
    is_flag=True,
    default=False,
    help="Run ruff on code output.",
)
@click.option(
    "--transport",
    type=click.Choice(["direct", "orchestrator"]),
    default="direct",
    show_default=True,
    help=(
        "Use direct OpenAI-compatible registry calls for demos, or the production "
        "orchestrator/effect chain."
    ),
)
@click.option(
    "--max-tokens",
    type=click.IntRange(min=1),
    default=128,
    show_default=True,
    help="Maximum completion tokens per model call.",
)
@click.option(
    "--output",
    type=click.Choice(["table", "json"]),
    default="table",
    show_default=True,
)
@click.option(
    "--output-file",
    type=click.Path(path_type=Path, dir_okay=False),
    default=None,
    help="Write rendered output to a file instead of stdout.",
)
def main(
    tasks: tuple[str, ...],
    tasks_file: Path | None,
    models: str,
    system_prompt: str | None,
    quality_check: bool,
    transport: str,
    max_tokens: int,
    output: str,
    output_file: Path | None,
) -> None:
    """Run several AB comparisons and aggregate model results."""

    task_list = _load_tasks(tasks, tasks_file)
    model_list = _split_models(models)
    results = _run_suite(
        tasks=task_list,
        models=model_list,
        system_prompt=system_prompt,
        quality_check=quality_check,
        transport=transport,
        max_tokens=max_tokens,
    )

    buffer = io.StringIO()
    with redirect_stdout(buffer):
        if output == "json":
            _render_json(task_list, results)
        else:
            _render_table(task_list, results)
    rendered = buffer.getvalue()

    if output_file is not None:
        _write_output(output_file, rendered)
    else:
        click.echo(rendered, nl=False)

    sys.exit(0)


__all__ = ["main"]
