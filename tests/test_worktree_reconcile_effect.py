# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Injected effects and real temporary git repositories."""

import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)
from pydantic import BaseModel

from omnimarket.events.worktree_reconcile import (
    EnumWorktreeKind as Kind,
)
from omnimarket.events.worktree_reconcile import (
    EnumWorktreeReconcileDecision as Decision,
)
from omnimarket.events.worktree_reconcile import (
    ModelWorktreeDecisionRecord,
    ModelWorktreeFacts,
    ModelWorktreeReconcileCommand,
    ModelWorktreeReconcileRunResult,
)
from omnimarket.handlers.rules_ledger_claims import live_claims
from omnimarket.handlers.rules_unit_roots import UnitRoots
from omnimarket.models.model_skipped_unit import ModelSkippedUnit
from omnimarket.models.model_worktree_reconcile_policy import (
    ModelWorktreeReconcilePolicy,
)
from omnimarket.nodes.node_worktree_reconcile_effect.handlers.adapter_commands import (
    CommandMergedPrReader,
)
from omnimarket.nodes.node_worktree_reconcile_effect.handlers.adapter_facts import (
    GitWorktreeFactsProbe,
    is_junk,
)
from omnimarket.nodes.node_worktree_reconcile_effect.handlers.adapter_ledger_file import (
    FileLedgerReader,
)
from omnimarket.nodes.node_worktree_reconcile_effect.handlers.adapter_publisher import (
    publish_topics,
)
from omnimarket.nodes.node_worktree_reconcile_effect.handlers.adapter_remover import (
    GitWorktreeRemover,
)
from omnimarket.nodes.node_worktree_reconcile_effect.handlers.handler_worktree_reconcile import (
    HandlerWorktreeReconcile,
)
from omnimarket.nodes.node_worktree_reconcile_effect.protocols import (
    ProtocolUnitRootReader,
)
from tests.test_worktree_reconcile_compute import facts

pytestmark = pytest.mark.unit
NOW = datetime(2026, 1, 10, tzinfo=UTC)


class StaticUnits:
    """A unit reader that names the same paths on every read."""

    def __init__(self, roots: UnitRoots | None = None) -> None:
        self.roots = roots or UnitRoots()

    def read(self) -> UnitRoots:
        return self.roots


NO_UNITS = StaticUnits()
READER = FileLedgerReader()


class Fakes:
    def __init__(self, items: tuple[ModelWorktreeFacts, ...]) -> None:
        self.items = items
        self.fresh: ModelWorktreeFacts | None = None
        self.removed: list[str] = []
        self.pinned: list[str] = []
        self.events: list[tuple[str, BaseModel]] = []
        self.pin_ok = True
        self.decider_fails = False
        self.verdicts: tuple[ModelWorktreeDecisionRecord, ...] = ()
        self.asked: tuple[ModelWorktreeFacts, ...] = ()

    def now(self) -> datetime:
        return NOW

    def discover(
        self, command: ModelWorktreeReconcileCommand, now: datetime
    ) -> tuple[ModelWorktreeFacts, ...]:
        return self.items

    def revalidate(self, fact: ModelWorktreeFacts, now: datetime) -> ModelWorktreeFacts:
        return self.fresh or fact

    def skipped_units(self) -> tuple[ModelSkippedUnit, ...]:
        return ()

    def pin(self, argv: list[str], fact: ModelWorktreeFacts) -> bool:
        self.pinned.append(fact.path)
        return self.pin_ok

    def remove(self, fact: ModelWorktreeFacts, now: datetime) -> None:
        self.removed.append(fact.path)

    def decide(
        self, argv: list[str], items: tuple[ModelWorktreeFacts, ...]
    ) -> tuple[ModelWorktreeDecisionRecord, ...]:
        self.asked = items
        if self.decider_fails:
            raise ValueError("unavailable")
        return self.verdicts

    def publish(self, topic: str, event: BaseModel) -> None:
        self.events.append((topic, event))

    def handler(self) -> HandlerWorktreeReconcile:
        decided, completed = publish_topics()
        return HandlerWorktreeReconcile(
            probe=self,
            decider=self,
            pinner=self,
            remover=self,
            clock=self,
            publisher=self,
            decided_topic=decided,
            completed_topic=completed,
        )


def command(**updates: object) -> ModelWorktreeReconcileCommand:
    return ModelWorktreeReconcileCommand(
        host="host",
        roots=("trees",),
        policy=ModelWorktreeReconcilePolicy(allowed_remote_owners=("owner",)),
        execute=True,
        pin_command=["pin"],
        decider_command=["decide"],
        correlation_id=uuid4(),
    ).model_copy(update=updates)


def test_repositories_act_concurrently_but_publish_in_decision_order() -> None:
    items = tuple(
        facts(
            path=f"trees/task-{n}/repo",
            repo_slug=f"owner/repo-{n % 3}",
            head_on_remote=True,
        )
        for n in range(9)
    )
    fake = Fakes(items)
    result = fake.handler().handle(command())
    decided_topic = publish_topics()[0]
    published = [
        event.facts.path  # type: ignore[attr-defined]
        for topic, event in fake.events
        if topic == decided_topic
    ]
    assert published == [e.facts.path for e in result.decided_events]
    assert sorted(published) == sorted(f.path for f in items)
    assert sorted(fake.removed) == sorted(f.path for f in items)
    assert result.completed_event.removed == 9


def test_one_row_raising_leaves_a_failed_event_and_the_rest_complete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    items = tuple(
        facts(path=f"trees/t{n}/repo", repo_slug=f"owner/r{n}", head_on_remote=True)
        for n in range(3)
    )
    fake = Fakes(items)
    handler = fake.handler()
    real = handler._execute

    def flaky(command, fact, row):  # type: ignore[no-untyped-def]
        if fact.path == "trees/t1/repo":
            raise RuntimeError("surprise")
        return real(command, fact, row)

    monkeypatch.setattr(handler, "_execute", flaky)
    result = handler.handle(command())
    outcomes = {e.facts.path: e.outcome for e in result.decided_events}
    assert outcomes == {
        "trees/t0/repo": "removed",
        "trees/t1/repo": "failed",
        "trees/t2/repo": "removed",
    }
    assert "trees/t1/repo" not in fake.removed


def test_revalidation_does_not_measure_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone, root, _ = git_fixture(tmp_path)
    path = root / "task" / "repo"
    run_git(clone, "worktree", "add", "-b", "sized", str(path))
    monkeypatch.setattr(
        "omnimarket.nodes.node_worktree_reconcile_effect.handlers.adapter_facts.process_cwds",
        lambda: (),
    )
    probe = GitWorktreeFactsProbe(unit_reader=NO_UNITS, ledger_reader=READER)
    found = probe.discover(command(roots=(str(root),)), NOW)[0]
    assert found.size_bytes
    calls: list[list[str]] = []
    real_run = subprocess.run

    def spy(argv: list[str], *args: object, **kwargs: object) -> object:
        calls.append(list(argv))
        return real_run(argv, *args, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr(
        "omnimarket.nodes.node_worktree_reconcile_effect.handlers.adapter_facts.subprocess.run",
        spy,
    )
    fresh = probe.revalidate(found, NOW)
    assert fresh.facts_complete
    assert fresh.size_bytes == found.size_bytes
    assert not [argv for argv in calls if argv and argv[0] == "du"]


def test_dry_run_and_publish() -> None:
    fake = Fakes((facts(head_on_remote=True),))
    result = fake.handler().handle(command(execute=False))
    assert not fake.removed
    assert not fake.pinned
    assert result.decided_events[0].outcome == "dry_run"
    assert result.completed_event.freed_bytes == 0
    assert [topic for topic, _ in fake.events] == list(publish_topics())
    assert fake.events[-1][1] == result.completed_event


def test_pin_failure_keeps() -> None:
    fake = Fakes((facts(commits_not_on_remote=2),))
    fake.pin_ok = False
    result = fake.handler().handle(command())
    assert not fake.removed
    assert result.decided_events[0].decision.reasons == ("pin_failed",)


@pytest.mark.parametrize(
    "change",
    [
        {"live_process": True},
        {"dirty_tracked_count": 1},
        {"head_sha": "changed"},
        {"probe_errors": ("timeout",)},
        {"live_claim": True},
    ],
)
def test_revalidation_refuses_changes(change: dict[str, object]) -> None:
    fact = facts(head_on_remote=True)
    fake = Fakes((fact,))
    fake.fresh = fact.model_copy(update=change)
    result = fake.handler().handle(command())
    assert not fake.removed
    assert result.decided_events[0].decision.reasons == ("revalidation_refused",)


@pytest.mark.parametrize("preserved", [False, True])
def test_clone_requires_all_branches(preserved: bool) -> None:
    fake = Fakes(
        (
            facts(
                kind=Kind.STANDALONE_CLONE,
                has_remote=True,
                head_on_remote=True,
                content_merged=True,
                local_branches_all_on_remote=preserved,
            ),
        )
    )
    fake.handler().handle(command())
    assert bool(fake.removed) == preserved


def test_decider_failure_and_dirty_advice() -> None:
    fact = facts(dirty_tracked_count=1)
    fake = Fakes((fact, facts(path="safe", head_on_remote=True)))
    fake.decider_fails = True
    result = fake.handler().handle(command())
    assert result.decided_events[0].decision.decision == Decision.NEEDS_HUMAN
    assert fake.asked == (fact,)
    fake.decider_fails = False
    fake.verdicts = (
        ModelWorktreeDecisionRecord(
            path=fact.path, decision=Decision.PIN_AND_REMOVE, reasons=()
        ),
    )
    result = fake.handler().handle(command())
    assert result.decided_events[0].decision.decision == Decision.NEEDS_HUMAN
    assert fact.path not in fake.removed


@pytest.mark.parametrize(
    ("name", "junk"),
    [
        (".venv/cache", True),
        ("node_modules/pkg", True),
        ("build/x.egg-info/meta", True),
        (".env", False),
        (".venv/.env.local", False),
        ("dist/key.pem", False),
        ("src/file.py", False),
    ],
)
def test_junk_secrets(name: str, junk: bool) -> None:
    assert is_junk(name) == junk


def test_ledger_heartbeats_and_terminals() -> None:
    text = "\n".join(
        [
            "2026-01-01T00:00:00Z | CLAIM | lane=a | trees/task/repo",
            "2026-01-09T23:00:00Z | STATUS | lane=a | busy",
            "2026-01-09T23:00:00Z | CLAIM | lane=b | gone",
            "2026-01-09T23:01:00Z | RELEASE | lane=b | done",
            "2026-01-01T00:00:00Z | CLAIM | lane=c | stale",
            "2026-01-09T23:00:00Z | RULING | unrelated operator note",
        ]
    )
    assert live_claims(text, NOW, 6) == (text.splitlines()[0],)


def run_git(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(path), *args],
        check=True,
        text=True,
        capture_output=True,
        timeout=60,
        env=scrub_git_location_env(os.environ),
    ).stdout.strip()


def git_fixture(tmp_path: Path) -> tuple[Path, Path, Path]:
    registry = tmp_path / "registry"
    registry.mkdir()
    remote = tmp_path / "remote.git"
    run_git(tmp_path, "init", "--bare", "--initial-branch=main", str(remote))
    clone = registry / "canonical"
    run_git(tmp_path, "clone", str(remote), str(clone))
    run_git(clone, "config", "user.name", "Test")
    run_git(clone, "config", "user.email", "test@example.invalid")
    (clone / "tracked").write_text("base\n")
    run_git(clone, "add", "tracked")
    run_git(clone, "commit", "-m", "base")
    run_git(clone, "push", "-u", "origin", "main")
    run_git(clone, "remote", "set-head", "origin", "-a")
    root = registry / "trees"
    root.mkdir()
    return clone, root, remote


def test_real_git_merged_removed_dirty_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone, root, _ = git_fixture(tmp_path)
    clean, dirty = root / "clean-task" / "repo", root / "dirty-task" / "repo"
    run_git(clone, "worktree", "add", "-b", "clean", str(clean))
    run_git(clone, "worktree", "add", "-b", "dirty", str(dirty))
    (clean / "landed").write_text("landed\n")
    run_git(clean, "add", "landed")
    run_git(clean, "commit", "-m", "landed")
    run_git(clone, "merge", "clean")
    run_git(clone, "push", "origin", "main")
    (dirty / "tracked").write_text("unsaved\n")
    monkeypatch.setattr(
        "omnimarket.nodes.node_worktree_reconcile_effect.handlers.adapter_facts.process_cwds",
        lambda: (),
    )
    fake = Fakes(())
    # Use a deterministic future clock so fresh fixture writes are old.
    monkeypatch.setattr(fake, "now", lambda: datetime(2100, 1, 1, tzinfo=UTC))
    decided, completed = publish_topics()
    handler = HandlerWorktreeReconcile(
        probe=GitWorktreeFactsProbe(unit_reader=NO_UNITS, ledger_reader=READER),
        decider=fake,
        pinner=fake,
        remover=GitWorktreeRemover(),
        clock=fake,
        publisher=fake,
        decided_topic=decided,
        completed_topic=completed,
    )
    result = handler.handle(
        command(
            roots=(str(root),),
            decider_command=None,
            ledger_path=str(fresh_ledger(root.parent)),
        )
    )
    assert not clean.exists()
    assert not clean.parent.exists()
    assert dirty.exists()
    assert result.completed_event.removed == 1
    assert result.completed_event.needs_human == 1
    assert result.completed_event.failures == 0


def test_probe_ignored_secrets_and_remote_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone, root, _ = git_fixture(tmp_path)
    path = root / "task" / "repo"
    run_git(clone, "worktree", "add", "-b", "feature", str(path))
    (path / ".gitignore").write_text(".env\n.venv/\n")
    run_git(path, "add", ".gitignore")
    run_git(path, "commit", "-m", "ignore")
    (path / ".env").write_text("DO_NOT_TRANSMIT_FILE_CONTENT")
    (path / ".venv").mkdir()
    (path / ".venv" / "cache").write_text("junk")
    monkeypatch.setattr(
        "omnimarket.nodes.node_worktree_reconcile_effect.handlers.adapter_facts.process_cwds",
        lambda: (),
    )
    items = GitWorktreeFactsProbe(unit_reader=NO_UNITS, ledger_reader=READER).discover(
        command(roots=(str(root),)), NOW
    )
    assert len(items) == 1
    assert items[0].facts_complete
    assert items[0].untracked_nonjunk_count == 1
    assert items[0].commits_not_on_remote == 1
    assert not items[0].head_on_remote
    assert "DO_NOT_TRANSMIT_FILE_CONTENT" not in items[0].model_dump_json()


def test_pin_success_and_summary() -> None:
    fake = Fakes((facts(commits_not_on_remote=1, size_bytes=123),))
    result = fake.handler().handle(command())
    assert fake.removed == [fake.items[0].path]
    assert result.completed_event.pinned_and_removed == 1
    assert result.completed_event.freed_bytes == 123


def test_clone_model_pin_requires_remote_revalidation() -> None:
    fact = facts(kind=Kind.STANDALONE_CLONE, has_remote=False, head_on_remote=False)
    fake = Fakes((fact,))
    fake.verdicts = (
        ModelWorktreeDecisionRecord(
            path=fact.path, decision=Decision.PIN_AND_REMOVE, reasons=()
        ),
    )
    result = fake.handler().handle(command())
    assert not fake.removed
    assert result.decided_events[0].decision.reasons == (
        "model_verdict_refused_by_rail",
    )


def test_git_timeout_is_a_probe_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone, root, _ = git_fixture(tmp_path)
    path = root / "task" / "repo"
    run_git(clone, "worktree", "add", "-b", "feature", str(path))
    from omnimarket.nodes.node_worktree_reconcile_effect.handlers import adapter_facts

    real_git = adapter_facts.git

    def timeout_fetch(
        path: str, *args: str, ok: tuple[int, ...] = (0,), timeout: float = 60
    ) -> subprocess.CompletedProcess[str]:
        if args[0] == "fetch":
            raise subprocess.TimeoutExpired("git", timeout)
        return real_git(path, *args, ok=ok, timeout=timeout)

    monkeypatch.setattr(adapter_facts, "git", timeout_fetch)
    monkeypatch.setattr(adapter_facts, "process_cwds", lambda: ())
    items = GitWorktreeFactsProbe(unit_reader=NO_UNITS, ledger_reader=READER).discover(
        command(roots=(str(root),)), NOW
    )
    # A timeout under load is deferred to the next tick, not a failure (OMN-22799).
    assert items[0].probe_errors == ("probe_deferred:remote_refresh_timeout",)
    fake = Fakes(items)
    result = fake.handler().handle(command())
    assert not fake.removed
    assert result.decided_events[0].decision.reasons == ("facts_unreadable",)


def test_squash_merge_proof(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clone, root, _ = git_fixture(tmp_path)
    path = root / "task" / "repo"
    run_git(clone, "worktree", "add", "-b", "feature", str(path))
    (path / "change").write_text("landed content\n")
    run_git(path, "add", "change")
    run_git(path, "commit", "-m", "feature commit")
    run_git(clone, "merge", "--squash", "feature")
    run_git(clone, "commit", "-m", "squashed commit")
    run_git(clone, "push", "origin", "main")
    monkeypatch.setattr(
        "omnimarket.nodes.node_worktree_reconcile_effect.handlers.adapter_facts.process_cwds",
        lambda: (),
    )
    fact = GitWorktreeFactsProbe(unit_reader=NO_UNITS, ledger_reader=READER).discover(
        command(roots=(str(root),)), NOW
    )[0]
    assert fact.facts_complete
    assert fact.content_merged
    assert not fact.head_on_remote
    assert fact.commits_not_on_remote == 1


def test_standalone_depth_canonical_exclusion_and_trash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone, root, remote = git_fixture(tmp_path)
    extras = tmp_path / "extras"
    extras.mkdir()
    standalone = extras / "group" / "clone"
    run_git(tmp_path, "clone", str(remote), str(standalone))
    deep = extras / "too" / "deep" / "clone"
    run_git(tmp_path, "clone", str(remote), str(deep))
    monkeypatch.setattr(
        "omnimarket.nodes.node_worktree_reconcile_effect.handlers.adapter_facts.process_cwds",
        lambda: (),
    )
    probe = GitWorktreeFactsProbe(unit_reader=NO_UNITS, ledger_reader=READER)
    items = probe.discover(
        command(roots=(str(root),), extra_clone_roots=(str(extras), str(clone.parent))),
        datetime(2100, 1, 1, tzinfo=UTC),
    )
    assert [f.path for f in items] == [str(standalone)]
    assert items[0].local_branches_all_on_remote
    GitWorktreeRemover().remove(items[0], NOW)
    assert not standalone.exists()
    assert deep.exists()
    assert clone.exists()
    assert (extras / ".onex_state" / "worktree-reconcile-trash" / "2026-01-10").is_dir()


def test_a_git_directory_under_a_registry_root_is_counted_and_never_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # OMN-22579: h201 reported scanned=12 while its root held 27 sandbox leftovers
    # (empty .agents, .aws, .codex and .git directories) and one full clone. Discovery
    # dropped every directory with a .git directory, so the run never counted them.
    clone, root, remote = git_fixture(tmp_path)
    linked = root / "linked-task" / "repo"
    run_git(clone, "worktree", "add", "-b", "linked", str(linked))
    full = root / "clone-task" / "repo"
    run_git(tmp_path, "clone", str(remote), str(full))
    residue = root / "sandbox-residue"
    for name in (".agents", ".aws", ".codex", ".git"):
        (residue / name).mkdir(parents=True)
    monkeypatch.setattr(
        "omnimarket.nodes.node_worktree_reconcile_effect.handlers.adapter_facts.process_cwds",
        lambda: (),
    )
    later = datetime(2100, 1, 1, tzinfo=UTC)
    items = {
        f.path: f
        for f in GitWorktreeFactsProbe(
            unit_reader=NO_UNITS, ledger_reader=READER
        ).discover(command(roots=(str(root),)), later)
    }
    assert sorted(items) == sorted(str(p.resolve()) for p in (linked, full, residue))
    policy = ModelWorktreeReconcilePolicy(
        allowed_remote_owners=("owner",), allow_standalone_clone_removal=True
    )
    from omnimarket.worktree_reconcile.rules import classify

    clone_facts = items[str(full.resolve())]
    assert clone_facts.kind == Kind.STANDALONE_CLONE
    assert "probe_needs_human:clone_under_worktree_root" in clone_facts.probe_errors
    residue_facts = items[str(residue.resolve())]
    assert residue_facts.kind == Kind.ORPHAN_DIR
    assert not residue_facts.orphan_empty
    for fact in (clone_facts, residue_facts):
        assert classify(fact, policy)[0] != Decision.REMOVE


def test_pin_is_proven_on_the_remote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_worktree_reconcile_effect.handlers import (
        adapter_commands,
    )

    clone, root, _ = git_fixture(tmp_path)
    tree = root / "task" / "repo"
    run_git(clone, "worktree", "add", "-b", "feature", str(tree))
    sha = run_git(tree, "rev-parse", "HEAD")
    fact = facts(path=str(tree), root=str(root), head_sha=sha, host="lab")
    branch = adapter_commands.backup_branch(fact)
    assert branch == "backup/worktree-reconcile/lab/task/repo"
    real_run = subprocess.run
    seen: list[list[str]] = []

    def pin_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if argv[0] == "pin-test":
            seen.append(argv)
            real_run(
                [
                    "git",
                    "-C",
                    argv[1],
                    "push",
                    "-q",
                    "origin",
                    f"HEAD:refs/heads/{argv[2]}",
                ],
                check=True,
                env=scrub_git_location_env(os.environ),
            )
            return subprocess.CompletedProcess(argv, 0, "{}", "")
        if argv[0] == "pin-lies":
            return subprocess.CompletedProcess(argv, 0, "{}", "")
        return real_run(argv, **kwargs)

    monkeypatch.setattr(adapter_commands.subprocess, "run", pin_run)
    assert adapter_commands.CommandWorktreePinner().pin(
        ["pin-test", "{path}", "{branch}"], fact
    )
    assert seen[0][1:] == [str(tree), branch]
    # A command that claims success without pushing is caught by the readback.
    other = fact.model_copy(update={"path": str(tree), "host": "other"})
    assert not adapter_commands.CommandWorktreePinner().pin(["pin-lies"], other)
    # A readback at a different sha is not a pin of this tree.
    assert not adapter_commands.CommandWorktreePinner().pin(
        ["pin-lies"], fact.model_copy(update={"head_sha": "0" * 40})
    )


def test_discovery_failure_still_emits_completion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = Fakes(())

    def fail(
        command: ModelWorktreeReconcileCommand, now: datetime
    ) -> tuple[ModelWorktreeFacts, ...]:
        raise OSError("unreadable registry")

    monkeypatch.setattr(fake, "discover", fail)
    result = fake.handler().handle(command())
    assert result.completed_event.failures == 1
    assert result.completed_event.scanned == 0
    assert result.errors == ("discovery_failed:OSError:unreadable registry",)
    assert len(fake.events) == 1


def test_initial_process_snapshot_once_and_ledger_change_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_worktree_reconcile_effect.handlers import adapter_facts

    root = tmp_path / "registry" / "trees"
    one, two = root / "task-one", root / "task-two"
    one.mkdir(parents=True)
    two.mkdir()
    ledger = tmp_path / "ledger"
    ledger.write_text("2026-01-09T23:00:00Z | CLAIM | lane=a | task-one\n")
    calls = []

    def snapshot() -> tuple[Path, ...]:
        calls.append(True)
        return (two,)

    monkeypatch.setattr(adapter_facts, "process_cwds", snapshot)
    probe = GitWorktreeFactsProbe(unit_reader=NO_UNITS, ledger_reader=READER)
    items = probe.discover(command(roots=(str(root),), ledger_path=str(ledger)), NOW)
    assert len(calls) == 1
    assert items[0].live_claim
    assert items[1].live_process
    ledger.write_text(
        ledger.read_text() + "2026-01-09T23:30:00Z | STATUS | lane=b | unrelated\n"
    )
    # A claim that appears between discovery and the run's recheck is seen at removal time.
    ledger.write_text(
        ledger.read_text() + "2026-01-09T23:40:00Z | CLAIM | lane=c | task-two\n"
    )
    fresh = probe.revalidate(items[1], NOW)
    assert "ledger_changed" not in fresh.probe_errors
    assert fresh.live_claim
    # The recheck reads the ledger once per run: a row appended after that read is the next
    # run's to see, never a reason to read the whole ledger again for every tree.
    ledger.write_text(
        ledger.read_text() + "2026-01-09T23:50:00Z | TERMINAL | lane=c | outcome=done\n"
    )
    assert probe.revalidate(items[1], NOW).live_claim
    # CONTROL: the next run reads afresh and sees the lane finished.
    assert not probe.discover(
        command(roots=(str(root),), ledger_path=str(ledger)), NOW
    )[1].live_claim


def test_subprocess_decider_json_only(monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    from omnimarket.nodes.node_worktree_reconcile_effect.handlers import (
        adapter_commands,
    )

    fact = facts(
        file_names=(".env",), commit_subjects=("subject",), diff_stat=" file | 1 +"
    )
    verdict = ModelWorktreeDecisionRecord(
        path=fact.path,
        decision=Decision.KEEP,
        reasons=("reviewed",),
        model_rationale="retain",
    )

    def run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        assert argv == ["configured-decider", "argument"]
        assert kwargs["timeout"] == 300
        assert json.loads(str(kwargs["input"])) == [fact.model_dump(mode="json")]
        assert "shell" not in kwargs
        return subprocess.CompletedProcess(
            argv, 0, "[" + verdict.model_dump_json() + "]", ""
        )

    monkeypatch.setattr(adapter_commands.subprocess, "run", run)
    result = adapter_commands.CommandWorktreeDecider().decide(
        ["configured-decider", "argument"], (fact,)
    )
    assert result == (verdict,)


def test_cli_input_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    from omnimarket.nodes.node_worktree_reconcile_effect.__main__ import main

    root = tmp_path / "registry" / "trees"
    root.mkdir(parents=True)
    monkeypatch.delenv("KAFKA_BROKERS", raising=False)
    monkeypatch.setattr(
        "omnimarket.nodes.node_worktree_reconcile_effect.handlers.adapter_facts.process_cwds",
        lambda: (),
    )
    monkeypatch.setattr(
        "omnimarket.nodes.node_worktree_reconcile_effect.handlers.handler_systemd_unit_roots.SystemdUnitRootReader.read",
        lambda _self: UnitRoots(),
    )
    command_file = tmp_path / "command.json"
    command_file.write_text(
        command(roots=(str(root),), execute=False).model_dump_json()
    )
    assert main(["--input", str(command_file)]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["completed_event"]["scanned"] == 0
    assert json.loads(captured.err)["topic"] == publish_topics()[1]


def test_stash_reflog_is_probed_without_stash_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone, root, _ = git_fixture(tmp_path)
    path = root / "task" / "repo"
    run_git(clone, "worktree", "add", "-b", "feature", str(path))
    tree = run_git(clone, "rev-parse", "HEAD^{tree}")
    stash_commit = run_git(
        clone, "commit-tree", tree, "-p", "HEAD", "-m", "unpublished snapshot"
    )
    run_git(clone, "update-ref", "--create-reflog", "refs/stash", stash_commit)
    monkeypatch.setattr(
        "omnimarket.nodes.node_worktree_reconcile_effect.handlers.adapter_facts.process_cwds",
        lambda: (),
    )
    fact = GitWorktreeFactsProbe(unit_reader=NO_UNITS, ledger_reader=READER).discover(
        command(roots=(str(root),)), NOW
    )[0]
    assert fact.facts_complete
    # The stash lives in the clone's common git dir and survives removing this
    # worktree, so it is not this worktree's unsaved work.
    assert fact.unpushed_stash_count == 0
    assert not fact.dirty


def test_a_standalone_clone_counts_its_own_unpushed_stash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Positive control: removing a clone does delete its stashes."""
    _, root, remote = git_fixture(tmp_path)
    extras = tmp_path / "home"
    standalone = extras / "lane" / "clone"
    run_git(tmp_path, "clone", str(remote), str(standalone))
    tree = run_git(standalone, "rev-parse", "HEAD^{tree}")
    stash_commit = run_git(
        standalone,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit-tree",
        tree,
        "-p",
        "HEAD",
        "-m",
        "unpublished snapshot",
    )
    run_git(standalone, "update-ref", "--create-reflog", "refs/stash", stash_commit)
    monkeypatch.setattr(
        "omnimarket.nodes.node_worktree_reconcile_effect.handlers.adapter_facts.process_cwds",
        lambda: (),
    )
    items = GitWorktreeFactsProbe(unit_reader=NO_UNITS, ledger_reader=READER).discover(
        command(roots=(str(root),), extra_clone_roots=(str(extras),)), NOW
    )
    assert [f.path for f in items] == [str(standalone)]
    assert items[0].unpushed_stash_count == 1
    assert items[0].dirty


def test_ledger_churn_and_legacy_rows_never_block_a_run() -> None:
    from datetime import UTC, datetime

    from omnimarket.handlers.rules_ledger_claims import claimed, live_claims

    now = datetime(2026, 1, 2, tzinfo=UTC)
    ledger = "\n".join(
        [
            "| legacy | table | row |",
            "2026-01-02T00:00:00 | CLAIM | no timezone",
            "not-a-date | CLAIM | lane=x",
            "2026-01-01T23:00:00Z | CLAIM | lane=live | ticket=TASK-1 | work",
            "2026-01-01T01:00:00Z | CLAIM | lane=dead | ticket=TASK-2 | work",
            "2026-01-01T23:30:00Z | CLAIM | lane=done | ticket=TASK-3 | work",
            "2026-01-01T23:40:00Z | TERMINAL | lane=done | outcome=done | friction=none",
        ]
    )
    claims = live_claims(ledger, now, quiet_hours=6.0)
    assert len(claims) == 1
    assert "lane=live" in claims[0]
    root = Path("/trees")
    assert claimed(root / "TASK-1" / "repo", root, claims)
    # A ticket id that is a prefix of the claimed one is not claimed.
    assert not claimed(root / "TASK" / "repo", root, claims)
    assert not claimed(root / "TASK-2" / "repo", root, claims)


def test_an_error_with_no_tree_to_carry_it_is_never_a_clean_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_worktree_reconcile_effect.handlers import adapter_facts

    def no_snapshot() -> tuple[Path, ...]:
        raise RuntimeError("process snapshot incomplete")

    monkeypatch.setattr(adapter_facts, "process_cwds", no_snapshot)
    root = tmp_path / "registry" / "trees"
    root.mkdir(parents=True)
    with pytest.raises(RuntimeError, match="process_snapshot_failed"):
        GitWorktreeFactsProbe(unit_reader=NO_UNITS, ledger_reader=READER).discover(
            command(roots=(str(root),)), NOW
        )


def test_an_unreadable_directory_under_a_clone_root_is_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_worktree_reconcile_effect.handlers import adapter_facts

    monkeypatch.setattr(adapter_facts, "process_cwds", lambda: (tmp_path,))
    home = tmp_path / "home"
    locked = home / "private"
    locked.mkdir(parents=True)
    clone = home / "lane" / "repo"
    run_git(tmp_path, "init", "-q", str(clone))
    locked.chmod(0)
    try:
        registry = tmp_path / "registry" / "trees"
        registry.mkdir(parents=True)
        items = GitWorktreeFactsProbe(
            unit_reader=NO_UNITS, ledger_reader=READER
        ).discover(command(roots=(str(registry),), extra_clone_roots=(str(home),)), NOW)
    finally:
        locked.chmod(0o700)
    assert [Path(item.path).name for item in items] == ["repo"]
    assert "clone_discovery_failed" not in items[0].probe_errors


def test_ignored_caches_are_not_work_but_an_ignored_secret_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_worktree_reconcile_effect.handlers import adapter_facts

    monkeypatch.setattr(adapter_facts, "process_cwds", lambda: (tmp_path,))
    clone, root, _ = git_fixture(tmp_path)
    tree = root / "task" / "repo"
    run_git(clone, "worktree", "add", "-b", "feature", str(tree))
    (tree / ".gitignore").write_text(".hypothesis/\n.coverage\n.env\n")
    run_git(tree, "add", ".gitignore")
    run_git(tree, "commit", "-m", "ignore")
    (tree / ".hypothesis").mkdir()
    (tree / ".hypothesis" / "cache").write_text("x")
    (tree / ".coverage").write_text("x")
    probe = GitWorktreeFactsProbe(unit_reader=NO_UNITS, ledger_reader=READER)
    items = probe.discover(command(roots=(str(root),)), NOW)
    assert items[0].untracked_nonjunk_count == 0
    (tree / ".env").write_text("TOKEN=x")
    assert probe.revalidate(items[0], NOW).untracked_nonjunk_count == 1


def test_a_remote_of_another_repository_is_not_a_merge_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_worktree_reconcile_effect.handlers import adapter_facts

    monkeypatch.setattr(adapter_facts, "process_cwds", lambda: (tmp_path,))
    clone, root, _ = git_fixture(tmp_path)
    other = tmp_path / "other.git"
    run_git(tmp_path, "init", "--bare", "--initial-branch=main", str(other))
    seed = tmp_path / "seed"
    run_git(tmp_path, "clone", str(other), str(seed))
    run_git(seed, "config", "user.name", "Test")
    run_git(seed, "config", "user.email", "test@example.invalid")
    (seed / "unrelated").write_text("x\n")
    run_git(seed, "add", "unrelated")
    run_git(seed, "commit", "-m", "unrelated")
    run_git(seed, "push", "-q", "origin", "main")
    run_git(clone, "remote", "add", "aaa-other", str(other))
    run_git(clone, "fetch", "-q", "aaa-other")
    run_git(clone, "remote", "set-head", "aaa-other", "main")
    tree = root / "task" / "repo"
    run_git(clone, "worktree", "add", "-b", "feature", str(tree))
    items = GitWorktreeFactsProbe(unit_reader=NO_UNITS, ledger_reader=READER).discover(
        command(roots=(str(root),)), NOW
    )
    assert items[0].probe_errors == ()
    assert items[0].content_merged


class FakeMergedPrReader:
    """Stands in for the host's reader: the heads it lists, or a failure."""

    def __init__(
        self, heads: frozenset[str] = frozenset(), fails: bool = False
    ) -> None:
        self.heads = heads
        self.fails = fails
        self.asked: list[tuple[list[str], str]] = []

    def merged_heads(self, argv: list[str], slug: str) -> frozenset[str]:
        self.asked.append((argv, slug))
        if self.fails:
            raise RuntimeError("merged pull request reader failed (1)")
        return self.heads


def squash_merged_then_moved_on(
    tmp_path: Path,
) -> tuple[Path, Path, str]:
    """A squash-merged branch whose files the base changed again, so the content
    test cannot prove it merged, and whose branch the remote deleted at merge."""
    clone, root, remote = git_fixture(tmp_path)
    run_git(
        clone, "remote", "set-url", "origin", "https://example.invalid/owner/repo.git"
    )
    path = root / "task" / "repo"
    run_git(clone, "worktree", "add", "-b", "feature", str(path))
    (path / "tracked").write_text("branch edit\n")
    run_git(path, "commit", "-am", "feature commit")
    head = run_git(path, "rev-parse", "HEAD")
    run_git(clone, "merge", "--squash", "feature")
    run_git(clone, "commit", "-m", "squashed commit")
    (clone / "tracked").write_text("later edit on the base\n")
    run_git(clone, "commit", "-am", "a later change to the same file")
    run_git(clone, "push", str(remote), "main")
    run_git(clone, "fetch", str(remote), "+refs/heads/main:refs/remotes/origin/main")
    return root, path, head


def probe_for(
    reader: FakeMergedPrReader,
    monkeypatch: pytest.MonkeyPatch,
    units: ProtocolUnitRootReader = NO_UNITS,
) -> GitWorktreeFactsProbe:
    monkeypatch.setattr(
        "omnimarket.nodes.node_worktree_reconcile_effect.handlers.adapter_facts.process_cwds",
        lambda: (),
    )
    monkeypatch.setattr(
        "omnimarket.nodes.node_worktree_reconcile_effect.handlers.adapter_facts._fetch_all",
        lambda _clone: "ok",
    )
    return GitWorktreeFactsProbe(
        unit_reader=units, merged_pr_reader=reader, ledger_reader=READER
    )


def fresh_ledger(directory: Path) -> Path:
    """A ledger read fresh against the year 2100 test clock: no CLAIM names any tree.

    A tree is removed only with a fresh ledger read (OMN-24560), so a test that removes
    one under that clock names this file as the host's ledger.
    """
    ledger = directory / "fresh-ledger.md"
    ledger.write_text("2099-12-31T23:30:00Z | STATUS | lane=other | unrelated\n")
    return ledger


def run_with(
    probe: GitWorktreeFactsProbe,
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    **updates: object,
) -> ModelWorktreeReconcileRunResult:
    fake = Fakes(())
    monkeypatch.setattr(fake, "now", lambda: datetime(2100, 1, 1, tzinfo=UTC))
    if "ledger_path" not in updates:
        updates["ledger_path"] = str(fresh_ledger(root.parent))
    decided, completed = publish_topics()
    handler = HandlerWorktreeReconcile(
        probe=probe,
        decider=fake,
        pinner=fake,
        remover=GitWorktreeRemover(),
        clock=fake,
        publisher=fake,
        decided_topic=decided,
        completed_topic=completed,
    )
    return handler.handle(
        command(
            roots=(str(root),),
            decider_command=None,
            pin_command=None,
            merged_pr_command=["reader", "{slug}"],
            **updates,
        )
    )


def test_a_tree_at_a_merged_pull_request_head_is_removed_though_content_is_not_provable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Recorded case on h051: 29 merged, clean trees were pinned for removal after 72 hours
    and 20 more were kept, because the remote deleted the branch at merge and the base had
    moved on, so only a merged pull request's head could say the work had landed."""
    root, path, head = squash_merged_then_moved_on(tmp_path)
    reader = FakeMergedPrReader(frozenset({head}))
    result = run_with(probe_for(reader, monkeypatch), root, monkeypatch)
    row = result.decided_events[0]
    assert row.facts.merged_pr_head
    assert not row.facts.content_merged
    assert not row.facts.head_on_remote
    assert row.decision.reasons == ("pr_merged_head",)
    assert row.outcome == "removed"
    assert not path.exists()
    assert reader.asked == [(["reader", "{slug}"], "owner/repo")]


def test_without_the_pull_request_evidence_the_same_tree_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The failing control: the same tree, the reader listing a different head."""
    root, path, _ = squash_merged_then_moved_on(tmp_path)
    reader = FakeMergedPrReader(frozenset({"0" * 40}))
    result = run_with(probe_for(reader, monkeypatch), root, monkeypatch)
    row = result.decided_events[0]
    assert not row.facts.merged_pr_head
    assert row.decision.reasons != ("pr_merged_head",)
    assert row.outcome != "removed"
    assert path.exists()


def test_a_failed_reader_is_a_failure_and_keeps_the_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, path, _ = squash_merged_then_moved_on(tmp_path)
    result = run_with(
        probe_for(FakeMergedPrReader(fails=True), monkeypatch), root, monkeypatch
    )
    row = result.decided_events[0]
    assert row.facts.probe_errors == ("merged_pr_read_failed",)
    assert row.decision.reasons == ("facts_unreadable",)
    assert result.completed_event.failures == 1
    assert path.exists()


def test_no_reader_command_reads_no_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, head = squash_merged_then_moved_on(tmp_path)
    reader = FakeMergedPrReader(frozenset({head}))
    probe = probe_for(reader, monkeypatch)
    items = probe.discover(command(roots=(str(root),)), NOW)
    assert not items[0].merged_pr_head
    assert reader.asked == []


def test_the_reader_lists_only_full_commit_ids_and_its_exit_is_checked() -> None:
    reader = CommandMergedPrReader()
    sha = "a" * 40
    got = reader.merged_heads(
        ["printf", "%s\\nnot-a-sha\\n%s\\n", sha, "b" * 39, "{slug}"], "owner/repo"
    )
    assert got == frozenset({sha})
    with pytest.raises(RuntimeError):
        reader.merged_heads(["false"], "owner/repo")


@pytest.mark.parametrize(
    ("updates", "reason"),
    [
        ({"head_on_remote": True}, "merged_only:work_on_remote"),
        (
            {"commits_not_on_remote": 2, "last_activity_age_hours": 100},
            "merged_only:unpushed_work_stale",
        ),
        ({"kind": Kind.ORPHAN_DIR, "orphan_empty": True}, "merged_only:orphan_empty"),
    ],
)
def test_merged_only_holds_every_other_removal_at_keep(
    updates: dict[str, object], reason: str
) -> None:
    fact = facts(**updates)
    fake = Fakes((fact,))
    result = fake.handler().handle(
        command(
            policy=ModelWorktreeReconcilePolicy(
                allowed_remote_owners=("owner",), merged_only=True
            )
        )
    )
    row = result.decided_events[0]
    assert row.decision.decision == Decision.KEEP
    assert row.decision.reasons == (reason,)
    assert row.outcome == "kept"
    assert not fake.removed
    assert not fake.pinned


@pytest.mark.parametrize(
    "updates", [{"content_merged": True}, {"merged_pr_head": True}]
)
def test_merged_only_still_removes_merged_work(updates: dict[str, object]) -> None:
    fake = Fakes((facts(**updates),))
    result = fake.handler().handle(
        command(
            policy=ModelWorktreeReconcilePolicy(
                allowed_remote_owners=("owner",), merged_only=True
            )
        )
    )
    assert result.completed_event.removed == 1
    assert len(fake.removed) == 1


def test_merged_only_takes_no_model_advice_to_remove() -> None:
    fact = facts(dirty_tracked_count=1)
    fake = Fakes((fact,))
    fake.verdicts = (
        ModelWorktreeDecisionRecord(
            path=fact.path,
            decision=Decision.PIN_AND_REMOVE,
            reasons=("model",),
        ),
    )
    result = fake.handler().handle(
        command(
            policy=ModelWorktreeReconcilePolicy(
                allowed_remote_owners=("owner",), merged_only=True
            )
        )
    )
    assert result.decided_events[0].decision.decision == Decision.NEEDS_HUMAN
    assert not fake.removed
