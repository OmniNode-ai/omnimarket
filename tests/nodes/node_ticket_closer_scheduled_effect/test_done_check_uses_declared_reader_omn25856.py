# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25856 -- the closer's Done check reads GitHub through the declared reader.

The Done check is one ``DodVerifyReader`` run. A contract item that is itself a
``gh`` read of a fact neither the canonical clone nor the PR watcher holds is
answered by ``node_github_repo_gateway_effect``. ``gh`` on ``PATH`` refuses every
call and records it, as it does in a closing lane.

The check runs in a child process, so the recorded gateway is installed there by
a ``sitecustomize`` module on ``PYTHONPATH``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_dod_verify.handlers.handler_dod_evidence_github_effect import (
    HandlerDurableEvidenceGateEffect,
)
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.dod_verify_reading import (
    DodVerifyReader,
)
from tests.unit.nodes.node_dod_verify.omn_20886_repo_world import World

pytestmark = pytest.mark.unit

_REAL_RUN_GATE = EvidenceCollector.run_durable_gate
_TICKET = "OMN-90401"
_REPO = "OmniNode-ai/omnimarket"
_UNHELD_SHA = "a" * 40
_HEAD_SHA = "b" * 40
_FILE_TEXT = "def only_on_github():\n    return 1\n"

_CHILD_GATEWAY = """\
import json
import os

from omnimarket.handlers.scm import handler_gateway_read_client as client
from omnimarket.models.model_github_gateway_io import (
    ModelMergedPrResult,
    ModelRepoFileResult,
)

with open(os.environ["OMN25856_WORLD"], encoding="utf-8") as handle:
    WORLD = json.load(handle)


def _read(request):
    with open(WORLD["log"], "a", encoding="utf-8") as log:
        log.write(request.operation.value + "\\n")
    if WORLD["down"]:
        raise client.GatewayReadError("gateway: no answer")
    if request.operation.value == "repo_file":
        return ModelRepoFileResult(
            repo=request.repo,
            head_sha=request.head_sha or request.branch,
            file_path=request.file_path,
            found=True,
            text=WORLD["text"],
        )
    return ModelMergedPrResult(
        repo=request.repo,
        pr_number=request.pr_number,
        state="closed",
        merged=True,
        head_sha=WORLD["head_sha"],
        head_ref="branch",
        base_ref="dev",
        merge_commit_sha=None,
        merged_at=None,
    )


client._token_resolves = lambda: True
client.read_in_process = _read
"""


def _contract() -> str:
    checks = {
        "dod-file-at-unheld-commit": (
            "AC1",
            f'gh api "repos/{_REPO}/contents/src/y.py?ref={_UNHELD_SHA}" '
            "--jq .content | base64 -d | grep -c '^def only_on_github'",
        ),
        "dod-head-of-merged-pr": (
            "AC2",
            f'test "$(gh pr view 41 --repo {_REPO} --json headRefOid '
            f'--jq .headRefOid)" = {_HEAD_SHA}',
        ),
    }
    return yaml.safe_dump(
        {
            "schema_version": "1.0.0",
            "ticket_id": _TICKET,
            "dod_evidence": [
                {
                    "id": item_id,
                    "description": "a read of GitHub",
                    "source": "manual",
                    "checks": [{"check_type": "command", "check_value": command}],
                    "binds_ac": [label],
                }
                for item_id, (label, command) in checks.items()
            ],
        },
        sort_keys=False,
    )


def _done_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, gateway_down: bool
) -> tuple[World, dict[str, str], list[str]]:
    world = World(tmp_path)
    world.merge(
        "omnimarket",
        41,
        f"feat({_TICKET}): only",
        {f"contracts/{_TICKET}.yaml": _contract()},
    )
    world.forget("omnimarket", 41)
    world.install(monkeypatch)

    child = tmp_path / "child"
    child.mkdir()
    (child / "sitecustomize.py").write_text(_CHILD_GATEWAY)
    log = tmp_path / "gateway-reads.log"
    spec = tmp_path / "gateway.json"
    spec.write_text(
        json.dumps(
            {
                "log": str(log),
                "down": gateway_down,
                "text": _FILE_TEXT,
                "head_sha": _HEAD_SHA,
            }
        )
    )
    monkeypatch.setenv("OMN25856_WORLD", str(spec))
    monkeypatch.setenv(
        "PYTHONPATH",
        os.pathsep.join(p for p in (str(child), os.environ.get("PYTHONPATH", "")) if p),
    )
    monkeypatch.setattr(EvidenceCollector, "run_durable_gate", _REAL_RUN_GATE)
    monkeypatch.setattr(
        HandlerDurableEvidenceGateEffect,
        "read_ticket",
        staticmethod(
            lambda _ticket: (
                "## Acceptance criteria\n\n"
                "- [ ] AC1: a file -- falsifier: uv run pytest t.py\n"
                "- [ ] AC2: a head -- falsifier: uv run pytest t.py\n",
                frozenset(),
                "",
            )
        ),
    )

    reading = DodVerifyReader().verify(_TICKET, "local_done_gate")

    reads = log.read_text().splitlines() if log.exists() else []
    facts = {
        "ran": str(reading.ran),
        "failed": str(reading.failed_count),
        "bound": ",".join(reading.bound_criteria),
        "detail": reading.error_detail,
    }
    return world, facts, reads


def test_the_done_check_reads_through_the_gateway_and_calls_no_gh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, facts, reads = _done_check(tmp_path, monkeypatch, gateway_down=False)

    assert world.gh_calls() == [], facts
    assert facts["ran"] == "True", facts
    assert facts["failed"] == "0", facts
    assert facts["bound"] == "AC1,AC2", facts
    assert sorted(set(reads)) == ["merged_pr", "repo_file"]


def test_a_read_the_gateway_cannot_answer_is_not_read_as_a_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, facts, reads = _done_check(tmp_path, monkeypatch, gateway_down=True)

    assert reads, "the gateway was not asked"
    assert world.gh_calls(), "an unanswered read keeps its old route"
    # AC2 is left out: the verifier adds its own merged-state check beside a
    # ``gh pr view`` item, and the clone answers that one.
    assert facts["failed"] == "2", facts
    assert "AC1" not in facts["bound"], facts
