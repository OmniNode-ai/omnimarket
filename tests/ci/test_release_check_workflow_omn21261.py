# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-21261 Amendment 2026-12-19c: the release check's shape, read from the workflow file.

The AWS role that reads the test customer's key trusts exactly one OIDC subject
(repo:OmniNode-ai/omnimarket:ref:refs/heads/main) and one job_workflow_ref
(.../release-check.yml@refs/heads/main). Each test below names the way the file can
drift so that the role refuses it, or so that the key leaks, and fails on that drift.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "release-check.yml"
SECRET_ID = "omninode/dev/e2e-chain-gateway-api-key"


def _load() -> dict[Any, Any]:
    # PyYAML reads the bare key `on` as True; normalise it back.
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    if True in data:
        data["on"] = data.pop(True)
    return data


def _steps() -> list[dict[str, Any]]:
    return [s for job in _load()["jobs"].values() for s in job.get("steps", [])]


def test_the_file_has_the_one_name_the_role_trusts() -> None:
    assert WORKFLOW.is_file(), (
        "the role trusts only .github/workflows/release-check.yml"
    )


def test_it_runs_only_when_dispatched_never_on_a_pull_request_or_push() -> None:
    # A pull_request run has the subject refs/pull/..., which the role refuses, so a
    # pull_request trigger would turn every matching PR red for a reason no PR can fix.
    assert set(_load()["on"]) == {"workflow_dispatch"}


def test_every_job_runs_on_a_github_hosted_runner() -> None:
    for name, job in _load()["jobs"].items():
        assert job["runs-on"] == "ubuntu-latest", name


def test_no_job_names_an_environment_which_would_change_the_oidc_subject() -> None:
    # With `environment:` GitHub sends sub=repo:...:environment:<name>, not ref:refs/heads/main.
    for name, job in _load()["jobs"].items():
        assert "environment" not in job, name


def test_permissions_are_the_oidc_token_and_read_only_contents() -> None:
    assert _load()["permissions"] == {"contents": "read"}
    jobs = _load()["jobs"]
    assert jobs["release-check"]["permissions"] == {
        "id-token": "write",
        "contents": "read",
    }


def test_w1_only_the_job_that_signs_in_to_aws_can_mint_the_oidc_token() -> None:
    # The hook journey runs the candidate's own tests; with id-token: write a test
    # could assume the role and read the key (#9147 review).
    for name, job in _load()["jobs"].items():
        signs_in = any(
            str(s.get("uses", "")).startswith("aws-actions/configure-aws-credentials@")
            for s in job.get("steps", [])
        )
        assert ("id-token" in job.get("permissions", {})) == signs_in, name


def test_w2_the_candidate_never_runs_with_the_aws_session() -> None:
    steps = _load()["jobs"]["release-check"]["steps"]
    sign_in = next(
        i
        for i, s in enumerate(steps)
        if str(s.get("uses", "")).startswith("aws-actions/")
    )
    runs_candidate = [
        s
        for s in steps[sign_in + 1 :]
        if "$RUNNER_TEMP/onex/bin/" in str(s.get("run", ""))
    ]
    assert len(runs_candidate) == 2
    for step in runs_candidate:
        first = [ln.strip() for ln in step["run"].splitlines() if ln.strip()][1]
        assert (
            first == "unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN"
        ), step["name"]


def test_w4_the_candidates_gateway_must_be_this_workflows_own() -> None:
    steps = _load()["jobs"]["release-check"]["steps"]
    trusted = [s for s in steps if s.get("with", {}).get("path") == "trusted"]
    assert len(trusted) == 1
    assert trusted[0]["with"]["ref"] == "${{ github.sha }}"
    assert trusted[0]["with"]["persist-credentials"] is False
    (gateway,) = [s for s in steps if "DEV_GATEWAY=" in str(s.get("run", ""))]
    assert '[ "$gateway" = "$trusted" ]' in gateway["run"]
    assert steps.index(trusted[0]) < steps.index(gateway)


def test_the_aws_step_is_sha_pinned_and_assumes_the_role_from_the_repository_variable() -> (
    None
):
    aws = [
        s
        for s in _steps()
        if str(s.get("uses", "")).startswith("aws-actions/configure-aws-credentials@")
    ]
    assert len(aws) == 1
    assert re.fullmatch(
        r"aws-actions/configure-aws-credentials@[0-9a-f]{40}", aws[0]["uses"]
    )
    assert aws[0]["with"]["role-to-assume"] == "${{ vars.RELEASE_CHECK_ROLE_ARN }}"
    assert aws[0]["with"]["aws-region"] == "us-east-1"


def test_nothing_is_read_from_github_secrets() -> None:
    assert "secrets." not in WORKFLOW.read_text(encoding="utf-8")


def _read_step() -> dict[str, Any]:
    steps = [s for s in _steps() if SECRET_ID in str(s.get("run", ""))]
    assert len(steps) == 1, "exactly one step reads the test customer's key"
    return steps[0]


def test_the_key_is_masked_before_anything_else_uses_it() -> None:
    lines = [ln.strip() for ln in _read_step()["run"].splitlines() if ln.strip()]
    read = next(i for i, ln in enumerate(lines) if "get-secret-value" in ln)
    mask = next(i for i, ln in enumerate(lines) if "::add-mask::" in ln)
    assert mask == read + 1, "the line after the read masks the value"


def test_the_key_goes_to_a_private_file_never_to_the_job_environment_or_outputs() -> (
    None
):
    run = _read_step()["run"]
    assert "umask 077" in run
    assert "GITHUB_ENV" not in run
    assert "GITHUB_OUTPUT" not in run


def test_w5_a_missing_or_multi_line_secret_is_refused() -> None:
    run = _read_step()["run"]
    assert '[ "$key" != "None" ]' in run
    assert "*$'\\n'*" in run


def test_cloud_requests_use_the_key_file_and_the_candidates_own_dev_gateway() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    delegate = [s for s in _steps() if "cloud delegate" in str(s.get("run", ""))]
    assert delegate, "the check sends at least one onex cloud delegate request"
    for step in delegate:
        assert "--api-key-file" in step["run"]
        assert "--base-url" in step["run"]
    # JG-24: no deployment address is typed into a shipped repository; the gateway is
    # read from the installed candidate's environments table.
    assert "dev.api.omninode.ai" not in text
    assert "onex_environments.yaml" in text


@pytest.mark.parametrize("word", ["OPENROUTER", "ANTHROPIC"])
def test_no_provider_key_is_named(word: str) -> None:
    assert word not in WORKFLOW.read_text(encoding="utf-8").upper()


def _journey_step() -> dict[str, Any]:
    steps = [
        s for s in _steps() if "test_combined_hook_journey.py" in str(s.get("run", ""))
    ]
    assert len(steps) == 1, "one step runs the hook journey"
    return steps[0]


def test_the_hook_journey_runs_with_the_customer_bundle_and_may_not_skip() -> None:
    # Without both switches the journey skips, and a skip reads as a pass
    # (Release Proof on omnimarket#8227: 2 passed, 88 skipped).
    env = _journey_step()["env"]
    assert env["ONEX_E2E_REQUIRE_COMPLETE"] == "1"
    assert env["ONEX_COMBINED_HOOK_SOURCE"]


def test_the_bundle_is_the_omninode_claude_version_the_candidate_pins() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "omninode-claude" in text
    assert "packages/omninode-onex/pyproject.toml" in text
    # a typed bundle version would go stale on the next omninode-claude release
    assert not re.search(r"--branch\s+v\d", text)


def test_no_step_installs_or_runs_a_real_claude() -> None:
    # Amendment 2026-12-19b (Jonah): no Claude credential and no claude process in CI.
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "claude-code" not in text
    assert "test_prompt_hook_lifecycle.py" not in text


# AC10: the key is never in a log. GitHub masks it, but masking is a promise of the
# runner, not a reading; this job reads the finished logs back and fails on a key.
KEY_PREFIX = "onxk" + "_"  # built here too, so this file never holds the prefix whole


def _log_job() -> dict[str, Any]:
    jobs = [
        j
        for j in _load()["jobs"].values()
        if "logs" in json_dumps(j) and "actions" in j.get("permissions", {})
    ]
    assert len(jobs) == 1, "one job reads the finished logs back"
    return jobs[0]


def json_dumps(value: Any) -> str:
    import json

    return json.dumps(value, default=str)


def test_the_log_check_runs_after_both_jobs_even_when_they_fail() -> None:
    job = _log_job()
    assert set(job["needs"]) == {"release-check", "hook-journey"}
    assert str(job["if"]).replace(" ", "") == "${{always()}}"


def test_the_log_check_can_read_logs_and_nothing_else() -> None:
    # No id-token: the job that reads logs can never assume the role that reads the key.
    assert _log_job()["permissions"] == {"actions": "read"}


def test_the_log_check_proves_it_can_see_a_key_before_it_trusts_a_clean_read() -> None:
    # A zero is not a finding until a planted key is found by the same search (AC10).
    text = json_dumps(_log_job())
    assert "positive control" in text.lower()
    assert "/actions/runs/" in text
    assert "/logs" in text


def test_the_workflow_file_never_holds_the_key_prefix_whole() -> None:
    # The file's own text is echoed into the logs; a literal prefix there would make
    # the log check find itself (or tempt an allow-list that hides a real key).
    assert KEY_PREFIX not in WORKFLOW.read_text(encoding="utf-8")


def test_the_files_the_check_keeps_are_searched_for_the_key_before_upload() -> None:
    steps = _load()["jobs"]["release-check"]["steps"]
    names = [s.get("name", "") for s in steps]
    scan = next(
        i
        for i, s in enumerate(steps)
        if "key" in s.get("name", "").lower() and "kept" in s.get("name", "").lower()
    )
    upload = names.index("Keep the proof")
    assert scan < upload


def test_w3_the_kept_files_are_searched_for_the_exact_key_before_its_file_is_removed() -> (
    None
):
    steps = _load()["jobs"]["release-check"]["steps"]
    names = [s.get("name", "") for s in steps]
    scan = names.index("Search the kept files for the key")
    assert scan < names.index("Remove the key file")
    assert '"$RUNNER_TEMP/test-customer.key"' in steps[scan]["run"]
    assert "key in p.read_text" in steps[scan]["run"]


def _parity_step() -> dict[str, Any]:
    (step,) = [s for s in _steps() if "(AC9)" in str(s.get("name"))]
    return step


def test_ac9_runs_the_parity_judge_as_the_test_customer_on_the_dev_gateway() -> None:
    run = _parity_step()["run"]
    assert "candidate/tests/ci/release_check_hook_parity.py" in run
    assert '--key-file "$RUNNER_TEMP/test-customer.key"' in run
    assert '--base-url "$DEV_GATEWAY"' in run
    assert '--out "$RUNNER_TEMP/proof/ac9"' in run


def test_ac9_runs_while_the_key_file_exists_and_before_the_kept_files_are_searched() -> (
    None
):
    names = [str(s.get("name")) for s in _load()["jobs"]["release-check"]["steps"]]
    at = next(i for i, n in enumerate(names) if "(AC9)" in n)
    assert (
        at
        < names.index("Search the kept files for the key")
        < names.index("Remove the key file")
    )
    assert "if" not in _parity_step(), (
        "AC9 must fail the job, never be skipped by a condition"
    )
