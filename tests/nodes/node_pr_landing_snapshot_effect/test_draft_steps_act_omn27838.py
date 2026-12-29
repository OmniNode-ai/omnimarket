# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing snapshot fills what an accepted draft's next step needs, and a node acts on each planned step.

OMN-27838 AC10. The snapshot reads the acceptance from the ticket contract at the head in a local clone and the
whole test run from the lab prover's state; the decision plans one step; the heal node takes a conflicting join
and the lab prover takes the whole test run and the Lab line.
"""

from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_pr_landing_decision_compute.handlers.handler_pr_landing_decision import (
    decide_landing,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_decision import (
    ModelLandingDecision,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_facts import (
    ModelLandingFacts,
)
from omnimarket.nodes.node_pr_landing_heal_effect.handlers.handler_pr_landing_heal import (
    HandlerPrLandingHeal,
)
from omnimarket.nodes.node_pr_landing_heal_effect.models.model_pr_landing_heal import (
    ModelPrLandingHealRequest,
)
from omnimarket.nodes.node_pr_landing_lab_prover_effect.handlers.handler_pr_landing_lab_prover import (
    HandlerPrLandingLabProver,
)
from omnimarket.nodes.node_pr_landing_lab_prover_effect.models.model_landing_lab_prover import (
    ModelLandingLabProverRequest,
)
from omnimarket.nodes.node_pr_landing_snapshot_effect.handlers.handler_pr_landing_snapshot import (
    HandlerPrLandingSnapshot,
    default_overlay,
)
from omnimarket.nodes.node_pr_landing_snapshot_effect.handlers.snapshot_ports import (
    InMemoryLandingFactsSource,
    InMemoryLandingWriteFactsSource,
)
from omnimarket.nodes.node_pr_landing_snapshot_effect.models.model_landing_snapshot import (
    ModelLandingSnapshotRequest,
    ModelPrWriteFacts,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 29, 7, 0, 0, tzinfo=UTC)
NOW_TEXT = "2026-12-29T07:00:00Z"
PR = "OmniNode-ai/omnimarket#7001"
SHORT = "omnimarket#7001"
TICKET = "OMN-1"
UUID_TEXT = "00000000-0000-4000-8000-000000000001"


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    )
    return done.stdout.strip()


def _head(root: Path, *, accepted_by: str | None) -> str:
    """A clone ``<root>/omnimarket`` whose head carries the ticket contract, accepted or only proposed."""
    repo = root / "omnimarket"
    (repo / "contracts").mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "base")
    _git(repo, "update-ref", "refs/remotes/origin/HEAD", "HEAD")
    binding: dict[str, str] = {"label": "AC1", "proposed_by": "lane=a"}
    if accepted_by:
        binding["accepted_by"] = accepted_by
    contract = {
        "delivers": ["AC1"],
        "context": {"ac_binding_provenance": {"item": [binding]}},
    }
    (repo / "contracts" / f"{TICKET}.yaml").write_text(yaml.safe_dump(contract))
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "c")
    return _git(repo, "rev-parse", "HEAD")


def _snapshot(
    root: Path,
    head: str,
    lab_state: dict[str, Any] | None,
    **over: Any,
) -> ModelLandingFacts:
    """The facts the snapshot records for one draft whose Lab line is read and names no head."""
    row: dict[str, Any] = {
        "pr": PR,
        "head_sha": head,
        "state": "open",
        "ci": "green",
        "merge_state": "clean",
        "created_at": "2026-12-29T06:00:00Z",
        "suspensions": ["draft"],
        "lab_line": {"named_head": None},
    }
    row.update(over)
    facts = ModelLandingFacts.model_validate(
        {
            "tick": 5,
            "observed_at": NOW.isoformat(),
            "prs": [row],
            "state": {"last_tick": 4, "records": []},
        }
    )
    state_file = root / "lab-state.json"
    if lab_state is not None:
        state_file.write_text(json.dumps(lab_state))
    overlay = default_overlay().model_copy(
        update={
            "merged_tree_clone_root": str(root),
            "controller_lab_state_path": str(state_file),
        }
    )
    result = HandlerPrLandingSnapshot(
        overlay=overlay,
        facts_source=InMemoryLandingFactsSource({5: facts}),
        write_source=InMemoryLandingWriteFactsSource(
            (ModelPrWriteFacts(pr=PR, head_sha=head),)
        ),
    ).handle(ModelLandingSnapshotRequest(correlation_id=UUID_TEXT, tick=5))
    assert result.record is not None, result.failure_detail
    return result.record.facts


def _lab_state(**over: Any) -> dict[str, Any]:
    return {"leases": {}, "passes": {}, "fails": {}, **over}


class HealPortSpy:
    def __init__(self) -> None:
        self.healed: list[tuple[str, str, str, str]] = []

    def heal(
        self, subject: str, head_ref: str, head: str, base: str
    ) -> tuple[str, str]:
        self.healed.append((subject, head_ref, head, base))
        return "healed", ""


class ProverPortSpy:
    def __init__(self) -> None:
        self.jobs: list[dict[str, Any]] = []

    def probe(self, lease_id: int) -> tuple[bool, bool]:
        return False, False

    def read_result(self, lease_id: int) -> Any:
        return None

    def kill(self, lease_id: int) -> dict[str, list[int]]:
        return {}

    def mark_released(self, lease_id: int, now: str) -> None:
        return None

    def save_state(self, state: dict[str, Any]) -> None:
        return None

    def spawn(self, lease_id: int, repo: str, job: dict[str, Any]) -> int | None:
        self.jobs.append(job)
        return 42


def _act(decision: ModelLandingDecision) -> tuple[HealPortSpy, ProverPortSpy]:
    """Hand every planned draft step to the heal node and the lab prover, as the landing pass would."""
    heal, prover = HealPortSpy(), ProverPortSpy()
    heal_container: Any = SimpleNamespace(get_service=lambda _key: heal)
    prover_container: Any = SimpleNamespace(get_service=lambda _key: prover)
    HandlerPrLandingHeal(heal_container).handle(
        ModelPrLandingHealRequest(
            operation="contract_heal",
            targets={},
            head_refs={SHORT: "branch"},
            bases={SHORT: "dev"},
            draft_steps=decision.draft_steps,
        )
    )
    HandlerPrLandingLabProver(prover_container).handle(
        ModelLandingLabProverRequest(
            state={},
            now=NOW_TEXT,
            ledger_path="ledger",
            lab_repos=["omnimarket"],
            draft_steps=decision.draft_steps,
        )
    )
    return heal, prover


def _job_steps(prover: ProverPortSpy) -> list[tuple[str, str, str]]:
    return [
        (c["short"], c["head"], c["step"]) for j in prover.jobs for c in j["candidates"]
    ]


@pytest.mark.parametrize(
    ("lab", "step"),
    [
        (lambda _: _lab_state(), "whole_tests"),
        (lambda head: _lab_state(passes={f"{SHORT}@{head}": {}}), "lab_line"),
    ],
)
def test_the_prover_takes_the_test_run_and_the_lab_line(
    tmp_path: Path, lab: Any, step: str
) -> None:
    head = _head(tmp_path, accepted_by="lane=b")
    facts = _snapshot(tmp_path, head, lab(head))
    assert facts.prs[0].reading_accepted_head == head
    heal, prover = _act(decide_landing(facts))
    assert _job_steps(prover) == [(SHORT, head, step)]
    assert not heal.healed


def test_the_heal_node_takes_a_conflicting_join_and_the_prover_does_not(
    tmp_path: Path,
) -> None:
    head = _head(tmp_path, accepted_by="lane=b")
    decision = decide_landing(
        _snapshot(tmp_path, head, _lab_state(), merge_state="conflicting")
    )
    heal, prover = _act(decision)
    assert heal.healed == [(SHORT, "branch", head, "dev")]
    assert not prover.jobs


def test_a_behind_join_is_left_to_the_branch_update(tmp_path: Path) -> None:
    head = _head(tmp_path, accepted_by="lane=b")
    decision = decide_landing(
        _snapshot(tmp_path, head, _lab_state(), merge_state="behind")
    )
    assert [a.kind.value for a in decision.actions] == ["update_branch"]
    heal, prover = _act(decision)
    assert not heal.healed
    assert not prover.jobs


@pytest.mark.parametrize(
    ("accepted_by", "lab"),
    [
        pytest.param(None, lambda _: _lab_state(), id="only-proposed"),
        pytest.param("lane=a", lambda _: _lab_state(), id="self-accepted"),
        pytest.param("lane=b", lambda _: None, id="test-runs-unread"),
        pytest.param(
            "lane=b",
            lambda head: _lab_state(
                leases={"omnimarket": {"members": [[SHORT, head]]}}
            ),
            id="test-run-running",
        ),
        pytest.param(
            "lane=b",
            lambda head: _lab_state(fails={f"{SHORT}@{head}": {}}),
            id="test-run-failed",
        ),
    ],
)
def test_nothing_is_acted_on(tmp_path: Path, accepted_by: str | None, lab: Any) -> None:
    head = _head(tmp_path, accepted_by=accepted_by)
    heal, prover = _act(decide_landing(_snapshot(tmp_path, head, lab(head))))
    assert not heal.healed
    assert not prover.jobs


def test_a_change_that_is_no_draft_gets_no_draft_read(tmp_path: Path) -> None:
    head = _head(tmp_path, accepted_by="lane=b")
    facts = _snapshot(tmp_path, head, _lab_state(), suspensions=[])
    assert facts.prs[0].reading_accepted_head is None
    assert facts.prs[0].whole_tests is None


@pytest.mark.parametrize("content", ["[]", "not json", '{"passes": {}}'])
def test_an_unreadable_lab_state_file_is_unread(tmp_path: Path, content: str) -> None:
    head = _head(tmp_path, accepted_by="lane=b")
    (tmp_path / "lab-state.json").write_text(content)
    facts = _snapshot(tmp_path, head, None)
    assert facts.prs[0].whole_tests is None
    assert facts.prs[0].reading_accepted_head == head
