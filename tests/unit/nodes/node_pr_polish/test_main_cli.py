# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""CLI tests for node_pr_polish live execution."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from omnimarket.models.model_github_gateway_io import (
    EnumGithubGatewayOperation,
    ModelGithubGatewayRequest,
    ModelMergedPrResult,
)
from omnimarket.nodes.node_pr_polish import workflow_runner
from omnimarket.nodes.node_pr_polish.__main__ import main as pr_polish_main

_REPO_ROOT = Path(__file__).resolve().parents[4]


class _FakeGateway:
    """Stands in for the GitHub gateway read client (OMN-27153)."""

    def __init__(self, head_ref: str, head_sha: str = "d" * 40) -> None:
        self._head_ref = head_ref
        self._head_sha = head_sha

    def read(self, request: ModelGithubGatewayRequest) -> ModelMergedPrResult:
        assert request.operation is EnumGithubGatewayOperation.MERGED_PR
        assert request.pr_number == 42
        return ModelMergedPrResult(
            repo=request.repo,
            pr_number=42,
            state="OPEN",
            merged=False,
            head_sha=self._head_sha,
            head_ref=self._head_ref,
            base_ref="main",
        )


def _run_cli(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    env: dict[str, str],
    argv: list[str],
    head_ref: str,
) -> subprocess.CompletedProcess[str]:
    """Run the CLI in process so the gateway client can be substituted."""
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(
        workflow_runner, "_default_gateway_client", lambda: _FakeGateway(head_ref)
    )
    monkeypatch.setattr(sys, "argv", ["node_pr_polish", *argv])
    returncode = 0
    try:
        pr_polish_main()
    except SystemExit as exc:
        returncode = int(exc.code or 0)
    captured = capsys.readouterr()
    return subprocess.CompletedProcess(argv, returncode, captured.out, captured.err)


def _write_executable(path: Path, content: str) -> None:
    path.write_text(content)
    path.chmod(0o755)


@pytest.mark.unit
def test_live_cli_compiles_repair_worker_and_writes_result_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    run_dir = tmp_path / "state" / "pr-polish" / "run-1"

    _write_executable(
        fake_bin / "gh",
        """#!/usr/bin/env bash
if [[ "$1" == "pr" && "$2" == "view" ]]; then
  if [[ "$7" == "id" ]]; then
    printf '{"id":"PR_node_123"}'
    exit 0
  fi
  exit 0
fi
if [[ "$1" == "api" && "$2" == "graphql" ]]; then
  if echo "$*" | grep -q 'enablePullRequestAutoMerge'; then
    printf '%s\\n' "$*" > "${ONEX_STATE_DIR}/gh-graphql-argv.txt"
    exit 0
  fi
  printf '{"data":{"repository":{"pullRequest":{"reviewThreads":{"pageInfo":{"hasNextPage":false,"endCursor":null},"nodes":[]}}}}}'
  exit 0
fi
echo "unexpected gh invocation: $*" >&2
exit 1
""",
    )
    _write_executable(
        fake_bin / "git",
        f"""#!/usr/bin/env bash
if [[ "$1" == "worktree" && "$2" == "list" ]]; then
  printf 'worktree {worktree}\\nbranch refs/heads/feature/test-pr\\n\\n'
  exit 0
fi
if [[ "$1" == "-C" && "$3" == "rev-parse" ]]; then
  if [[ "$4" == "--abbrev-ref" ]]; then
    printf 'feature/test-pr\\n'
    exit 0
  fi
  printf 'deadbeefdeadbeefdeadbeefdeadbeefdeadbeef\\n'
  exit 0
fi
if [[ "$1" == "-C" && "$3" == "diff" ]]; then
  exit 0
fi
if [[ "$1" == "-C" && "$3" == "checkout" ]]; then
  exit 0
fi
if [[ "$1" == "-C" && "$3" == "push" ]]; then
  printf '%s\\n' "$*" > "${{ONEX_STATE_DIR}}/git-push-argv.txt"
  exit 0
fi
echo "unexpected git invocation: $*" >&2
exit 1
""",
    )
    _write_executable(
        fake_bin / "uv",
        """#!/usr/bin/env bash
if [[ "$1" == "run" && "$2" == "pre-commit" ]]; then
  printf '%s\\n' "$*" > "${ONEX_STATE_DIR}/pre-commit-argv.txt"
  exit 0
fi
echo "unexpected uv invocation: $*" >&2
exit 1
""",
    )
    _write_executable(
        fake_bin / "pre-commit",
        """#!/usr/bin/env bash
if [[ "$1" == "install" ]]; then
  exit 0
fi
echo "unexpected pre-commit invocation: $*" >&2
exit 1
""",
    )
    env = {
        **os.environ,
        "ONEX_STATE_DIR": str(tmp_path / "state"),
        "ONEX_PR_POLISH_DISABLE_DELEGATION_PUBLISH": "1",
        "ONEX_LANE_CHAIN_TENANT_IDS": "tenant-of-the-lane",
        "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
    }

    completed = _run_cli(
        monkeypatch,
        capsys,
        env,
        [
            "--repo",
            "OmniNode-ai/omnimarket",
            "--pr-number",
            "42",
            "--run-dir",
            str(run_dir),
            "--required-clean-runs",
            "2",
            "--max-iterations",
            "3",
        ],
        "feature/test-pr",
    )

    # Publishing is switched off, so no repair request has an answer (OMN-28278).
    assert completed.returncode == 1, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["final_phase"] == "failed"

    result_path = run_dir / "result.json"
    assert result_path.exists()
    result = json.loads(result_path.read_text())
    assert result["final_state"] == "FAILED"
    assert "ONEX_PR_POLISH_DISABLE_DELEGATION_PUBLISH" in result["error_message"]
    assert result["repo"] == "OmniNode-ai/omnimarket"
    assert result["pr_number"] == 42
    assert result["worktree_path"] is None
    assert result["push_status"] == "not_delegated"
    assert result["auto_merge_status"] == "not_delegated"
    assert result["completed_event"]["repair_worker_payloads_prepared"] == 1
    assert result["completed_event"]["repair_workers_dispatched"] == 0
    assert result["completed_event"]["delegation_publish_status"] == "skipped_disabled"
    assert Path(result["completed_event"]["dispatch_worker_spec_path"]).exists()
    assert result["phase_results"] == [
        {"phase": "resolve_conflicts", "status": "repair_request_failed"},
        {"phase": "fix_ci", "status": "repair_request_failed"},
        {"phase": "address_comments", "status": "repair_request_failed"},
        {
            "phase": "local_review",
            "status": "repair_request_failed",
            "detail": "Repair worker owns worktree creation, local checks, push, and evidence.",
        },
    ]
    assert not (tmp_path / "state" / "claude-argv.txt").exists()
    assert not (tmp_path / "state" / "pre-commit-argv.txt").exists()
    assert not (tmp_path / "state" / "git-push-argv.txt").exists()
    assert not (tmp_path / "state" / "gh-graphql-argv.txt").exists()


@pytest.mark.unit
def test_live_cli_no_push_skips_finalize_side_effects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    run_dir = tmp_path / "state" / "pr-polish" / "run-2"

    _write_executable(
        fake_bin / "gh",
        """#!/usr/bin/env bash
if [[ "$1" == "pr" && "$2" == "view" ]]; then
  exit 0
fi
if [[ "$1" == "api" && "$2" == "graphql" ]]; then
  printf '{"data":{"repository":{"pullRequest":{"reviewThreads":{"pageInfo":{"hasNextPage":false,"endCursor":null},"nodes":[]}}}}}'
  exit 0
fi
echo "unexpected gh invocation: $*" >&2
exit 1
""",
    )
    _write_executable(
        fake_bin / "git",
        f"""#!/usr/bin/env bash
if [[ "$1" == "worktree" && "$2" == "list" ]]; then
  printf 'worktree {worktree}\\nbranch refs/heads/feature/no-push\\n\\n'
  exit 0
fi
if [[ "$1" == "-C" && "$3" == "rev-parse" ]]; then
  printf 'feature/no-push\\n'
  exit 0
fi
if [[ "$1" == "-C" && "$3" == "diff" ]]; then
  exit 0
fi
if [[ "$1" == "-C" && "$3" == "checkout" ]]; then
  exit 0
fi
echo "unexpected git invocation: $*" >&2
exit 1
""",
    )
    _write_executable(
        fake_bin / "pre-commit",
        """#!/usr/bin/env bash
if [[ "$1" == "install" ]]; then
  exit 0
fi
echo "unexpected pre-commit invocation: $*" >&2
exit 1
""",
    )
    env = {
        **os.environ,
        "ONEX_STATE_DIR": str(tmp_path / "state"),
        "ONEX_PR_POLISH_DISABLE_DELEGATION_PUBLISH": "1",
        "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
    }

    completed = _run_cli(
        monkeypatch,
        capsys,
        env,
        [
            "--repo",
            "OmniNode-ai/omnimarket",
            "--pr-number",
            "42",
            "--run-dir",
            str(run_dir),
            "--no-push",
            "--no-automerge",
        ],
        "feature/no-push",
    )

    assert completed.returncode == 0, completed.stderr
    result = json.loads((run_dir / "result.json").read_text())
    assert result["push_status"] == "deferred_to_repair_worker"
    assert result["auto_merge_status"] == "deferred_to_repair_worker"
    assert result["completed_event"]["repair_worker_payloads_prepared"] == 0
    assert {
        "phase": "local_review",
        "status": "dispatch_spec_compiled_no_push",
        "detail": "Repair worker owns worktree creation, local checks, push, and evidence.",
    } in result["phase_results"]
    assert not (tmp_path / "state" / "claude-argv-no-push.txt").exists()


@pytest.mark.unit
def test_live_cli_fails_loud_when_local_review_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    run_dir = tmp_path / "state" / "pr-polish" / "run-3"

    _write_executable(
        fake_bin / "gh",
        """#!/usr/bin/env bash
if [[ "$1" == "pr" && "$2" == "view" ]]; then
  exit 0
fi
if [[ "$1" == "api" && "$2" == "graphql" ]]; then
  printf '{"data":{"repository":{"pullRequest":{"reviewThreads":{"pageInfo":{"hasNextPage":false,"endCursor":null},"nodes":[]}}}}}'
  exit 0
fi
echo "unexpected gh invocation: $*" >&2
exit 1
""",
    )
    _write_executable(
        fake_bin / "git",
        f"""#!/usr/bin/env bash
if [[ "$1" == "worktree" && "$2" == "list" ]]; then
  printf 'worktree {worktree}\\nbranch refs/heads/feature/failing-local-review\\n\\n'
  exit 0
fi
if [[ "$1" == "-C" && "$3" == "rev-parse" ]]; then
  printf 'feature/failing-local-review\\n'
  exit 0
fi
if [[ "$1" == "-C" && "$3" == "diff" ]]; then
  exit 0
fi
echo "unexpected git invocation: $*" >&2
exit 1
""",
    )
    _write_executable(
        fake_bin / "uv",
        """#!/usr/bin/env bash
if [[ "$1" == "run" && "$2" == "pre-commit" ]]; then
  echo "pre-commit failed on real local review" >&2
  exit 2
fi
echo "unexpected uv invocation: $*" >&2
exit 1
""",
    )
    _write_executable(
        fake_bin / "pre-commit",
        """#!/usr/bin/env bash
if [[ "$1" == "install" ]]; then
  exit 0
fi
echo "unexpected pre-commit invocation: $*" >&2
exit 1
""",
    )
    env = {
        **os.environ,
        "ONEX_STATE_DIR": str(tmp_path / "state"),
        "ONEX_PR_POLISH_DISABLE_DELEGATION_PUBLISH": "1",
        "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
    }

    completed = _run_cli(
        monkeypatch,
        capsys,
        env,
        [
            "--repo",
            "OmniNode-ai/omnimarket",
            "--pr-number",
            "42",
            "--run-dir",
            str(run_dir),
            "--worktree-path",
            str(worktree),
        ],
        "feature/failing-local-review",
    )

    assert completed.returncode == 1
    payload = json.loads(completed.stdout)
    assert payload["final_phase"] == "failed"

    result = json.loads((run_dir / "result.json").read_text())
    assert result["final_state"] == "FAILED"
    # The failure still surfaces loudly: the error message names the failing
    # pre-commit command + exit code, and the structured signal carries the
    # raw pre-commit output for a downstream classifier (OMN-13587).
    assert "pre-commit run --all-files failed with exit 2" in result["error_message"]
    precommit_failure = result["precommit_failure"]
    assert precommit_failure["exit_code"] == 2
    assert precommit_failure["command"] == "uv run pre-commit run --all-files"
    assert "pre-commit failed on real local review" in precommit_failure["output_tail"]
    # The completed event mirrors the structured signal on the failure path.
    assert payload["precommit_failure"]["exit_code"] == 2
    assert result.get("push_status") != "pushed"
