# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Build the worker brief for one red change (OMN-26698).

Pure: no clock, no model, no file written. The brief is the red being worked (repository, pull
request, ticket, head, failing check, the classifier's verdict and a log excerpt) followed by the
task line the overlay names for that verdict and the overlay's standing rules. The start-worker
step writes the text under the returned file name. Every sentence of rules and task is an overlay
value; nothing here names a host, a path, a sha or a secret.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path

import yaml

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayNotFoundError,
    load_structured_overlay,
)
from omnimarket.models.lane_work_worker_brief.model_worker_brief_request import (
    ModelWorkerBriefRequest,
)
from omnimarket.models.lane_work_worker_brief.model_worker_brief_result import (
    ModelWorkerBriefResult,
)
from omnimarket.nodes.node_lane_work_worker_brief_compute.models.model_worker_brief_overlay import (
    ModelWorkerBriefOverlay,
)

OVERLAY_NODE_NAME = "node_lane_work_worker_brief_compute"
OVERLAY_FILE_ENV = "LANE_WORK_WORKER_BRIEF_OVERLAY"
_NODE_DIR = Path(__file__).resolve().parents[1]
_BOOTSTRAP_OVERLAY = _NODE_DIR / "overlay.example.yaml"


def load_worker_brief_overlay() -> ModelWorkerBriefOverlay:
    """The bound overlay; when none is bound, the bootstrap file beside this node."""
    try:
        return load_structured_overlay(
            OVERLAY_NODE_NAME, ModelWorkerBriefOverlay, file_env=OVERLAY_FILE_ENV
        )
    except NodeOverlayNotFoundError:
        return ModelWorkerBriefOverlay.model_validate(
            yaml.safe_load(_BOOTSTRAP_OVERLAY.read_text())
        )


class HandlerLaneWorkWorkerBrief:
    """Render one worker brief from a red change and its verdict."""

    def __init__(
        self,
        load_overlay: Callable[[], ModelWorkerBriefOverlay] = load_worker_brief_overlay,
    ) -> None:
        self._load_overlay = load_overlay

    def handle(self, request: ModelWorkerBriefRequest) -> ModelWorkerBriefResult:
        """The node's canonical entry: one request, one brief."""
        overlay = self._load_overlay()
        task, task_source = self._task(overlay, request)
        lines = [
            f"# Worker brief: {request.owner}/{request.repo}#{request.pr_number}",
            "",
            f"Workflow: {request.workflow_id} (attempt {request.attempt}). Worker lane: {request.worker_lane}.",
            f"Repository: {request.owner}/{request.repo}. Pull request: {request.pr_number}.",
            f"Ticket: {request.ticket or 'none'}. Head: {request.head_sha or 'not named'}.",
            f"Failing check: {request.check_name or 'not named'}.",
            f"Classifier verdict: {request.verdict_event}"
            + (f" ({request.verdict_class})." if request.verdict_class else "."),
            "",
            "## Task",
            "",
            task,
        ]
        if request.log_excerpt:
            excerpt = request.log_excerpt[-overlay.log_excerpt_limit :]
            lines.extend(["", "## Log excerpt", "", "~~~text", excerpt, "~~~"])
        lines.extend(["", "## Standing rules", ""])
        lines.extend(
            f"{n}. {rule.text}" for n, rule in enumerate(overlay.standing_rules, 1)
        )
        text = "\n".join(lines) + "\n"
        return ModelWorkerBriefResult(
            workflow_id=request.workflow_id,
            brief_file_name=f"{request.workflow_id.replace(':', '-')}.{overlay.brief_file_suffix}",
            brief_text=text,
            brief_sha256=hashlib.sha256(text.encode()).hexdigest(),
            rule_ids=tuple(rule.id for rule in overlay.standing_rules),
            task_source=task_source,
        )

    @staticmethod
    def _task(
        overlay: ModelWorkerBriefOverlay, request: ModelWorkerBriefRequest
    ) -> tuple[str, str]:
        for key in (request.verdict_class, request.verdict_event):
            if key is not None and key in overlay.task_by_verdict:
                return overlay.task_by_verdict[key], key
        return overlay.default_task, "default"


__all__: list[str] = [
    "OVERLAY_FILE_ENV",
    "OVERLAY_NODE_NAME",
    "HandlerLaneWorkWorkerBrief",
    "load_worker_brief_overlay",
]
