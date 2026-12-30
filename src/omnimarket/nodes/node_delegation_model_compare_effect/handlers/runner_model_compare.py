# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run the delegation quality set once against each named backend, every run pinned to it (OMN-27910).

Each run is the ``onex delegate`` command with ``--backend-id``, the shape the second benchmark arm's tick sends, so the
deployed dev lane answers it and the delegation projection records it. One backend's tasks run one after the other (one
model server is never asked twice at once); different backends run side by side. A run counts as accepted only when it
completed, the quality gate passed and the answering backend is the pinned one.
"""

from __future__ import annotations

import json
import statistics
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from importlib import resources
from typing import Any

import yaml

from omnimarket.handlers.second_arm_scheduled_tick import delegate_argv
from omnimarket.nodes.node_delegation_model_compare_effect.models import (
    ModelBackendCompareSummary,
    ModelCompareRunRecord,
    ModelModelCompareRequest,
    ModelModelCompareResult,
    ModelQualityTask,
)

CommandRunner = Callable[[Sequence[str], int], tuple[int, str, str]]

QUALITY_SET_PACKAGE = "omnimarket.nodes.node_delegation_model_compare_effect"
QUALITY_SET_FILE = "inputs/quality_set.yaml"


def load_quality_set() -> tuple[ModelQualityTask, ...]:
    """The packaged quality set, in file order."""
    text = (
        resources.files(QUALITY_SET_PACKAGE)
        .joinpath(QUALITY_SET_FILE)
        .read_text(encoding="utf-8")
    )
    raw = yaml.safe_load(text)
    return tuple(ModelQualityTask.model_validate(t) for t in raw["tasks"])


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def parse_receipt(
    stdout: str,
    backend_id: str,
    *,
    task_id: str = "",
    task_type: str = "",
    stderr: str = "",
) -> ModelCompareRunRecord:
    """Judge one run from the last JSON line the delegate command printed; no such line is ``no_receipt``."""
    base = {"backend_id": backend_id, "task_id": task_id, "task_type": task_type}
    line = next(
        (ln for ln in reversed(stdout.splitlines()) if ln.strip().startswith("{")), None
    )
    doc: Mapping[str, Any] = {}
    if line is not None:
        try:
            loaded = json.loads(line)
        except ValueError:
            loaded = None
        doc = _mapping(loaded)
    payload = _mapping(
        _mapping(_mapping(doc.get("result")).get("terminal_payload")).get("payload")
    )
    if not payload:
        tail = (stderr.strip() or stdout.strip())[-200:]
        return ModelCompareRunRecord(
            **base, outcome="no_receipt", detail=f"printed no receipt: {tail}"
        )
    attempts = payload.get("attempts")
    last = _mapping(attempts[-1]) if isinstance(attempts, list) and attempts else {}
    answered = str(last.get("backend_id") or "")
    metrics = _mapping(payload.get("metrics"))
    fields = {
        **base,
        "answered_backend": answered,
        "latency_ms": _int(metrics.get("latency_ms")),
        "output_tokens": _int(metrics.get("output_tokens")),
        "run_id": str(doc.get("run_id") or ""),
    }
    status = payload.get("status")
    if status == "completed" and answered and answered != backend_id:
        return ModelCompareRunRecord(
            **fields, outcome="pin_not_honoured", detail=f"answered by {answered}"
        )
    # OMN-28293: null, sent or dropped, is an accepted code answer no test ran.
    if status == "completed" and payload.get("quality_gate_passed") is not False:
        return ModelCompareRunRecord(**fields, outcome="accepted")
    reason = (
        payload.get("terminal_failure_reason") or payload.get("error_message") or ""
    )
    return ModelCompareRunRecord(
        **fields, outcome="rejected", detail=f"status={status} {reason}".strip()
    )


def _summary(
    backend_id: str, runs: Sequence[ModelCompareRunRecord]
) -> ModelBackendCompareSummary:
    latencies = [
        r.latency_ms for r in runs if r.latency_ms is not None and r.latency_ms > 0
    ]

    def count(outcome: str) -> int:
        return sum(1 for r in runs if r.outcome == outcome)

    return ModelBackendCompareSummary(
        backend_id=backend_id,
        runs=len(runs),
        accepted=count("accepted"),
        rejected=count("rejected"),
        pin_not_honoured=count("pin_not_honoured"),
        no_receipt=count("no_receipt"),
        median_latency_ms=float(statistics.median(latencies)) if latencies else None,
    )


def render_table(result: ModelModelCompareResult) -> str:
    """One line per backend under the header, and one line per run that was not accepted."""
    header = (
        "backend_id",
        "runs",
        "accepted",
        "rejected",
        "pin_not_honoured",
        "no_receipt",
        "median_ms",
    )
    body = [
        (
            s.backend_id,
            str(s.runs),
            str(s.accepted),
            str(s.rejected),
            str(s.pin_not_honoured),
            str(s.no_receipt),
            "-" if s.median_latency_ms is None else f"{s.median_latency_ms:.0f}",
        )
        for s in result.summaries
    ]
    widths = [
        max(len(h), *(len(line[i]) for line in body)) for i, h in enumerate(header)
    ]
    lines = ["delegation model comparison, the quality set pinned to each backend once"]
    for row in (header, *body):
        lines.append(
            "  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip()
        )
    lines.extend(
        f"  {r.backend_id} {r.task_id}: {r.outcome} {r.detail}".rstrip()
        for r in result.runs
        if r.outcome != "accepted"
    )
    return "\n".join(lines)


class ModelCompareRunner:
    """``run(request, tasks) -> result``; the command runner is given, never built here."""

    def __init__(self, runner: CommandRunner) -> None:
        self._runner = runner

    def _run_backend(
        self,
        request: ModelModelCompareRequest,
        backend_id: str,
        tasks: Sequence[ModelQualityTask],
    ) -> list[ModelCompareRunRecord]:
        runs: list[ModelCompareRunRecord] = []
        for task in tasks:
            argv = delegate_argv(
                delegate_command=request.delegate_command,
                prompt=task.prompt,
                task_type=task.task_type,
                backend_id=backend_id,
                transport_args=request.transport_args,
            )
            _code, stdout, stderr = self._runner(argv, request.timeout_seconds)
            runs.append(
                parse_receipt(
                    stdout,
                    backend_id,
                    task_id=task.task_id,
                    task_type=task.task_type,
                    stderr=stderr,
                )
            )
        return runs

    def handle(self, request: ModelModelCompareRequest) -> ModelModelCompareResult:
        """The dispatch entrypoint: the comparison over the shipped quality set."""
        return self.run(request, load_quality_set())

    def run(
        self, request: ModelModelCompareRequest, tasks: Sequence[ModelQualityTask]
    ) -> ModelModelCompareResult:
        known = {t.task_id for t in tasks}
        unknown = [t for t in request.task_ids if t not in known]
        if unknown:
            raise ValueError(
                f"unknown task id {unknown[0]}: the quality set holds {sorted(known)}"
            )
        chosen = [
            t for t in tasks if not request.task_ids or t.task_id in request.task_ids
        ]
        with ThreadPoolExecutor(max_workers=len(request.backend_ids)) as pool:
            futures = [
                pool.submit(self._run_backend, request, b, chosen)
                for b in request.backend_ids
            ]
            per_backend = [f.result() for f in futures]
        runs = tuple(r for group in per_backend for r in group)
        summaries = tuple(
            _summary(b, group)
            for b, group in zip(request.backend_ids, per_backend, strict=True)
        )
        missing = sum(s.no_receipt for s in summaries)
        draft = ModelModelCompareResult(
            ok=missing == 0, no_receipt=missing, runs=runs, summaries=summaries
        )
        return draft.model_copy(update={"table": render_table(draft)})


__all__: list[str] = [
    "CommandRunner",
    "ModelCompareRunner",
    "load_quality_set",
    "parse_receipt",
    "render_table",
]
