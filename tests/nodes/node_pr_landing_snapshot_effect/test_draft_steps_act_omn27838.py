# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing snapshot fills what an accepted draft's next step needs, and a node acts on each planned step.

OMN-27838 AC10. The snapshot reads the acceptance from the ticket contract at the head in a local clone and the
whole test run from the lab prover's state; the decision plans one step; the heal node takes a conflicting join
and the lab prover takes the whole test run and the Lab line.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.models.landing_bus_tick import ModelLandingTickStateRecord
from omnimarket.models.landing_tick_record import ModelLandingTickRecord
from omnimarket.nodes.node_pr_landing_bus_tick_effect.handlers.handler_pr_landing_bus_tick import (
    bus_tick_topics,
    newest_state,
)
from omnimarket.nodes.node_pr_landing_bus_tick_effect.handlers.topic_log import (
    InMemoryTopicLog,
)
from omnimarket.nodes.node_pr_landing_bus_tick_effect.models.model_bus_tick_overlay import (
    ModelBusTickOverlay,
)
from omnimarket.nodes.node_pr_landing_bus_tick_effect.runtime_bus_tick import (
    request_once,
    run_once,
)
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
    ContractUnionHealPort,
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
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.handlers.handler_pr_landing_watcher_facts import (
    map_watcher_state,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.models.model_watcher_facts_overlay import (
    ModelWatcherFactsOverlay,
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


# The running landing pass hands the planned steps over itself: one bus tick pass per host unit run.

SCOPE = "OmniNode-ai/omnimarket"
OVERLAY_EXAMPLE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_pr_landing_bus_tick_effect/bus_tick.overlay.example.yaml"
)
WATCHER_OVERLAY_EXAMPLE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_pr_landing_watcher_facts_effect/watcher_facts.overlay.example.yaml"
)
# A prover that records a PASS for every candidate of its job, as the lab prover program does.
FAKE_PROVER = """
import json, pathlib, sys
work = pathlib.Path(sys.argv[sys.argv.index("--job-dir") + 1])
job = json.loads((work / "job.json").read_text())
verdicts = {c["short"]: {"verdict": "PASS", "head": c["head"]} for c in job["candidates"]}
(work / "result.json").write_text(json.dumps({"schema": "landing-lab-result/1", "verdicts": verdicts}))
"""


class _Pass:
    """One host's bus tick passes over one topic log, with a clock the test moves."""

    def __init__(self, root: Path, *, hands: bool = True) -> None:
        self.root = root
        self.lab_root = root / "lab"
        self.now = NOW
        self.tick = 4
        self.log = InMemoryTopicLog(lambda: self.now)
        prover = root / "fake_prover.py"
        prover.write_text(FAKE_PROVER)
        document = yaml.safe_load(OVERLAY_EXAMPLE.read_text(encoding="utf-8"))
        document["scope"] = SCOPE
        if hands:
            document["draft_steps"] = {
                "repos_root": str(root / "clones"),
                "lab_root": str(self.lab_root),
                "lab_repos": ["omnimarket"],
                "prover_argv": [sys.executable, str(prover)],
                "ledger_path": str(root / "ledger.md"),
                "kill_wait_seconds": 0,
            }
        self.overlay = ModelBusTickOverlay.model_validate(document)

    def serve(self, facts: ModelLandingFacts, *, after_s: int = 0) -> dict[str, Any]:
        self.now += timedelta(seconds=after_s)
        self.tick += 1
        facts = facts.model_copy(update={"tick": self.tick, "observed_at": self.now})
        self.log.append(
            bus_tick_topics().facts,
            str(self.tick),
            ModelLandingTickRecord(
                correlation_id=uuid4(), tick=self.tick, facts=facts, provenance="test"
            )
            .model_dump_json()
            .encode("utf-8"),
        )
        request_once(
            self.overlay, requested_by="test", log=self.log, clock=lambda: self.now
        )
        code, line = run_once(
            self.overlay,
            log=self.log,
            environ={"ONEX_HOST_NAME": "h1"},
            clock=lambda: self.now,
        )
        assert code == 0, line
        assert line["status"] == "served", line
        return line

    def jobs(self) -> list[list[tuple[str, str, str]]]:
        return [
            [
                (c["short"], c["head"], c["step"])
                for c in json.loads(path.read_text())["candidates"]
            ]
            for path in sorted(self.lab_root.glob("workers/*/job.json"))
        ]

    def wait_for_prover(self) -> None:
        for lease in self.lab_root.glob("workers/*/lease.json"):
            pid = json.loads(lease.read_text())["pid"]
            deadline = time.monotonic() + 30
            while not (lease.parent / "result.json").exists():
                assert time.monotonic() < deadline, "the fake prover wrote no result"
                time.sleep(0.05)
            with contextlib.suppress(ChildProcessError):
                os.waitpid(pid, 0)

    def state(self) -> ModelLandingTickStateRecord:
        tail = self.log.tail(bus_tick_topics().state, 64)
        record = newest_state(tuple(e.value for e in tail.keyed(SCOPE)), SCOPE)
        assert record is not None
        return record


def _draft_facts(tmp_path: Path, head: str, **over: Any) -> ModelLandingFacts:
    lab_state = tmp_path / "lab" / "state.json"
    recorded = json.loads(lab_state.read_text()) if lab_state.exists() else _lab_state()
    row = {"head_ref": "branch", "base_ref": "dev", "base_sha": "b" * 40, **over}
    return _snapshot(tmp_path, head, recorded, **row)


def test_the_running_pass_takes_each_step_once_per_head(tmp_path: Path) -> None:
    head = _head(tmp_path, accepted_by="lane=b")
    world = _Pass(tmp_path)

    world.serve(_draft_facts(tmp_path, head))
    assert world.jobs() == [[(SHORT, head, "whole_tests")]]
    assert world.state().draft_taken == (f"{SHORT}@{head}:whole_tests",)
    world.wait_for_prover()

    # The next pass reaps the run. The snapshot reads its PASS from the adapter's state, so the Lab line follows.
    world.serve(_draft_facts(tmp_path, head), after_s=180)
    facts = _draft_facts(tmp_path, head)
    assert facts.prs[0].whole_tests is not None
    assert facts.prs[0].whole_tests.state.value == "passed"
    world.serve(facts, after_s=180)
    assert world.jobs()[1:] == [[(SHORT, head, "lab_line")]]
    world.wait_for_prover()

    # Long after the decision's own lease time, the same head gets neither step a second time.
    for _ in range(3):
        world.serve(_draft_facts(tmp_path, head), after_s=4 * 3600)
    assert len(world.jobs()) == 2


class _JoinSpy(HealPortSpy):
    def __init__(self, *outcomes: str) -> None:
        super().__init__()
        self.outcomes = list(outcomes)

    def heal(
        self, subject: str, head_ref: str, head: str, base: str
    ) -> tuple[str, str]:
        super().heal(subject, head_ref, head, base)
        return (self.outcomes.pop(0) if self.outcomes else "healed"), ""


def test_the_running_pass_hands_a_conflicting_join_to_the_heal_node(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    head = _head(tmp_path, accepted_by="lane=b")
    spy = _JoinSpy("error", "healed")
    monkeypatch.setattr(ContractUnionHealPort, "heal", lambda _self, *a: spy.heal(*a))
    world = _Pass(tmp_path)

    facts = _draft_facts(tmp_path, head, merge_state="conflicting")
    world.serve(facts)
    # An errored join was not taken: the decision plans it again at once.
    assert world.state().draft_taken == ()
    world.serve(facts, after_s=180)
    assert spy.healed == [(SHORT, "branch", head, "dev")] * 2
    assert world.state().draft_taken == (f"{SHORT}@{head}:join_base",)
    world.serve(facts, after_s=4 * 3600)
    assert len(spy.healed) == 2
    assert world.jobs() == []


def test_a_pass_with_no_draft_steps_section_hands_nothing_over(tmp_path: Path) -> None:
    head = _head(tmp_path, accepted_by="lane=b")
    world = _Pass(tmp_path, hands=False)
    line = world.serve(_draft_facts(tmp_path, head))
    assert line["status"] == "served"
    assert world.state().draft_taken == ()
    assert not world.lab_root.exists()


def test_a_behind_join_keeps_its_one_branch_update(tmp_path: Path) -> None:
    head = _head(tmp_path, accepted_by="lane=b")
    world = _Pass(tmp_path)
    facts = _draft_facts(tmp_path, head, merge_state="behind")
    first = world.serve(facts)
    assert first["ticks"][0]["actions"] == 1
    # The branch update is the tick's own action, so the hand-over leaves its planned step on record.
    assert world.serve(facts, after_s=180)["ticks"][0]["actions"] == 0
    assert world.jobs() == []


def test_a_host_with_no_section_keeps_what_another_host_took(tmp_path: Path) -> None:
    head = _head(tmp_path, accepted_by="lane=b")
    world = _Pass(tmp_path)
    world.serve(_draft_facts(tmp_path, head))
    world.wait_for_prover()
    taken = world.state().draft_taken
    world.overlay = world.overlay.model_copy(update={"draft_steps": None})
    world.serve(_draft_facts(tmp_path, head), after_s=4 * 3600)
    assert world.state().draft_taken == taken


def test_the_watcher_facts_carry_the_head_branch() -> None:
    state = {
        "last_tick": "2026-12-29T07:00:00Z",
        "prs": {
            PR: {
                "facts": {
                    "repo": "omnimarket",
                    "number": 7001,
                    "state": "OPEN",
                    "head_sha": "a" * 40,
                    "head_ref": "branch",
                    "base": "dev",
                    "draft": True,
                    "created_at": "2026-12-29T06:00:00Z",
                }
            }
        },
    }
    document = yaml.safe_load(WATCHER_OVERLAY_EXAMPLE.read_text(encoding="utf-8"))
    overlay = ModelWatcherFactsOverlay.model_validate(
        {**document, "owner": "OmniNode-ai", "repositories": ["omnimarket"]}
    )
    assert [p.head_ref for p in map_watcher_state(state, overlay).prs] == ["branch"]
