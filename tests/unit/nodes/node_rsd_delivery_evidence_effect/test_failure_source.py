# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""The same check name can fail at the guard, during set-up, or in a test."""

import pytest

from omnimarket.models.model_github_gateway_io import ModelJobStep, ModelRunJob
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_rsd_delivery_evidence import (
    ModelRedFacts,
    failure_source,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("name", "draft", "cause"),
    [
        ("Refuse a draft", True, "draft_guard"),
        ("Refuse a draft", False, "stale_draft_run"),
        ("Refuse a draft", None, "unclassified"),
        ("Refuse a draft ", True, "unclassified"),
        ("Run tests", True, "unclassified"),
        ("Set up job", False, "unclassified"),
        ("external action", False, "unclassified"),
    ],
)
def test_closed_vocabulary(name: str, draft: bool | None, cause: str) -> None:
    step = ModelJobStep(number=3, name=name, status="completed", conclusion="failure")
    job = ModelRunJob(
        id=123,
        name="CI",
        run_attempt=1,
        status="completed",
        conclusion="failure",
        steps=[step],
    )

    def read(candidate: ModelRunJob) -> tuple[str, str | None]:
        return failure_source(
            candidate,
            draft=draft,
            guard_names=("Refuse a draft",),
            facts=None,
        )

    assert read(job) == (cause, name)
    assert read(job.model_copy(update={"conclusion": "timed_out"})) == (
        "unclassified",
        None,
    )
    assert read(job.model_copy(update={"steps": []})) == ("unclassified", None)
    assert read(
        job.model_copy(update={"steps": [step, step.model_copy(update={"number": 4})]})
    ) == ("unclassified", None)


@pytest.mark.parametrize(
    ("kind", "outcome", "expected"),
    [
        ("junit", "error_setup", "unclassified"),
        ("junit", "failed_collection", "unclassified"),
        ("junit", None, "unclassified"),
        ("junit", "failed_call", "test_result"),
        ("log_lines", "failed_call", "unclassified"),
    ],
)
def test_junit_is_a_format_not_a_verdict(
    kind: str, outcome: str | None, expected: str
) -> None:
    job = ModelRunJob(
        id=123,
        name="CI",
        run_attempt=1,
        status="completed",
        conclusion="failure",
        steps=[
            ModelJobStep(
                number=3, name="tests", status="completed", conclusion="failure"
            )
        ],
    )
    subject = {"repo": "org/project", "pr_number": 9, "head_sha": "a" * 40}
    record = {
        **subject,
        "job_id": 123,
        "check": "CI",
        "digest_kind": kind,
        "outcome": outcome,
    }

    def classify(**change: object) -> str:
        facts = ModelRedFacts.model_validate(
            {**subject, "status": "found", "records": [{**record, **change}]}
        )
        return failure_source(
            job, draft=False, guard_names=("Refuse a draft",), facts=facts
        )[0]

    assert classify() == expected
    assert classify(head_sha="b" * 40) == "unclassified"
    assert classify(job_id=124) == "unclassified"
    assert classify(pr_number=8) == "unclassified"
    assert classify(failing_step="other") == "unclassified"


def test_scalar_setting_cannot_make_substrings_draft_guards() -> None:
    job = ModelRunJob(
        id=111,
        name="CI",
        run_attempt=1,
        status="completed",
        conclusion="failure",
        steps=[
            ModelJobStep(
                number=1, name="draft", status="completed", conclusion="failure"
            )
        ],
    )
    settings = {"guard_names": "Refuse a draft"}
    assert failure_source(
        job, draft=True, guard_names=settings["guard_names"], facts=None
    ) == ("unclassified", "draft")
