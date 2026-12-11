# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Refuse new lab machinery and lab host names in this public repository (OMN-27154).

The lab's own tooling belongs in the private operator tooling repository. Two rules keep
it from growing here while it is moved out. A change may not add a line that names a lab
host, and may not add a node package whose name falls under the lab-only patterns. The
check judges only what the change adds against its base, so it keeps no baseline file:
what already exists is left for the move, and a move only removes lines.

Host names are built by join so this module does not name them itself.
"""

from __future__ import annotations

import re

from omnimarket.nodes.node_public_boundary_check_compute.models.model_public_boundary import (
    ModelBoundaryRequest,
    ModelBoundaryResult,
)

LAB_HOSTS = tuple("h" + digits for digits in ("051", "053", "201", "202", "101", "105"))
HOST_REGEX = re.compile(r"\b(" + "|".join(LAB_HOSTS) + r")\b")

LAB_ONLY_NODE_PATTERNS = tuple(
    re.compile(p)
    for p in (
        r"node_lab_.*",
        r"node_host_.*",
        r"node_landing_.*",
        r"node_pr_landing_.*",
        r"node_remote_lane_.*",
        r"node_floor_fill_.*",
        r"node_lane_host_.*",
        r"node_lane_placement_.*",
        r"node_claude_pool_.*",
        r"node_claude_token_pool_effect",
        r"node_pool_.*",
        r"node_runner_pool_.*",
        r"node_overlay_drift.*",
        r"node_projection_lab_.*",
        r"node_projection_host_disk",
        r"node_projection_pr_landing",
        r"node_work_ledger_host_mirror_effect",
        r"node_work_ledger_landing_mirror",
        r"node_volume_config_drift_sweep",
        r"node_tart_host_admission_compute",
        r"node_idle_slot_fill_effect",
        r"node_job_log_filler_effect",
        r"node_pipeline_fill",
        r"node_rsd_fill_compute",
        r"node_refill_sprint_orchestrator",
        r"node_codex_landing_compute",
        r"node_pytest_full_suite_host_guard",
        r"node_private_hosted_minutes_watch_effect",
        r"node_omnidash_host_effect",
        r"node_operator_.*",
        r"node_cloud_session_placement_effect",
    )
)


class HandlerPublicBoundaryCheck:
    """One pure decision over the lines and node packages a change adds."""

    def handle(self, request: ModelBoundaryRequest) -> ModelBoundaryResult:
        counts: dict[str, int] = {}
        for line in request.added_lines:
            if HOST_REGEX.search(line.text):
                counts[line.path] = counts.get(line.path, 0) + 1
        found = [
            f"{path}: adds {n} line(s) naming a lab host; lab host names stay out of this public repository"
            for path, n in sorted(counts.items())
        ]
        for name in sorted(set(request.added_node_names)):
            if any(p.fullmatch(name) for p in LAB_ONLY_NODE_PATTERNS):
                found.append(
                    f"src/omnimarket/nodes/{name}: new lab-only node; it belongs in the private operator tooling repository"
                )
        return ModelBoundaryResult(violations=tuple(found))
