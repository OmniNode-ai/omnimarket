# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerMorningTickVerdictRun: reads one fire's evidence and asks the pure verdict node.

``handle(request: ModelTickVerdictRunRequest) -> ModelTickVerdictResult``. The run log, the
Workflow result file and the tick's result JSON are read here and nowhere else; what the
declared reader needs goes to ``HandlerMorningTickVerdict`` (OMN-20689).
"""

from __future__ import annotations

from pathlib import Path

from omnimarket.models.morning_tick.model_tick_verdict import (
    ModelTickVerdictRequest,
    ModelTickVerdictResult,
    ModelTickVerdictRunRequest,
    ModelVerdictPolicy,
)
from omnimarket.nodes.node_morning_tick_verdict_compute.handlers.handler_morning_tick_verdict import (
    HandlerMorningTickVerdict,
)
from omnimarket.nodes.node_morning_tick_verdict_effect.adapters.adapter_tick_evidence import (
    read_evidence,
)


class HandlerMorningTickVerdictRun:
    """Evidence reader in front of the pure verdict."""

    def __init__(self, policy: ModelVerdictPolicy) -> None:
        self._policy = policy
        self._judge = HandlerMorningTickVerdict()

    def handle(self, request: ModelTickVerdictRunRequest) -> ModelTickVerdictResult:
        reader = self._policy.readers.get(request.workflow)
        judged = ModelTickVerdictRequest(
            workflow=request.workflow,
            phase=request.phase,
            exit=request.exit,
            selftest=request.selftest,
            policy=self._policy,
            **(
                {}
                if reader is None
                else {
                    "evidence": read_evidence(
                        reader=reader,
                        policy=self._policy,
                        run_log=Path(request.run_log),
                        run_date=request.run_date,
                        fire_id=request.fire_id,
                        result_file=Path(request.result_file)
                        if request.result_file
                        else None,
                        tick_result_file=(
                            Path(request.tick_result_file)
                            if request.tick_result_file
                            else None
                        ),
                    )
                }
            ),
        )
        return self._judge.handle(judged)
