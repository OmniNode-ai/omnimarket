# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether the job's own whole declared suite passed, failed or gave no result (OMN-28279)."""

from __future__ import annotations

from collections.abc import Sequence

from omnimarket.models.model_delegated_code_edit import ModelCheckResult
from omnimarket.nodes.node_delegated_code_edit_orchestrator.models.model_code_job_final_tests import (
    CheckFact,
    CheckStatus,
    FinalTests,
    FinalTestsAnswer,
    SuiteFacts,
)


def final_tests_of(
    facts: SuiteFacts,
) -> FinalTestsAnswer:
    """Say whether the last whole declared suite of one code job passed, failed or gave no result.

    The fields of facts:
    checks: one entry for each declared check of the last whole suite that still belongs to the code
    the job ended with, or None when no such suite stands.
    In one entry, status is passed, failed, timeout or infra_error, and exit_code is the exit code of
    the check's process, or None when there was none. A negative exit_code means the process was
    killed by a signal. A killed check is not a failure, whatever its status says.

    Take the first rule that fits, in this order.
    1. checks is None or holds no entry: no_result.
    2. at least one entry has status failed and was not killed: failed. One such entry is enough,
       whatever the other entries say.
    3. at least one entry has status timeout or infra_error, or was killed: no_result.
    4. every entry has status passed: passed.
    """
    checks = facts.checks
    if not checks:
        return FinalTestsAnswer(final_tests=FinalTests.NO_RESULT)

    def killed(entry: CheckFact) -> bool:
        return entry.exit_code is not None and entry.exit_code < 0

    if any(
        entry.status == CheckStatus.FAILED and not killed(entry) for entry in checks
    ):
        return FinalTestsAnswer(final_tests=FinalTests.FAILED)
    if any(
        entry.status in (CheckStatus.TIMEOUT, CheckStatus.INFRA_ERROR) or killed(entry)
        for entry in checks
    ):
        return FinalTestsAnswer(final_tests=FinalTests.NO_RESULT)
    if all(entry.status == CheckStatus.PASSED for entry in checks):
        return FinalTestsAnswer(final_tests=FinalTests.PASSED)
    return FinalTestsAnswer(final_tests=FinalTests.NO_RESULT)


def final_tests_of_suite(kept: Sequence[ModelCheckResult] | None) -> FinalTests:
    """The decision over the last whole suite that still belongs to the code."""
    facts = SuiteFacts(
        checks=None
        if kept is None
        else tuple(
            CheckFact(status=CheckStatus(c.status), exit_code=c.exit_code) for c in kept
        )
    )
    return final_tests_of(facts).final_tests


__all__ = ["final_tests_of", "final_tests_of_suite"]
