# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Task 7: Tests for node_ci_rerun_effect [OMN-8962]."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch
from uuid import UUID

import pytest
from pydantic import SecretStr, ValidationError

from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpResponse,
)
from omnimarket.nodes.node_ci_rerun_effect.handlers.handler_ci_rerun import (
    HandlerCiRerunEffect,
    superseded_head_refusal,
)
from omnimarket.nodes.node_ci_rerun_effect.models.model_ci_rerun_triggered_event import (
    ModelCiRerunTriggeredEvent,
)
from omnimarket.nodes.node_merge_sweep_triage_orchestrator.models.model_triage_request import (
    ModelCiRerunCommand,
)

_RUN_ID = UUID("00000000-0000-4000-a000-000000000001")
_CORR_ID = UUID("00000000-0000-4000-a000-000000000002")


@pytest.fixture(autouse=True)
def _mock_resolve_api_key_async(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub out resolve_api_key_async for all ci_rerun tests (no GITHUB_TOKEN in CI)."""
    monkeypatch.setattr(
        "omnimarket.nodes.node_ci_rerun_effect.handlers.handler_ci_rerun.resolve_api_key_async",
        AsyncMock(return_value=SecretStr("fake-token")),
    )


def _cmd(run_id_github: str = "99887766") -> ModelCiRerunCommand:
    return ModelCiRerunCommand(
        pr_number=600,
        repo="OmniNode-ai/omni_home",
        run_id_github=run_id_github,
        correlation_id=_CORR_ID,
        run_id=_RUN_ID,
        total_prs=3,
    )


@pytest.mark.asyncio
async def test_successful_rerun_returns_triggered_true() -> None:
    """GitHub rerun-failed-jobs API succeeds → rerun_triggered=True.

    Canonical thin shape (OMN-14242): handle() returns the typed
    ModelCiRerunTriggeredEvent directly — no ModelHandlerOutput envelope.
    """
    with patch.object(HandlerCiRerunEffect, "_rerun_sync", return_value=(True, None)):
        handler = HandlerCiRerunEffect()
        evt = await handler.handle(_cmd())

    assert isinstance(evt, ModelCiRerunTriggeredEvent)
    assert evt.rerun_triggered is True
    assert evt.error is None
    assert evt.run_id_github == "99887766"


@pytest.mark.asyncio
async def test_failed_rerun_returns_triggered_false_with_error() -> None:
    """GitHub rerun-failed-jobs API fails → rerun_triggered=False, error set."""
    with patch.object(
        HandlerCiRerunEffect,
        "_rerun_sync",
        return_value=(False, "run not found"),
    ):
        handler = HandlerCiRerunEffect()
        evt = await handler.handle(_cmd())

    assert isinstance(evt, ModelCiRerunTriggeredEvent)
    assert evt.rerun_triggered is False
    assert evt.error == "run not found"


@pytest.mark.asyncio
async def test_elapsed_seconds_recorded() -> None:
    """Elapsed time is non-negative."""
    with patch.object(HandlerCiRerunEffect, "_rerun_sync", return_value=(True, None)):
        handler = HandlerCiRerunEffect()
        evt = await handler.handle(_cmd())

    assert isinstance(evt, ModelCiRerunTriggeredEvent)
    assert evt.elapsed_seconds >= 0.0


@pytest.mark.asyncio
async def test_completion_event_carries_correct_metadata() -> None:
    """Completion event carries pr_number, repo, correlation_id, run_id, total_prs."""
    with patch.object(HandlerCiRerunEffect, "_rerun_sync", return_value=(True, None)):
        handler = HandlerCiRerunEffect()
        evt = await handler.handle(_cmd("12345678"))

    assert isinstance(evt, ModelCiRerunTriggeredEvent)
    assert evt.pr_number == 600
    assert evt.repo == "OmniNode-ai/omni_home"
    assert evt.correlation_id == _CORR_ID
    assert evt.run_id == _RUN_ID
    assert evt.total_prs == 3
    assert evt.run_id_github == "12345678"


# ---------------------------------------------------------------------------
# OMN-13416 — empty-commit re-trigger mode (CI event-delivery gap)
# ---------------------------------------------------------------------------


def _empty_commit_cmd() -> ModelCiRerunCommand:
    return ModelCiRerunCommand(
        pr_number=700,
        repo="OmniNode-ai/omni_home",
        run_id_github="",
        correlation_id=_CORR_ID,
        run_id=_RUN_ID,
        total_prs=1,
        retrigger_mode="empty_commit",
        head_branch="feat/wedged",
        head_sha="abc123",
        missing_required_contexts=("Runtime Sweep",),
    )


@pytest.mark.asyncio
async def test_empty_commit_mode_uses_empty_commit_path_not_rerun() -> None:
    """empty_commit mode must NOT call rerun-failed-jobs (no run to rerun)."""
    with (
        patch.object(
            HandlerCiRerunEffect,
            "_rerun_sync",
            side_effect=AssertionError("must not rerun in empty_commit mode"),
        ),
        patch.object(
            HandlerCiRerunEffect, "_empty_commit_sync", return_value=(True, None)
        ),
    ):
        handler = HandlerCiRerunEffect()
        evt = await handler.handle(_empty_commit_cmd())

    assert isinstance(evt, ModelCiRerunTriggeredEvent)
    assert evt.rerun_triggered is True
    assert evt.error is None
    assert evt.pr_number == 700


@pytest.mark.asyncio
async def test_empty_commit_mode_failure_surfaces_error() -> None:
    with patch.object(
        HandlerCiRerunEffect,
        "_empty_commit_sync",
        return_value=(False, "push rejected"),
    ):
        handler = HandlerCiRerunEffect()
        evt = await handler.handle(_empty_commit_cmd())

    assert isinstance(evt, ModelCiRerunTriggeredEvent)
    assert evt.rerun_triggered is False
    assert evt.error == "push rejected"


@pytest.mark.asyncio
async def test_empty_commit_mode_requires_head_branch_before_github_call() -> None:
    cmd = _empty_commit_cmd().model_copy(update={"head_branch": ""})
    with patch.object(
        HandlerCiRerunEffect,
        "_empty_commit_sync",
        side_effect=AssertionError("must not call GitHub without head_branch"),
    ):
        handler = HandlerCiRerunEffect()
        evt = await handler.handle(cmd)

    assert isinstance(evt, ModelCiRerunTriggeredEvent)
    assert evt.rerun_triggered is False
    assert evt.error == "empty_commit requires head_branch"


@pytest.mark.asyncio
async def test_empty_commit_mode_requires_head_sha_before_github_call() -> None:
    cmd = _empty_commit_cmd().model_copy(update={"head_sha": ""})
    with patch.object(
        HandlerCiRerunEffect,
        "_empty_commit_sync",
        side_effect=AssertionError("must not call GitHub without head_sha"),
    ):
        handler = HandlerCiRerunEffect()
        evt = await handler.handle(cmd)

    assert isinstance(evt, ModelCiRerunTriggeredEvent)
    assert evt.rerun_triggered is False
    assert evt.error == "empty_commit requires head_sha"


def test_ci_rerun_command_rejects_empty_rerun_failed_run_id() -> None:
    with pytest.raises(ValidationError, match="rerun_failed requires run_id_github"):
        ModelCiRerunCommand(
            pr_number=700,
            repo="OmniNode-ai/omni_home",
            run_id_github="",
            correlation_id=_CORR_ID,
            run_id=_RUN_ID,
            total_prs=1,
        )


def test_ci_rerun_command_rejects_empty_commit_with_run_id() -> None:
    with pytest.raises(
        ValidationError, match="empty_commit requires empty run_id_github"
    ):
        ModelCiRerunCommand(
            pr_number=700,
            repo="OmniNode-ai/omni_home",
            run_id_github="123456",
            correlation_id=_CORR_ID,
            run_id=_RUN_ID,
            total_prs=1,
            retrigger_mode="empty_commit",
            head_branch="feat/wedged",
            head_sha="abc123",
        )


def test_contract_declares_output_topic() -> None:
    """The CI-rerun EFFECT contract declares the topic it publishes on."""
    from pathlib import Path

    import omnimarket.nodes.node_ci_rerun_effect as node_pkg

    contract_text = (Path(node_pkg.__file__).parent / "contract.yaml").read_text()
    assert "onex.evt.omnimarket.pr-ci-rerun-triggered.v1" in contract_text


# ---------------------------------------------------------------------------
# OMN-27739 — whole-run re-run mode for a ghost job (run completed, a job still
# reads in_progress). Facts recorded from omnimarket#8041, 2026-12-17.
# ---------------------------------------------------------------------------

_UNSET = object()
_REF_MISSING = object()

# omnimarket#9964, 2027-01-01T21:28:18Z..21:28:30Z: four re-runs under the
# operator's account restarted runs on ab5b7ca3 while the live head was
# 69f71f4e. Every workflow here carries a ref-keyed concurrency group, so the
# later-started re-run of the older head evicted the live one: all four ended
# cancelled and the next run was blocked (OMN-28986).
_STALE_HEAD = "ab5b7ca335b8a547615cdf5ddbf367597284f36c"
_LIVE_HEAD = "69f71f4ea7170a07b23855e1ad7c5d107cd1fdfb"
_HEAD_BRANCH = "omn-23013-commitment-due-successor-list"

_GHOST_RUN_ID = "49938409999"
_GHOST_JOB_ID = 153919783604


class _FakeTransport:
    """Answers the three run calls from recorded bodies; keeps every request."""

    def __init__(
        self,
        run: dict[str, object],
        jobs: list[dict[str, object]],
        sent: list[tuple[str, str]],
        live_head: object = _UNSET,
    ) -> None:
        self._run = run
        self._jobs = jobs
        self._sent = sent
        # Default: the branch tip is the run's own head, so the head guard
        # (OMN-28986) passes and the test measures what it came to measure.
        self._live_head = run.get("head_sha") if live_head is _UNSET else live_head

    def send_sync(self, request: object) -> ModelGithubHttpResponse:
        method = request.method
        path = str(request.path)
        self._sent.append((method, path))
        if method == "POST" and path.endswith("/rerun"):
            return ModelGithubHttpResponse(status=201, headers={}, body={})
        if method == "GET" and "/jobs" in path:
            return ModelGithubHttpResponse(
                status=200, headers={}, body={"jobs": self._jobs}
            )
        if method == "GET" and "/git/ref/" in path:
            if self._live_head is _REF_MISSING:
                return ModelGithubHttpResponse(
                    status=422, headers={}, body={"message": "Reference does not exist"}
                )
            return ModelGithubHttpResponse(
                status=200, headers={}, body={"object": {"sha": self._live_head}}
            )
        return ModelGithubHttpResponse(status=200, headers={}, body=self._run)


def _rerun_run_cmd() -> ModelCiRerunCommand:
    return ModelCiRerunCommand(
        pr_number=8041,
        repo="OmniNode-ai/omnimarket",
        run_id_github=_GHOST_RUN_ID,
        correlation_id=_CORR_ID,
        run_id=_RUN_ID,
        total_prs=1,
        retrigger_mode="rerun_run",
    )


def _run_whole_run_mode(
    monkeypatch: pytest.MonkeyPatch,
    run: dict[str, object],
    jobs: list[dict[str, object]],
    live_head: object = _UNSET,
) -> tuple[ModelCiRerunTriggeredEvent, list[tuple[str, str]]]:
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "omnimarket.nodes.node_ci_rerun_effect.handlers.handler_ci_rerun.UrllibGithubLandingTransport",
        lambda _token: _FakeTransport(run, jobs, sent, live_head),
    )
    evt = asyncio.run(HandlerCiRerunEffect().handle(_rerun_run_cmd()))
    return evt, sent


def test_ghost_job_run_is_rerun_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run completed/success with job 153919783604 in_progress: POST the run rerun."""
    evt, sent = _run_whole_run_mode(
        monkeypatch,
        {
            "status": "completed",
            "conclusion": "success",
            "head_sha": _LIVE_HEAD,
            "head_branch": _HEAD_BRANCH,
        },
        [
            {
                "id": _GHOST_JOB_ID,
                "name": "repo-evidence / verify",
                "status": "in_progress",
                "conclusion": "success",
            }
        ],
    )

    assert evt.rerun_triggered is True
    assert evt.error is None
    assert (
        "POST",
        f"/repos/OmniNode-ai/omnimarket/actions/runs/{_GHOST_RUN_ID}/rerun",
    ) in sent


def test_failed_run_is_rerun_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    evt, sent = _run_whole_run_mode(
        monkeypatch,
        {
            "status": "completed",
            "conclusion": "failure",
            "head_sha": _LIVE_HEAD,
            "head_branch": _HEAD_BRANCH,
        },
        [{"id": 1, "name": "a", "status": "completed", "conclusion": "failure"}],
    )

    assert evt.rerun_triggered is True
    assert any(m == "POST" and p.endswith("/rerun") for m, p in sent)


def test_whole_run_mode_refuses_a_run_still_in_progress(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    evt, sent = _run_whole_run_mode(
        monkeypatch,
        {"status": "in_progress", "conclusion": None},
        [{"id": 1, "name": "a", "status": "in_progress", "conclusion": None}],
    )

    assert evt.rerun_triggered is False
    assert evt.error is not None
    assert "not completed" in evt.error
    assert not any(m == "POST" for m, _ in sent)


def test_whole_run_mode_refuses_a_clean_completed_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    evt, sent = _run_whole_run_mode(
        monkeypatch,
        {
            "status": "completed",
            "conclusion": "success",
            "head_sha": _LIVE_HEAD,
            "head_branch": _HEAD_BRANCH,
        },
        [{"id": 1, "name": "a", "status": "completed", "conclusion": "success"}],
    )

    assert evt.rerun_triggered is False
    assert evt.error is not None
    assert "neither failed nor holds a ghost" in evt.error
    assert not any(m == "POST" for m, _ in sent)


def test_rerun_run_mode_requires_run_id_github() -> None:
    with pytest.raises(ValidationError, match="rerun_run requires run_id_github"):
        ModelCiRerunCommand(
            pr_number=8041,
            repo="OmniNode-ai/omnimarket",
            run_id_github="",
            correlation_id=_CORR_ID,
            run_id=_RUN_ID,
            total_prs=1,
            retrigger_mode="rerun_run",
        )


@pytest.mark.parametrize(
    ("current", "job", "allow"),
    [
        pytest.param(2, 1, False, id="previous-attempt"),
        pytest.param(2, 3, False, id="future-attempt"),
        pytest.param(2, None, False, id="unstamped-job"),
        pytest.param(1, True, False, id="boolean-job"),
        pytest.param(True, 1, False, id="boolean-run"),
        pytest.param(0, 0, False, id="zero-attempt"),
        pytest.param(2, "2", False, id="wrong-type"),
        pytest.param(2, 2, True, id="current-ghost"),
    ],
)
def test_completed_success_requires_same_attempt_ghost(
    monkeypatch: pytest.MonkeyPatch, current: object, job: object, allow: bool
) -> None:
    row: dict[str, object] = {"status": "in_progress"}
    if job is not None:
        row["run_attempt"] = job
    event, sent = _run_whole_run_mode(
        monkeypatch,
        {
            "status": "completed",
            "conclusion": "success",
            "run_attempt": current,
            "head_sha": _LIVE_HEAD,
            "head_branch": _HEAD_BRANCH,
        },
        [row],
    )
    assert event.rerun_triggered is allow
    assert sum(method == "POST" for method, _ in sent) == int(allow)


@pytest.mark.parametrize("later", [False, True])
def test_combined_attempts_need_consistent_run_observation(
    monkeypatch: pytest.MonkeyPatch, later: bool
) -> None:
    event, sent = _run_whole_run_mode(
        monkeypatch,
        {
            "status": "completed",
            "conclusion": "success",
            "run_attempt": 2,
            "head_sha": _LIVE_HEAD,
            "head_branch": _HEAD_BRANCH,
        },
        [
            {"status": "completed", "run_attempt": 3 if later else 1},
            {"status": "in_progress", "run_attempt": 2},
        ],
    )
    assert event.rerun_triggered is (not later)
    assert sum(method == "POST" for method, _ in sent) == int(not later)


def test_same_attempt_ghost_needs_the_run_to_name_its_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    event, sent = _run_whole_run_mode(
        monkeypatch,
        {
            "status": "completed",
            "conclusion": "success",
            "head_sha": _LIVE_HEAD,
            "head_branch": _HEAD_BRANCH,
        },
        [{"status": "in_progress", "run_attempt": 1}],
    )

    assert event.rerun_triggered is False
    assert not any(method == "POST" for method, _ in sent)


# ---------------------------------------------------------------------------
# OMN-28986 — a re-run on a superseded head cancels the live run.
# ---------------------------------------------------------------------------


def _stale_run() -> dict[str, object]:
    return {
        "status": "completed",
        "conclusion": "failure",
        "head_sha": _STALE_HEAD,
        "head_branch": _HEAD_BRANCH,
    }


def test_a_whole_run_rerun_on_a_superseded_head_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The #9964 shape: the run is on ab5b7ca3, the branch tip is 69f71f4e."""
    evt, sent = _run_whole_run_mode(monkeypatch, _stale_run(), [], live_head=_LIVE_HEAD)

    assert evt.rerun_triggered is False
    assert evt.error is not None
    assert _STALE_HEAD in evt.error
    assert _LIVE_HEAD in evt.error
    assert not [s for s in sent if s[0] == "POST"], (
        "a re-run on a superseded head must never reach GitHub: it evicts the "
        "live run through the ref-keyed concurrency group"
    )


def test_a_whole_run_rerun_on_the_live_head_still_passes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The guard refuses a superseded head, not every re-run."""
    run = _stale_run()
    run["head_sha"] = _LIVE_HEAD
    evt, sent = _run_whole_run_mode(monkeypatch, run, [], live_head=_LIVE_HEAD)

    assert evt.rerun_triggered is True
    assert evt.error is None
    assert (
        "POST",
        f"/repos/OmniNode-ai/omnimarket/actions/runs/{_GHOST_RUN_ID}/rerun",
    ) in sent


def test_an_unreadable_live_head_is_refused_not_assumed_current(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A deleted branch answers 422; an unverified head is never treated as current."""
    evt, sent = _run_whole_run_mode(
        monkeypatch, _stale_run(), [], live_head=_REF_MISSING
    )

    assert evt.rerun_triggered is False
    assert evt.error is not None
    assert not [s for s in sent if s[0] == "POST"]


def test_an_error_body_is_not_read_as_a_live_head(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GitHub leaves an error body on the response; it is not 40 hex characters."""
    evt, sent = _run_whole_run_mode(
        monkeypatch, _stale_run(), [], live_head={"message": "Not Found"}
    )

    assert evt.rerun_triggered is False
    assert evt.error is not None
    assert "not a commit" in evt.error
    assert not [s for s in sent if s[0] == "POST"]


def test_a_run_naming_no_head_branch_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without a branch the live head cannot be read, so the re-run fails closed."""
    evt, sent = _run_whole_run_mode(
        monkeypatch,
        {"status": "completed", "conclusion": "failure", "head_sha": _STALE_HEAD},
        [],
    )

    assert evt.rerun_triggered is False
    assert evt.error is not None
    assert "head branch" in evt.error
    assert not [s for s in sent if s[0] == "POST"]


def test_rerun_failed_jobs_on_a_superseded_head_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The default mode reads the run too, so it cannot evict the live run either."""
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "omnimarket.nodes.node_ci_rerun_effect.handlers.handler_ci_rerun.UrllibGithubLandingTransport",
        lambda _token: _FakeTransport(_stale_run(), [], sent, _LIVE_HEAD),
    )

    evt = asyncio.run(HandlerCiRerunEffect().handle(_cmd()))

    assert evt.rerun_triggered is False
    assert evt.error is not None
    assert _LIVE_HEAD in evt.error
    assert not [s for s in sent if s[0] == "POST"]


def test_rerun_failed_jobs_on_the_live_head_still_passes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = _stale_run()
    run["head_sha"] = _LIVE_HEAD
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "omnimarket.nodes.node_ci_rerun_effect.handlers.handler_ci_rerun.UrllibGithubLandingTransport",
        lambda _token: _FakeTransport(run, [], sent, _LIVE_HEAD),
    )

    evt = asyncio.run(HandlerCiRerunEffect().handle(_cmd()))

    assert evt.rerun_triggered is True
    assert evt.error is None
    assert [s for s in sent if s[0] == "POST" and s[1].endswith("/rerun-failed-jobs")]


@pytest.mark.parametrize(
    ("run_head", "live_head", "refused"),
    [
        (_STALE_HEAD, _LIVE_HEAD, True),
        (_LIVE_HEAD, _LIVE_HEAD, False),
        (_LIVE_HEAD.upper(), _LIVE_HEAD, True),
        (_LIVE_HEAD[:7], _LIVE_HEAD, True),
        (_LIVE_HEAD, None, True),
        (None, _LIVE_HEAD, True),
    ],
)
def test_superseded_head_refusal_reads_only_a_real_head(
    run_head: object, live_head: object, refused: bool
) -> None:
    """A head is exactly 40 lowercase hexadecimal characters; nothing else counts."""
    refusal = superseded_head_refusal({"head_sha": run_head}, live_head)

    assert (refusal is not None) is refused
