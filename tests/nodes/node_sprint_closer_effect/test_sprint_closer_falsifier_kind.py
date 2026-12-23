# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A criterion is met only by a passing behaviour check bound to it that runs every test its falsifier names."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_sprint_closer_eligibility import (
    decide_eligibility,
)
from omnimarket.nodes.node_sprint_closer_effect.models import (
    EnumCloserAction,
    EnumCloserVerdict,
    ModelTicketEvidence,
    ModelTicketOutcome,
)
from tests.nodes.node_sprint_closer_effect.closer_fakes import (
    PLAN,
    TEST_FILE,
    Linear,
    checks,
    description,
    sources,
)

pytestmark = pytest.mark.unit


def _run(falsifier: str, *commands: str, **kw: object) -> ModelTicketOutcome:
    linear = Linear(description(falsifier))
    return sources(linear, checks(*commands, **kw)).run_ticket(PLAN, "OMN-1")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("falsifier", "commands"),
    [
        (
            f"uv run pytest {TEST_FILE} -q, failing at the merge base",
            (f"uv run pytest {TEST_FILE} -q --no-cov -p no:randomly",),
        ),
        (f"uv run pytest {TEST_FILE} -q", ("uv run --frozen pytest tests -q",)),
        (
            f"`uv run pytest {TEST_FILE}::test_a -q` fails at the merge base.",
            (f"uv run pytest {TEST_FILE} -q",),
        ),
        (
            f'uv run pytest {TEST_FILE} -k "a or b" -q',
            (f'uv run pytest {TEST_FILE} -k "a or b" -q',),
        ),
        (
            "uv run pytest tests/test_a.py tests/test_b.py -q",
            ("uv run pytest tests/test_a.py", "uv run pytest tests/test_b.py"),
        ),
    ],
)
def test_a_check_that_runs_every_named_test_closes(
    falsifier: str, commands: tuple[str, ...]
) -> None:
    outcome = _run(falsifier, *commands)
    assert outcome.action is EnumCloserAction.SET_DONE, outcome.missing


@pytest.mark.parametrize(
    ("falsifier", "commands"),
    [
        # another test file, or only one of the two named
        (f"uv run pytest {TEST_FILE} -q", ("uv run pytest tests/test_y.py -q",)),
        (
            "uv run pytest tests/test_a.py tests/test_b.py -q",
            ("uv run pytest tests/test_a.py",),
        ),
        (
            "uv run pytest tests/test_a.py -q and uv run pytest tests/test_b.py -q",
            ("uv run pytest tests/test_a.py",),
        ),
        # a narrowed run does not run every named test
        (f"uv run pytest {TEST_FILE} -q", (f"uv run pytest {TEST_FILE} -k one",)),
        (f"uv run pytest {TEST_FILE} -q", (f"uv run pytest {TEST_FILE} -m unit",)),
        (f"uv run pytest {TEST_FILE} -q", (f"uv run pytest {TEST_FILE}::test_a",)),
        (
            f"uv run pytest {TEST_FILE} -q",
            (f"uv run pytest {TEST_FILE} --deselect {TEST_FILE}::test_a",),
        ),
        (f"uv run pytest {TEST_FILE} -q", (f"uv run pytest {TEST_FILE} || true",)),
        (f"uv run pytest {TEST_FILE} -q", (f"grep -c def {TEST_FILE}",)),
    ],
)
def test_a_check_that_does_not_run_every_named_test_leaves_the_criterion_open(
    falsifier: str, commands: tuple[str, ...]
) -> None:
    outcome = _run(falsifier, *commands)
    assert outcome.verdict is EnumCloserVerdict.LEAVE
    assert any("AC1" in m and "falsifier" in m for m in outcome.missing)


@pytest.mark.parametrize(
    "falsifier",
    [
        "the replay run on a lab host lists a wrong close",
        f"uv run pytest {TEST_FILE} -q, then a lab readback shows the row",
        f"uv run pytest {TEST_FILE} -v selects no test",
        "uv run pytest over the verifier tests",
    ],
)
def test_any_other_falsifier_leaves_the_criterion_open(falsifier: str) -> None:
    outcome = _run(falsifier)
    assert outcome.verdict is EnumCloserVerdict.LEAVE
    assert any("AC1" in m and "falsifier" in m for m in outcome.missing)


def test_a_criterion_with_no_falsifier_is_left() -> None:
    linear = Linear("- [x] AC1: criterion\n")
    outcome = sources(linear, checks()).run_ticket(PLAN, "OMN-1")
    assert outcome.verdict is EnumCloserVerdict.LEAVE
    assert any("AC1" in m and "falsifier" in m for m in outcome.missing)


def test_a_check_that_is_not_a_behaviour_check_is_left() -> None:
    outcome = _run(f"uv run pytest {TEST_FILE} -q", proof_class="surrogate")
    assert outcome.verdict is EnumCloserVerdict.LEAVE


def test_a_draft_binding_does_not_bind() -> None:
    outcome = _run(f"uv run pytest {TEST_FILE} -q", drafts=("AC1",))
    assert outcome.verdict is EnumCloserVerdict.LEAVE


@pytest.mark.parametrize(
    ("kw", "reason"),
    [
        ({"seen_running": ("integration row r1",)}, "SEEN RUNNING"),
        ({"merged_prs": ("OmniNode-ai/omnimarket#10",)}, "merged pull request"),
    ],
)
def test_a_reading_or_a_merged_pr_alone_leaves_the_criterion_open(
    kw: dict[str, object], reason: str
) -> None:
    ev = ModelTicketEvidence.model_validate(
        {
            "ticket_id": "OMN-1",
            "criteria": ("AC1",),
            "criteria_ticked": ("AC1",),
            "child_count": 0,
            **kw,
        }
    )
    el = decide_eligibility(ev)
    assert el.verdict is EnumCloserVerdict.LEAVE
    assert any("AC1" in m and reason in m for m in el.missing)
