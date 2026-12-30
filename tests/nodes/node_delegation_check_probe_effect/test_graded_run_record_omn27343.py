# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27343: a graded delegation check carries the build and the answer it graded, so a lane can reproduce its grade.

C16 artifact 16370767768 carried a grade and no build and no raw reply, and its reply was unrecoverable.
"""

from __future__ import annotations

from typing import Any

from _gateway_fake import FakeGateway

from omnimarket.nodes.node_delegation_check_probe_effect.handlers.gateway_checks import (
    GatewayRunSettings,
    run_gateway_check,
)
from omnimarket.nodes.node_delegation_check_probe_effect.models.model_gateway_check import (
    ModelGatewayObservation,
)

SETTINGS = GatewayRunSettings(run_budget_s=5.0, poll_interval_s=0.0)
SHA = "7ec1521b5ae1eed39a365e14448f6421d48b4a66"


def _gateway(*, build: str | None, answer: str | None) -> FakeGateway:
    gateway = FakeGateway()

    def override(
        method: str, path: str, auth: str, body: Any
    ) -> ModelGatewayObservation | None:
        if path == "/health":
            return ModelGatewayObservation(
                status=200,
                body={"status": "ok", **({"build_sha": build} if build else {})},
            )
        if path.endswith("/receipt") or "/receipt?" in path:
            served = gateway._answer(method, path, auth, body)
            if isinstance(served.body, dict) and answer is not None:
                return ModelGatewayObservation(
                    status=200, body={**served.body, "result_content": answer}
                )
        return None

    gateway.override = override
    return gateway


def test_receipt_names_model_and_cost_in_the_graded_run_record() -> None:
    reading = run_gateway_check(
        "C16", _gateway(build=SHA, answer="alive"), SETTINGS, sleep=lambda _s: None
    )
    runs = [r for r in reading.graded_runs if r.status == "completed"]
    assert runs, "the healthy run is recorded"
    healthy = runs[0]
    assert healthy.model == "served-model"
    assert healthy.total_tokens == 41
    assert healthy.answer == "alive"


def test_graded_run_record_names_the_build_the_gateway_reported() -> None:
    reading = run_gateway_check(
        "C16", _gateway(build=SHA, answer="alive"), SETTINGS, sleep=lambda _s: None
    )
    assert reading.build_sha == SHA


def test_graded_run_record_names_no_build_when_the_gateway_names_none() -> None:
    """Known-bad control: a /health body with no build key records None, never a guess."""
    reading = run_gateway_check(
        "C16", _gateway(build=None, answer="alive"), SETTINGS, sleep=lambda _s: None
    )
    assert reading.build_sha is None


def test_graded_run_record_keeps_the_dying_run_failure_and_caps_a_long_answer() -> None:
    reading = run_gateway_check(
        "C16", _gateway(build=SHA, answer="x" * 5000), SETTINGS, sleep=lambda _s: None
    )
    failed = [r for r in reading.graded_runs if r.status == "failed"]
    assert failed
    assert failed[0].failure_code == "ONEX_TASK_CLASS_UNKNOWN"
    assert all(len(r.answer or "") <= 500 for r in reading.graded_runs)
