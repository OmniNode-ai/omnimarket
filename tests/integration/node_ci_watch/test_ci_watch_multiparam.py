# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""WS-5 Wave 3 — multi-parameter integration coverage for node_ci_watch.

COMPUTE node (Variant A): the handler is driven in-process. The gh-CLI boundary
(``_fetch_ci_status``) is overridden via a subclass that replays a scripted
sequence of typed ``ModelCiStatusFetch`` snapshots — never subprocess
monkeypatch. Each parametrized case asserts the TYPED ``ModelCiWatchResult``
terminal_status + failed_checks + auto_fix_status + number of status reads.

Negative controls:
  * a failing snapshot with auto_fix off must terminate FAILED and surface the
    failing check names;
  * a gh query error must terminate ERROR (the OMN-12428 fail-loud path), never
    a green PASS.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_ci_watch.handlers.handler_ci_watch import (
    EnumCiTerminalStatus,
    HandlerCiWatch,
    ModelCiStatusFetch,
    ModelCiWatchCommand,
    ModelCiWatchResult,
    ModelFailedCheck,
)

REPO = "OmniNode-ai/omnimarket"


def _green() -> ModelCiStatusFetch:
    return ModelCiStatusFetch(failed_checks=[], failure_summary="", query_error=None)


def _failing(*names: str) -> ModelCiStatusFetch:
    checks = [ModelFailedCheck(name=n, conclusion="failure") for n in names]
    return ModelCiStatusFetch(
        failed_checks=checks,
        failure_summary="boom log excerpt",
        query_error=None,
    )


def _query_error() -> ModelCiStatusFetch:
    return ModelCiStatusFetch(
        failed_checks=[],
        failure_summary="gh pr checks error: transport failure",
        query_error="gh pr checks error: transport failure",
    )


class _StubCiWatch(HandlerCiWatch):
    """Replay scripted CI snapshots and count how many were read."""

    def __init__(self, fetches: list[ModelCiStatusFetch]) -> None:
        self._fetches = list(fetches)
        self.reads = 0

    def _fetch_ci_status(self, repo: str, pr_number: int) -> ModelCiStatusFetch:
        fetch = self._fetches[self.reads]
        self.reads += 1
        return fetch


@pytest.mark.integration
@pytest.mark.parametrize(
    ("fetches", "kwargs", "expect"),
    [
        # dry_run short-circuits to PASSED with no fetch consumed.
        pytest.param(
            [],
            {"dry_run": True},
            {"status": EnumCiTerminalStatus.PASSED, "failed": 0, "reads": 0},
            id="dry-run-passed",
        ),
        # A truly-green snapshot is PASSED.
        pytest.param(
            [_green()],
            {},
            {"status": EnumCiTerminalStatus.PASSED, "failed": 0, "reads": 1},
            id="green-passed",
        ),
        # NEGATIVE CONTROL: failing + auto_fix off -> FAILED, names surfaced.
        pytest.param(
            [_failing("pytest", "mypy")],
            {"auto_fix": False},
            {"status": EnumCiTerminalStatus.FAILED, "failed": 2, "reads": 1},
            id="failing-no-autofix",
        ),
        # NEGATIVE CONTROL: gh query error -> ERROR (never green).
        pytest.param(
            [_query_error()],
            {},
            {"status": EnumCiTerminalStatus.ERROR, "failed": 0, "reads": 1},
            id="query-error",
        ),
        # auto_fix: a green second snapshot is on offer and is never read.
        pytest.param(
            [_failing("pytest", "mypy"), _green()],
            {"auto_fix": True, "max_fix_cycles": 3},
            {
                "status": EnumCiTerminalStatus.FAILED,
                "failed": 2,
                "reads": 1,
                "auto_fix_status": "repair_not_sent: no repair was sent",
            },
            id="autofix-repair-not-sent",
        ),
    ],
)
async def test_ci_watch_multiparam(
    fetches: list[ModelCiStatusFetch],
    kwargs: dict[str, object],
    expect: dict[str, object],
) -> None:
    handler = _StubCiWatch(fetches)
    command = ModelCiWatchCommand(
        pr_number=321,
        repo=REPO,
        correlation_id="cid-ci-watch",
        **kwargs,
    )

    result = handler.handle(command)

    assert isinstance(result, ModelCiWatchResult)
    assert result.pr_number == 321
    assert result.repo == REPO
    assert result.terminal_status == expect["status"]
    assert len(result.failed_checks) == expect["failed"]
    assert result.cycles == []
    assert handler.reads == expect["reads"]
    assert result.auto_fix_status == expect.get("auto_fix_status", "")
    if expect["status"] == EnumCiTerminalStatus.FAILED:
        names = {c.name for c in result.failed_checks}
        assert names == {"pytest", "mypy"}
