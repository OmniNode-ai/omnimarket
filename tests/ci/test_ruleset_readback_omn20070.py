# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-20070 AC5 and AC6 cover the scratch-PR outcomes and ruleset source.

The hosted verifier reads live with the job's token. Lab work units ask the
source-control gateway for the recording at their commit. Guarded shells
without a work-unit commit use the gateway's dev copy. Jobs without credentials
use the checked-out recording. All paths run the same assertions.

Each pure evaluator below is also fed a planted payload that must violate it, so
a green live read is never the only evidence that the check can fail.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.scm.handler_gateway_read_client import (
    GatewayReadError,
    HandlerGatewayReadClient,
    read_over_bus,
)
from omnimarket.models.model_github_gateway_io import (
    EnumGithubGatewayOperation,
    ModelGithubGatewayRequest,
    ModelRepoFileResult,
)
from omnimarket.nodes.node_dod_verify.handlers.handler_dod_evidence_github_effect import (
    HandlerDodEvidenceGithubEffect,
    _gh_json,
)

pytestmark = pytest.mark.unit

REPO = "OmniNode-ai/omnimarket"
BRANCH = "dev"
EVIDENCE_CONTEXT = "repo-evidence / dod-verify"
GITHUB_ACTIONS_APP_ID = 15368
GH_TIMEOUT_S = 60

SNAPSHOT_FILE = "tests/ci/fixtures/omn20070_ruleset_readback.json"
SNAPSHOT_PATH = Path(__file__).resolve().parents[2] / SNAPSHOT_FILE
Reader = Callable[[str], Any]
# What `gh` says when it holds no credential (an Actions job without GH_TOKEN, a
# host never logged in, or no `gh` on PATH).
UNAUTHENTICATED_MARKERS = ("GH_TOKEN", "gh auth login", "No such file")
PILOT_EVIDENCE_PATH = (
    Path(__file__).resolve().parent / "fixtures" / "omn20072_s5_pilot_evidence.json"
)

# Recorded S5 observations (OMN-20072 pilot record, read back from GitHub).
REAL_FIX_CHECK_RUN = 110981993271  # scratch omnimarket#3257, bound test merges green
ALWAYS_PASS_CHECK_RUNS = (
    110982013438,  # scratch omnimarket#3258, bound test also passes at the base
    111536237889,  # omnimarket#3388, case C18
)
WORKFLOW_EDIT_SUITE = (
    100822311744  # omnimarket#3381: caller edited to evidence-source occ
)
TOKEN_STATUS_RULE_SUITE = 4404187383  # case C16, refused by ruleset 24462257


def _recorded(recording: dict[str, Any], path: str) -> Any:
    if path not in recording:
        pytest.fail(f"no recorded payload for {path} in {SNAPSHOT_PATH.name}")
    return recording[path]


def _read(path: str) -> Any:
    """Keep the live read authoritative, including empty payloads."""
    data, detail = _gh_json(["gh", "api", path], GH_TIMEOUT_S)
    if data is not None:
        return data
    # A local shell can inherit the guard shim without the lab runner's tags.
    refused = os.environ.get("GITHUB_ACTIONS") != "true" and (
        detail.startswith(f"REFUSED (OMN-19856): gh api GET {path} is a PR-state read;")
        or re.match(r"REFUSED lane=\S+ raw GitHub read budget=0\.", detail)
    )
    if not refused and not any(marker in detail for marker in UNAUTHENTICATED_MARKERS):
        pytest.fail(f"GitHub read of {path} failed: {detail}")
    return _recorded(json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8")), path)


def _outcome_reader() -> Reader:
    """Use the SCM node's repo_file operation for a guarded lab run."""
    head = os.environ.get("LAB_WORK_SHA")
    if os.environ.get("GITHUB_ACTIONS") == "true" or not (
        head or os.environ.get("ONEX_LANE_GUARD") or os.environ.get("ONEX_REMOTE_LANE")
    ):
        return _read
    handler = HandlerDodEvidenceGithubEffect(
        gateway=HandlerGatewayReadClient(route=read_over_bus)
    )
    result = handler.gateway_repo_file(
        REPO, head or "", SNAPSHOT_FILE, branch=None if head else BRANCH
    )
    if isinstance(result, str):
        pytest.fail(f"SCM read of {SNAPSHOT_FILE} failed: {result}")
    assert (result.repo, result.head_sha, result.file_path) == (
        REPO,
        head or BRANCH,
        SNAPSHOT_FILE,
    )
    assert result.text is not None, f"SCM did not find {SNAPSHOT_FILE}"
    recording = json.loads(result.text)
    assert isinstance(recording, dict)
    return partial(_recorded, recording)


@pytest.fixture(scope="module")
def read_payload() -> Reader:
    """Share one SCM response across all four scratch outcomes."""
    return _outcome_reader()


def _dev_rules(read: Reader) -> list[dict[str, Any]]:
    rules = read(f"repos/{REPO}/rules/branches/{BRANCH}")
    assert isinstance(rules, list)
    return rules


def _check_run(read: Reader, check_run_id: int) -> dict[str, Any]:
    run = read(f"repos/{REPO}/check-runs/{check_run_id}")
    assert isinstance(run, dict)
    return run


def evidence_source_violations(rules: list[dict[str, Any]]) -> list[str]:
    """The ruleset requires the repo-evidence context from GitHub Actions only."""
    entries = [
        check
        for rule in rules
        if rule.get("type") == "required_status_checks"
        for check in rule.get("parameters", {}).get("required_status_checks", [])
        if check.get("context") == EVIDENCE_CONTEXT
    ]
    if not entries:
        return [f"no active rule on {BRANCH} requires {EVIDENCE_CONTEXT!r}"]
    return [
        f"{EVIDENCE_CONTEXT!r} is required with integration_id "
        f"{entry.get('integration_id')!r}, not GitHub Actions "
        f"({GITHUB_ACTIONS_APP_ID})"
        for entry in entries
        if entry.get("integration_id") != GITHUB_ACTIONS_APP_ID
    ]


# ---------------------------------------------------------------------------
# OMN-20070 AC5: the four scratch-PR outcomes, read back from the recorded
# check runs, each by the required context's own run and app.
# ---------------------------------------------------------------------------


def _is_required_context_run(run: dict[str, Any]) -> bool:
    return (
        run.get("name") == EVIDENCE_CONTEXT
        and run.get("app", {}).get("id") == GITHUB_ACTIONS_APP_ID
        and run.get("status") == "completed"
    )


def test_scratch_outcomes_real_fix_is_green(read_payload: Reader) -> None:
    run = _check_run(read_payload, REAL_FIX_CHECK_RUN)
    assert _is_required_context_run(run)
    assert run["conclusion"] == "success"


@pytest.mark.parametrize("check_run_id", ALWAYS_PASS_CHECK_RUNS)
def test_scratch_outcomes_always_pass_is_refused_by_the_required_context(
    read_payload: Reader,
    check_run_id: int,
) -> None:
    run = _check_run(read_payload, check_run_id)
    assert _is_required_context_run(run)
    assert run["conclusion"] == "failure"


def test_scratch_outcomes_workflow_edit_does_not_change_the_definition(
    read_payload: Reader,
) -> None:
    """The edited caller said evidence-source occ, which skips dod-verify.

    omnimarket#3381 edited ``evidence-source: caller`` to ``occ`` in the caller.
    Had the edited definition run, ``repo-evidence / dod-verify`` would be
    skipped and ``repo-evidence / verify`` would run. This scratch run predates
    the move to ``pull_request``. The base-branch definition ran, so dod-verify
    executed and verify was skipped.
    """
    suite = read_payload(f"repos/{REPO}/check-suites/{WORKFLOW_EDIT_SUITE}/check-runs")
    assert isinstance(suite, dict)
    by_name = {run["name"]: run for run in suite["check_runs"]}
    assert by_name[EVIDENCE_CONTEXT]["conclusion"] != "skipped"
    assert by_name["repo-evidence / verify"]["conclusion"] == "skipped"
    details_url = by_name[EVIDENCE_CONTEXT]["details_url"]
    workflow_run_id = int(details_url.split("/runs/")[1].split("/")[0])
    workflow_run = read_payload(f"repos/{REPO}/actions/runs/{workflow_run_id}")
    assert workflow_run["event"] == "pull_request_target"
    assert workflow_run["path"] == ".github/workflows/call-repo-evidence-gate.yml"


def test_scratch_outcomes_token_status_is_refused_by_the_ruleset_source(
    read_payload: Reader,
) -> None:
    """A status of the same name from a token is not accepted.

    The ruleset names GitHub Actions as the only source for the context, which
    is why GitHub reports a user-token status as "not set by the expected
    GitHub app". The refusal itself is recorded as case C16 (rule suite
    4404187383); the rule suite endpoint needs repository admin, so the
    recorded observation is read from the pilot evidence and the mechanism
    from the ruleset.
    """
    assert evidence_source_violations(_dev_rules(read_payload)) == []
    cases = json.loads(PILOT_EVIDENCE_PATH.read_text(encoding="utf-8"))["cases"]["rows"]
    c16 = next(row for row in cases if row["case"] == "C16")
    assert str(TOKEN_STATUS_RULE_SUITE) in c16["note"]
    assert "422" in c16["note"]


def test_scratch_outcomes_planted_runs_violate() -> None:
    assert not _is_required_context_run(
        {
            "name": "CI Summary",
            "app": {"id": GITHUB_ACTIONS_APP_ID},
            "status": "completed",
        }
    )
    assert not _is_required_context_run(
        {"name": EVIDENCE_CONTEXT, "app": {"id": 1}, "status": "completed"}
    )
    assert not _is_required_context_run(
        {
            "name": EVIDENCE_CONTEXT,
            "app": {"id": GITHUB_ACTIONS_APP_ID},
            "status": "queued",
        }
    )


GUARD_REFUSALS = (
    "REFUSED (OMN-19856): gh api GET {path} is a PR-state read; GitHub is for mutations",
    "REFUSED lane=example raw GitHub read budget=0. Use the gateway.",
)


@pytest.mark.parametrize("detail", GUARD_REFUSALS)
def test_guard_refusal_replays_recorded_payloads(
    monkeypatch: pytest.MonkeyPatch, detail: str
) -> None:
    def refused(argv: list[str], timeout: int) -> tuple[None, str]:
        return None, detail.format(path=argv[-1])

    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setattr(sys.modules[__name__], "_gh_json", refused)
    recording = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
    for path, expected in recording.items():
        assert _read(path) == expected


@pytest.mark.parametrize("detail", GUARD_REFUSALS)
def test_guard_refusal_hosted_refusal_stays_red(
    monkeypatch: pytest.MonkeyPatch, detail: str
) -> None:
    def refused(argv: list[str], timeout: int) -> tuple[None, str]:
        return None, detail.format(path=argv[-1])

    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setattr(sys.modules[__name__], "_gh_json", refused)
    with pytest.raises(pytest.fail.Exception, match="GitHub read of"):
        _read(f"repos/{REPO}/rules/branches/{BRANCH}")


@pytest.mark.parametrize(
    "detail",
    [
        "gh: Bad credentials (HTTP 401)",
        "gh: Not Found (HTTP 404)",
        "timed out after 60 seconds",
        "REFUSED (OMN-19856): gh api GET another/path is a PR-state read;",
        "REFUSED (OMN-19856): unrelated read",
        "REFUSED lane=example: the per-lane read allowance is unreadable",
    ],
)
def test_guard_refusal_other_failures_stay_red(
    monkeypatch: pytest.MonkeyPatch, detail: str
) -> None:
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setattr(sys.modules[__name__], "_gh_json", lambda *_: (None, detail))
    with pytest.raises(pytest.fail.Exception, match="GitHub read of"):
        _read(f"repos/{REPO}/rules/branches/{BRANCH}")


def test_guard_refusal_lab_rejects_the_wrong_ruleset_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("ONEX_LANE_GUARD", raising=False)
    monkeypatch.delenv("ONEX_REMOTE_LANE", raising=False)
    head = "a" * 40
    monkeypatch.setenv("LAB_WORK_SHA", head)
    recording = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
    rules = recording[f"repos/{REPO}/rules/branches/{BRANCH}"]
    assert evidence_source_violations(rules) == []
    rules[0]["parameters"]["required_status_checks"][0]["integration_id"] = 1

    def gateway(request: ModelGithubGatewayRequest) -> ModelRepoFileResult:
        assert request.operation is EnumGithubGatewayOperation.REPO_FILE
        assert (request.repo, request.head_sha, request.file_path) == (
            REPO,
            head,
            SNAPSHOT_FILE,
        )
        return ModelRepoFileResult(
            repo=REPO,
            head_sha=head,
            file_path=SNAPSHOT_FILE,
            found=True,
            text=json.dumps(recording),
        )

    monkeypatch.setattr(sys.modules[__name__], "read_over_bus", gateway)
    monkeypatch.setattr(
        sys.modules[__name__],
        "_gh_json",
        lambda *_: pytest.fail("unexpected live read"),
    )
    read = _outcome_reader()
    assert _check_run(read, REAL_FIX_CHECK_RUN)["conclusion"] == "success"
    violations = evidence_source_violations(_dev_rules(read))
    assert len(violations) == 1
    assert "integration_id 1," in violations[0]
    with pytest.raises(pytest.fail.Exception, match="no recorded payload"):
        read(f"repos/{REPO}/check-runs/0")


def test_guard_refusal_gateway_failure_stays_red(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("LAB_WORK_SHA", raising=False)
    monkeypatch.setenv("ONEX_REMOTE_LANE", "test")

    def unavailable(request: ModelGithubGatewayRequest) -> ModelRepoFileResult:
        raise GatewayReadError("gateway timeout")

    monkeypatch.setattr(sys.modules[__name__], "read_over_bus", unavailable)
    with pytest.raises(pytest.fail.Exception, match="gateway timeout"):
        _outcome_reader()


def test_guard_refusal_hosted_keeps_the_live_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("ONEX_LANE_GUARD", "test")
    monkeypatch.setenv("LAB_WORK_SHA", "b" * 40)
    monkeypatch.setattr(sys.modules[__name__], "_gh_json", lambda *_: ([], ""))
    assert evidence_source_violations(_dev_rules(_outcome_reader())) == [
        f"no active rule on {BRANCH} requires {EVIDENCE_CONTEXT!r}"
    ]
