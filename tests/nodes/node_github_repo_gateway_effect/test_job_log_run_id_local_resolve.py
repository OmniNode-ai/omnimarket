# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27139: a job-log read of a run id resolves from the lane's watcher state, before any GitHub read.

Lanes passed ``ci.red_facts[2]`` (a workflow RUN id, shared by ``CI Summary`` and every
``Tests (Split n/20)``) as ``--job-id``. Each such read spent a shared miss-fill and never reached the
run-id 404 fallback once the pool was spent. The read now matches the id against the red_facts run ids of
the local watcher state first: one red job reads that job, several refuse naming them, and neither spends a
fill or makes a GitHub request for the run id.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner
from pydantic import SecretStr

from omnimarket.handlers.github_app_installation_token import (
    EnumGithubIdentity,
    GithubCredential,
)
from omnimarket.handlers.scm.scm_cli import scm_group
from omnimarket.nodes.node_github_repo_gateway_effect.handlers import (
    handler_github_repo_gateway as gateway,
)
from tests.nodes.node_github_repo_gateway_effect.recorded_transport import (
    BytesExchange,
    RecordedGatewayTransport,
    get,
)

pytestmark = pytest.mark.unit
REPO = "OmniNode-ai/omnimarket"
RUN_ID = 46802802764
SUMMARY_JOB = 143193250694
SPLIT_JOB = 143193250695
LOG = b"setup\n##[error]Process completed with exit code 1.\n"
HEAD = "a" * 40


def _path(job: int) -> str:
    return f"/repos/{REPO}/actions/jobs/{job}/logs"


def _state(tmp_path: Path, red: dict[str, int]) -> Path:
    """One open pull request whose red jobs all belong to run RUN_ID."""
    record = {
        "cls": "red",
        "facts": {"repo": "omnimarket", "number": 7, "state": "OPEN", "head_sha": HEAD},
        "ci": {
            "sha": HEAD,
            "red": list(red),
            "red_facts": [
                [name, "failure", str(RUN_ID), "2026-12-15T07:00:00Z"] for name in red
            ],
            "detail": [
                [name, str(job), "2026-12-15T07:00:00Z"] for name, job in red.items()
            ],
        },
    }
    path = tmp_path / "watcher.json"
    path.write_text(
        json.dumps(
            {"last_tick": "2026-12-15T07:45:26Z", "prs": {"omnimarket#7": record}}
        )
    )
    return path


def _setup(
    tmp_path: Path, monkeypatch, jobs: tuple[int, ...]
) -> RecordedGatewayTransport:
    overlay = tmp_path / "github_job_logs"
    overlay.mkdir()
    (overlay / "overlay.yaml").write_text(
        f"root: {tmp_path / 'bytes'}\nlane_miss_fill_max: 30\n"
    )
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))
    transport = RecordedGatewayTransport(
        [
            BytesExchange(get(_path(j)), 200, LOG, 64 * 1024 * 1024, "window")
            for j in jobs
        ]
    )

    async def token(_operation: str, _repo: str) -> GithubCredential:
        return GithubCredential(
            SecretStr("token-not-printed"), EnumGithubIdentity.APP, "test"
        )

    monkeypatch.setattr(gateway, "resolve_read_credential_async", token)
    monkeypatch.setattr(gateway, "RealGitHubReadTransport", lambda _token: transport)
    return transport


def _read(job_id: int, state: Path):
    return CliRunner().invoke(
        scm_group,
        [
            "job-log",
            REPO,
            "--job-id",
            str(job_id),
            "--bus",
            "inmemory",
            "--timeout-s",
            "5",
            "--watcher-state",
            str(state),
        ],
    )


def _fills(tmp_path: Path) -> list[str]:
    log = tmp_path / "bytes" / "miss-fills.log"
    return log.read_text().splitlines() if log.exists() else []


def test_a_run_id_with_one_red_job_reads_that_job_and_never_asks_for_the_run_id(
    tmp_path: Path, monkeypatch
) -> None:
    state = _state(tmp_path, {"Tests Gate": SPLIT_JOB})
    transport = _setup(tmp_path, monkeypatch, (SPLIT_JOB,))
    result = _read(RUN_ID, state)
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["result"]["text"] == LOG.decode()
    assert [r.path for r in transport.sent] == [_path(SPLIT_JOB)]
    assert len(_fills(tmp_path)) == 1


def test_a_run_id_with_several_red_jobs_refuses_naming_them_with_no_read_or_fill(
    tmp_path: Path, monkeypatch
) -> None:
    state = _state(
        tmp_path, {"CI Summary": SUMMARY_JOB, "Tests (Split 3/20)": SPLIT_JOB}
    )
    transport = _setup(tmp_path, monkeypatch, ())
    result = _read(RUN_ID, state)
    assert result.exit_code == 1, result.output
    assert str(SUMMARY_JOB) in result.output
    assert str(SPLIT_JOB) in result.output
    assert transport.sent == []
    assert _fills(tmp_path) == []


def test_control_a_job_id_that_is_no_run_id_is_read_as_before(
    tmp_path: Path, monkeypatch
) -> None:
    state = _state(
        tmp_path, {"CI Summary": SUMMARY_JOB, "Tests (Split 3/20)": SPLIT_JOB}
    )
    transport = _setup(tmp_path, monkeypatch, (SUMMARY_JOB,))
    result = _read(SUMMARY_JOB, state)
    assert result.exit_code == 0, result.output
    assert [r.path for r in transport.sent] == [_path(SUMMARY_JOB)]
