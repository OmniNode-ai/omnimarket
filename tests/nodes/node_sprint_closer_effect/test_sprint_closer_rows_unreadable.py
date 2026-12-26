# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A refused or failed integration-rows read leaves the verdict to the checks and is named in the outcome, and the
closer hands dod_verify the per-check time limit its contract declares."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

from omnimarket.nodes.node_sprint_closer_effect.handlers import sprint_closer_sources
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    LinearIssue,
    LiveSprintCloserSources,
    live_sources_from_env,
)
from omnimarket.nodes.node_sprint_closer_effect.models import (
    EnumCheckStatus,
    EnumCloserAction,
    EnumCloserVerdict,
    ModelCheckResult,
    ModelSprintCloserPlan,
    ModelTicketOutcome,
)
from tests.nodes.node_sprint_closer_effect.closer_seam import AllowingCloseout

pytestmark = pytest.mark.unit

_LIMIT = "DOD_VERIFY_CHECK_TIMEOUT_S"
PLAN = ModelSprintCloserPlan(
    project_id="p", owner_assignees=("Owner",), actor="closer", dry_run=False
)


class TopicAuthorizationFailedError(Exception):
    pass


def _refused() -> Sequence[bytes]:
    raise TopicAuthorizationFailedError("broker refused")


class _Linear:
    def __init__(self) -> None:
        self.done: list[str] = []
        self.comments: list[str] = []

    def read_issue(self, ticket_id: str) -> LinearIssue:
        return LinearIssue(
            identifier=ticket_id,
            title=ticket_id,
            description="- [ ] AC1: one -- falsifier: uv run pytest tests/test_one.py\n",
            state="Done" if ticket_id in self.done else "In Review",
            assignee="Owner",
        )

    def comment(self, ticket_id: str, body: str) -> None:
        self.comments.append(body)

    def set_done(self, ticket_id: str) -> None:
        self.done.append(ticket_id)


class _Dod:
    def __init__(self, status: EnumCheckStatus | None) -> None:
        self.status = status

    def run(
        self, ticket_id: str
    ) -> tuple[str | None, str | None, tuple[ModelCheckResult, ...]]:
        if self.status is None:
            return None, "dod_verify found no contract", ()
        check = ModelCheckResult(
            evidence_id="e1",
            status=self.status,
            binds=("AC1",),
            proof_class="behavior",
            test_commands=("uv run pytest tests/test_one.py -q",),
        )
        return "repo@sha:contracts/OMN-1.yaml", None, (check,)


def _run(
    status: EnumCheckStatus | None,
) -> tuple[ModelTicketOutcome, _Linear]:
    linear = _Linear()
    sources = LiveSprintCloserSources(
        linear=cast(Any, linear),
        dod=cast(Any, _Dod(status)),
        integration_rows=_refused,
        closeout=AllowingCloseout(),
    )
    return sources.run_ticket(PLAN, "OMN-1"), linear


def test_refused_rows_read_still_closes_on_passing_checks() -> None:
    outcome, linear = _run(EnumCheckStatus.PASS)
    assert outcome.verdict is EnumCloserVerdict.CLOSE
    assert outcome.action is EnumCloserAction.SET_DONE
    assert linear.done == ["OMN-1"]
    assert outcome.integration_rows_error == "TopicAuthorizationFailedError"
    assert outcome.error is None


def test_refused_rows_read_still_leaves_on_a_failing_check() -> None:
    outcome, linear = _run(EnumCheckStatus.FAIL)
    assert outcome.verdict is EnumCloserVerdict.LEAVE
    assert linear.done == []
    assert outcome.integration_rows_error == "TopicAuthorizationFailedError"


def test_refused_rows_read_without_checks_says_unread_not_absent() -> None:
    outcome, linear = _run(None)
    assert outcome.verdict is EnumCloserVerdict.LEAVE
    assert linear.done == []
    assert any(
        "could not be read (TopicAuthorizationFailedError)" in m
        for m in outcome.missing
    )
    assert not any("holds no SEEN RUNNING" in m for m in outcome.missing)


def test_a_wrapped_refusal_names_the_broker_error() -> None:
    def wrapped() -> Sequence[bytes]:
        try:
            return _refused()
        except TopicAuthorizationFailedError as exc:
            raise ConnectionError("consumer did not start") from exc

    sources = LiveSprintCloserSources(
        linear=cast(Any, _Linear()),
        dod=cast(Any, _Dod(EnumCheckStatus.PASS)),
        integration_rows=wrapped,
        closeout=AllowingCloseout(),
    )
    outcome = sources.run_ticket(PLAN, "OMN-1")
    assert outcome.integration_rows_error == (
        "ConnectionError: TopicAuthorizationFailedError"
    )


def test_a_readable_topic_names_no_error() -> None:
    sources = LiveSprintCloserSources(
        linear=cast(Any, _Linear()),
        dod=cast(Any, _Dod(None)),
        integration_rows=lambda: (),
    )
    outcome = sources.run_ticket(PLAN, "OMN-1")
    assert outcome.integration_rows_error is None
    assert any("holds no SEEN RUNNING" in m for m in outcome.missing)


def _declared_limit() -> str:
    contract = Path(sprint_closer_sources.__file__).parents[1] / "contract.yaml"
    declared = yaml.safe_load(contract.read_text(encoding="utf-8"))
    return str(declared["env_dependencies"][_LIMIT]["default"])


def _limit_dod_verify_saw(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    seen = tmp_path / "seen"
    script = tmp_path / "fake_python.sh"
    script.write_text(f'#!/bin/sh\nprintf %s "${_LIMIT}" > "{seen}"\n')
    script.chmod(0o755)
    monkeypatch.setenv("ONEX_SPRINT_CLOSER_DOD_PYTHON", str(script))
    live_sources_from_env(tmp_path).dod.run("OMN-1")
    return seen.read_text()


def test_dod_verify_gets_the_contract_default_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(_LIMIT, raising=False)
    declared = _declared_limit()
    assert float(declared) > 30
    assert _limit_dod_verify_saw(tmp_path, monkeypatch) == declared


def test_the_environment_overrides_the_contract_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(_LIMIT, "77")
    assert _limit_dod_verify_saw(tmp_path, monkeypatch) == "77"
