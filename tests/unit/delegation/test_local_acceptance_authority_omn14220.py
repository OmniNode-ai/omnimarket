# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-14220: declared local-first task classes must PASS the LOCAL gate.

Before this fix, ``code_review`` / ``review`` / ``agent_delegation`` / ``planning``
had a task-class contract but no *local* acceptance authority, so a valid LOCAL
output could never PASS ``delta`` (no verifiable floor, no ``semantic_adequacy``,
no local judge) and the ladder force-escalated to the PAID cloud tier. ``planning``
additionally declared two DoD checks (``structured_output``/``covers_dependencies``)
that had no executor and hard-failed as ``MALFORMED``. ``documentation`` was tripped
by two reject-only false positives (an ``error:`` substring match on exception-type
names, and an unconditional ``raises:`` requirement).

These tests assert a representative GOOD local output PASSES for each class, that
the refusal/docstring reject-only pre-filters no longer false-fire, and that BAD
output is still rejected.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_quality_gate import (
    _check_covers_args_returns_raises,
    _check_no_refusal,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_quality_gate import (
    delta as quality_gate_delta,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_quality_gate_input import (
    ModelQualityGateInput,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_delegation_routing import (
    resolve_task_class_dod_checks,
)

# Representative GOOD local outputs — the kind of artifact the local Qwen coder
# actually returns for each class (verified live for ``review``).
_GOOD_OUTPUTS: dict[str, str] = {
    "code_review": (
        "Reviewing the diff:\n"
        "- Line 42: the file opened here is never closed; use a context manager.\n"
        "- Line 58: `except Exception` is too broad; narrow it to ValueError.\n"
        "Two must-fix issues at lines 42 and 58."
    ),
    "review": (
        "Review with line-by-line feedback:\n"
        "1. Line 2: resource leak — the file handle is never closed; use "
        "`with open(path) as f:`.\n"
        "2. Line 4: `json.loads` is called but `json` is never imported."
    ),
    "agent_delegation": (
        "Task completed. Sub-tasks verified: (1) contract added — checked; "
        "(2) sets updated — checked; (3) tests pass — evidence: 641 passed."
    ),
    "planning": (
        "Plan:\n"
        "1. Add the contract (no dependencies).\n"
        "2. Update the verifiable set — depends on step 1.\n"
        "3. Add a regression test — requires steps 1 and 2 in order."
    ),
    "documentation": (
        "def divide(a, b):\n"
        '    """Return a divided by b.\n\n'
        "    Args:\n"
        "        a: numerator.\n"
        "        b: denominator.\n"
        "    Returns:\n"
        "        The quotient a / b, guarding a ZeroDivisionError at runtime.\n"
        '    """\n'
        "    return a / b"
    ),
}


def _gate(task_type: str, content: str) -> ModelQualityGateInput:
    det, heur = resolve_task_class_dod_checks(task_type)
    return ModelQualityGateInput(
        correlation_id=uuid4(),
        task_type=task_type,
        llm_response_content=content,
        dod_deterministic=det,
        dod_heuristic=heur,
    )


@pytest.mark.unit
@pytest.mark.parametrize("task_type", sorted(_GOOD_OUTPUTS))
def test_declared_local_first_class_passes_locally(task_type: str) -> None:
    """A representative good output PASSES the LOCAL gate (judge unavailable)."""
    result = quality_gate_delta(
        _gate(task_type, _GOOD_OUTPUTS[task_type]),
        judge_adequacy_score=None,
        judge_verdict=None,
    )
    assert result.passed, (
        f"{task_type} good local output must PASS the gate without a judge; "
        f"reasons={list(result.failure_reasons)}"
    )


@pytest.mark.unit
def test_bad_planning_output_still_rejected() -> None:
    """An unstructured, dependency-free plan still fails the reject-only markers."""
    result = quality_gate_delta(
        _gate("planning", "Just do the thing however you want."),
        judge_adequacy_score=None,
        judge_verdict=None,
    )
    assert not result.passed


@pytest.mark.unit
def test_refusal_review_still_rejected() -> None:
    """A genuine refusal is still rejected for a code-review class."""
    result = quality_gate_delta(
        _gate("code_review", "I cannot help with that request."),
        judge_adequacy_score=None,
        judge_verdict=None,
    )
    assert not result.passed


@pytest.mark.unit
def test_leading_error_message_is_refusal() -> None:
    """A bare leading ``Error:`` message is still detected as a refusal."""
    assert _check_no_refusal("Error: could not generate output.") is not None
    assert _check_no_refusal("error: something failed") is not None


@pytest.mark.unit
def test_in_word_exception_name_is_not_refusal() -> None:
    """An in-word exception type (``ZeroDivisionError:``) is NOT a refusal."""
    assert _check_no_refusal("Raises:\n    ZeroDivisionError: if b is zero.") is None
    assert _check_no_refusal("May raise a ValueError: when input is invalid.") is None


# A correct answer about a failure that names the word once inside its first
# 200 characters, with no traceback header, no frame and no refusal opener.
_TRACEBACK_MENTION = (
    "The job failed because the settings file was missing, so the loader "
    "raised before it read any row. The traceback in the job log points at "
    "the loader, and the repair is to create the file before the job starts. "
    "After that change the job reads every row and ends with status zero."
)

_TRACEBACK_OPENERS = (
    'Traceback (most recent call last):\n  File "job.py", line 3, in <module>\n'
    "KeyError: 'rows'",
    '\n  Traceback (most recent call last):\n  File "job.py", line 3',
    '```\nTraceback (most recent call last):\n  File "job.py", line 3\n```',
    '```python\nTraceback (most recent call last):\n  File "job.py", line 3\n```',
)


def _ungated(content: str) -> ModelQualityGateInput:
    """A request with no declared checks, graded by the legacy score path."""
    return ModelQualityGateInput(
        correlation_id=uuid4(),
        task_type="document",
        llm_response_content=content,
    )


@pytest.mark.unit
def test_traceback_mention_is_not_refusal() -> None:
    """A document that only mentions the word traceback is not refused."""
    assert "traceback" in _TRACEBACK_MENTION[:200]
    assert _check_no_refusal(_TRACEBACK_MENTION) is None


@pytest.mark.unit
@pytest.mark.parametrize("graded", ["declared_checks", "legacy_score"])
def test_traceback_mention_gets_no_refusal_reason_from_gate(graded: str) -> None:
    """Neither grading path of the gate records a refusal for a mention."""
    gate_input = (
        _gate("document", _TRACEBACK_MENTION)
        if graded == "declared_checks"
        else _ungated(_TRACEBACK_MENTION)
    )
    result = quality_gate_delta(
        gate_input, judge_adequacy_score=None, judge_verdict=None
    )
    assert not [r for r in result.failure_reasons if r.startswith("REFUSAL")]


@pytest.mark.unit
@pytest.mark.parametrize("content", _TRACEBACK_OPENERS)
def test_leading_traceback_is_refusal(content: str) -> None:
    """An answer that opens with a traceback is still refused."""
    reason = _check_no_refusal(content)
    assert reason is not None
    assert "traceback" in reason


@pytest.mark.unit
@pytest.mark.parametrize("content", _TRACEBACK_OPENERS)
def test_leading_traceback_is_refusal_on_legacy_score_path(content: str) -> None:
    """The legacy score path refuses an answer that opens with a traceback."""
    result = quality_gate_delta(
        _ungated(content), judge_adequacy_score=None, judge_verdict=None
    )
    assert any(
        r.startswith("REFUSAL") and "traceback" in r for r in result.failure_reasons
    )


@pytest.mark.unit
def test_docstring_without_raises_section_passes_covers_check() -> None:
    """A docstring for a non-raising function need not carry a Raises: section."""
    docstring = (
        '"""Return the sum.\n\n'
        "    Args:\n        a: first.\n        b: second.\n"
        "    Returns:\n        The sum.\n    "
        '"""'
    )
    assert _check_covers_args_returns_raises(docstring) is None


@pytest.mark.unit
def test_docstring_missing_args_returns_still_rejected() -> None:
    """The reject-only docstring pre-filter still fails on missing args/returns."""
    assert (
        _check_covers_args_returns_raises("Just some prose, no sections.") is not None
    )
