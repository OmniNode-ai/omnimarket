# SPDX-FileCopyrightText: 2027 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Admission requires a non-empty, scoped and checked answer to the current job."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_delegated_code_edit_orchestrator.handlers.handler_delegated_code_edit_orchestrator import (
    reference_precheck,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.models.model_reference_proof import (
    ModelReferenceBinding,
    ModelReferenceProof,
)

pytestmark = pytest.mark.unit

_JOB = ModelReferenceBinding(
    base="1" * 40, frame="2" * 40, question="3" * 64, writable="4" * 64
)
_ID = "5" * 64
_RECORD = ModelReferenceProof(
    reference_id=_ID,
    binding=_JOB,
    tree="6" * 40,
    changed=1,
    outside=0,
    rc=0,
    passed=2,
    failed=0,
    skipped=7,
)


def test_declaration_and_readiness() -> None:
    assert reference_precheck(None, None, None) == "not_prechecked"
    assert reference_precheck(_ID, _JOB, None) == "missing_proof"
    assert reference_precheck(_ID, None, _RECORD) == "unresolved_base"
    assert reference_precheck("7" * 64, _JOB, _RECORD) == "binding_mismatch"
    assert reference_precheck(_ID, _JOB, _RECORD) == "passed"


@pytest.mark.parametrize("field", ["base", "frame", "question", "writable"])
def test_binding_changes(field: str) -> None:
    changed = _JOB.model_copy(update={field: "f" * len(getattr(_JOB, field))})
    assert reference_precheck(_ID, changed, _RECORD) == "binding_mismatch"


@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        ("changed", 0, "invalid_scope"),
        ("outside", 1, "invalid_scope"),
        ("tree", _JOB.frame, "invalid_scope"),
        ("rc", -9, "checks_failed"),
        ("rc", 1, "checks_failed"),
        ("failed", 1, "checks_failed"),
        ("passed", 0, "checks_failed"),
    ],
)
def test_proof_must_be_green(field: str, value: object, expected: str) -> None:
    record = _RECORD.model_copy(update={field: value})
    assert reference_precheck(_ID, _JOB, record) == expected


@pytest.mark.parametrize(
    "invalid", [{"rc": False}, {"passed": True}, {"skipped": -1}, {"answer": "x"}]
)
def test_proof_is_strict(invalid: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ModelReferenceProof.model_validate({**_RECORD.model_dump(), **invalid})


@pytest.mark.parametrize(
    "change",
    [
        {},
        {"precheck": "missing_proof"},
        {"verified_frame": "7" * 40},
        {"frame_at_pause": "8" * 40},
    ],
)
def test_resume_requires_both_frames_and_prior_acceptance(
    change: dict[str, str],
) -> None:
    current = _JOB.model_copy(update={"frame": _RECORD.tree})
    prior = {
        "precheck": "passed",
        "verified_frame": _JOB.frame,
        "frame_at_pause": current.frame,
    }
    assert reference_precheck(_ID, current, _RECORD, prior=prior) == "passed"
    wrong = {**prior, **change} if change else {}
    assert reference_precheck(_ID, current, _RECORD, prior=wrong) == "binding_mismatch"
    for field in ("base", "question", "writable"):
        edited = current.model_copy(update={field: "9" * len(getattr(current, field))})
        assert (
            reference_precheck(_ID, edited, _RECORD, prior=prior) == "binding_mismatch"
        )
