# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""queue-load names the target repository's commit-stage ratchets in a code line's stored brief (OMN-24650 AC5)."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.models.model_repo_commit_checks import ModelRepoCommitChecksRequest
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_repo_commit_checks_compute.container.container_repo_commit_checks_compute import (
    create_handler_repo_commit_checks,
)

SENTENCE = "these checks refuse at commit, read them before writing"
RATCHET = "overlay-root-read-ratchet"
CONFIG = Path(__file__).resolve().parents[3] / ".pre-commit-config.yaml"


def _clone(
    root: Path,
    repo: str = "omnimarket",
    config: Path = CONFIG,
    files: tuple[str, ...] = (),
) -> None:
    """A clone under the registry root whose ``origin/dev`` carries a pre-commit config, by default this repository's."""
    clone = root / repo
    clone.mkdir()
    shutil.copy(config, clone / ".pre-commit-config.yaml")
    for name in files:
        (clone / name).parent.mkdir(parents=True, exist_ok=True)
        (clone / name).write_text("x\n", encoding="utf-8")
    for argv in (
        ["init", "-q"],
        ["add", ".pre-commit-config.yaml", *files],
        ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "c"],
        ["update-ref", "refs/remotes/origin/dev", "HEAD"],
    ):
        subprocess.run(
            ["git", "-C", str(clone), *argv],
            check=True,
            env=scrub_git_location_env(os.environ),
        )
    # The base branch is what is read, never the working tree.
    (clone / ".pre-commit-config.yaml").write_text("repos: []\n", encoding="utf-8")


def _line(name: str, ticket: int, *said: str) -> str:
    brief = "\\n".join(
        [
            "Read at: 2026-12-14T19:00:00Z",
            f"ticket-criteria: OMN-{ticket}",
            "> AC1: c -- falsifier: f",
            "proves: AC1",
            *said,
        ]
    )
    return "\t".join([name, f"OMN-{ticket}", "omnimarket", "-", "-", brief, "sonnet"])


def _load(root: Path, store: InMemoryFloorStateStore, *lines: str) -> int:
    source = root / "queue.tsv"
    source.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="verb", required=True)
    for verb in fill.VERBS:
        fill.add_arguments(sub.add_parser(verb), verb)
    argv = ["queue-load", "--file", str(source), "--registry-root", str(root)]
    return fill.run_verb(parser.parse_args(argv), store=store, environ={})


def _queue(store: InMemoryFloorStateStore) -> HandlerFloorFillWorkQueue:
    return HandlerFloorFillWorkQueue(
        store=store, now=lambda: datetime.now(UTC), lease_ttl_seconds=600
    )


def _stored(store: InMemoryFloorStateStore, lane: str) -> str:
    document = _queue(store).document(lane)
    assert document is not None
    return document.split("\t")[5].replace("\\n", "\n")


def test_a_src_site_names_the_ratchet_and_an_uncovered_site_does_not(
    tmp_path: Path,
) -> None:
    _clone(tmp_path)
    store = InMemoryFloorStateStore()
    src = _line("q-src", 1, "fix-site: omnimarket@dev:src/omnimarket/a.py")
    docs = _line("q-docs", 2, "creates: omnimarket@dev:docs/a.md")
    assert _load(tmp_path, store, src, docs) == 0

    brief = _stored(store, "q-src")
    assert SENTENCE in brief
    assert f"- {RATCHET} (omnimarket@dev:src/omnimarket/a.py)" in brief
    # The config's own comment above the hook, not a copy of the check.
    assert "# OMN-27463 (RULING 2026-12-11T22:33:08Z)" in brief
    assert "check --root . --baseline" not in brief
    # Hooks of the manual stage run in CI only, so none is listed as refusing at commit.
    assert "effect-bypass-ratchet" not in brief[brief.index(SENTENCE) :]
    assert RATCHET not in _stored(store, "q-docs")
    # The stored line still reads back through the door the plan step uses.
    stored = _queue(store).document("q-src")
    assert stored is not None
    assert SENTENCE in lane_queue.parse_line(stored).brief


def test_every_comment_line_of_the_block_is_quoted(tmp_path: Path) -> None:
    """A ticket id in a hook comment sits on a quoted line, so no premise check reads it as the line's premise."""
    config = tmp_path / "config.yaml"
    config.write_text(
        "repos:\n"
        "  - repo: local\n"
        "    hooks:\n"
        "      # OMN-99999: a shrink-only count.\n"
        "      # Added by OMN-99999.\n"
        "      - id: covered\n"
        "        files: ^src/\n",
        encoding="utf-8",
    )
    _clone(tmp_path, config=config)
    store = InMemoryFloorStateStore()
    src = _line("q-src", 1, "fix-site: omnimarket@dev:src/omnimarket/a.py")
    assert _load(tmp_path, store, src) == 0

    lines = _stored(store, "q-src").splitlines()
    naming = [line for line in lines if "OMN-99999" in line]
    assert len(naming) == 2
    assert all(line.lstrip().startswith(">") for line in naming), naming
    # The hook line itself is not quoted.
    assert "- covered (omnimarket@dev:src/omnimarket/a.py)" in lines


def test_loading_the_same_line_again_adds_the_block_once(tmp_path: Path) -> None:
    _clone(tmp_path)
    store = InMemoryFloorStateStore()
    src = _line("q-src", 1, "fix-site: omnimarket@dev:src/omnimarket/a.py")
    assert _load(tmp_path, store, src) == 0
    first = _stored(store, "q-src")
    assert (
        _load(
            tmp_path, store, src.replace(src.split("\t")[5], first.replace("\n", "\\n"))
        )
        == 0
    )
    assert _stored(store, "q-src").count(SENTENCE) == 1


def test_an_unreadable_config_says_so_and_refuses_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = InMemoryFloorStateStore()
    src = _line("q-src", 1, "fix-site: omnimarket@dev:src/omnimarket/a.py")
    assert _load(tmp_path, store, src) == 0
    assert "could not be read from omnimarket@dev" in _stored(store, "q-src")
    assert '"refused": []' in capsys.readouterr().out


def test_a_read_only_line_gets_no_block(tmp_path: Path) -> None:
    _clone(tmp_path)
    store = InMemoryFloorStateStore()
    line = _line(
        "q-read",
        1,
        "kind: analysis",
        "fix-site: omnimarket@dev:src/omnimarket/a.py",
    )
    assert _load(tmp_path, store, line) == 0
    assert SENTENCE not in _stored(store, "q-read")


def test_the_compute_selects_commit_stage_ratchets_covering_the_path() -> None:
    config = """
repos:
  - repo: local
    hooks:
      # Shrink-only count.
      - id: covered
        files: ^src/
        stages: [pre-commit]
      # Shrink-only, excluded here.
      - id: excluded
        exclude: ^src/
      # Shrink-only, runs in CI only.
      - id: manual
        stages: [manual]
      # A format check.
      - id: format-only
        files: ^src/
"""
    handler = create_handler_repo_commit_checks()
    result = handler.handle(
        ModelRepoCommitChecksRequest(config_text=config, paths=("src/a.py",))
    )
    assert [(c.hook_id, c.comment) for c in result.checks] == [
        ("covered", ("# Shrink-only count.",))
    ]
    broken = handler.handle(
        ModelRepoCommitChecksRequest(config_text="repos: [", paths=("src/a.py",))
    )
    assert broken.unreadable
    assert broken.checks == ()


def test_before_writing_selects_marked_commit_and_push_hooks(tmp_path: Path) -> None:
    text = """
repos:
  - repo: local
    hooks:
      # before-writing: at commit.
      - id: marked-commit
        files: ^src/
        stages: [pre-commit]
      # A push check.
      # before-writing: at push, no pattern.
      - id: marked-push
        stages: [pre-push]
      # before-writing: other sites only.
      - id: marked-elsewhere
        files: ^docs/
      # before-writing: run by hand.
      - id: marked-manual
        stages: [manual]
      # A shrink-only count at push.
      - id: unmarked-push
        stages: [pre-push]
"""
    config = tmp_path / "config.yaml"
    config.write_text(text, encoding="utf-8")
    _clone(tmp_path, config=config)
    store = InMemoryFloorStateStore()
    src = _line("q-src", 1, "fix-site: omnimarket@dev:src/a.py")
    assert _load(tmp_path, store, src) == 0

    brief = _stored(store, "q-src")
    block = brief[brief.index(SENTENCE) :].splitlines()[2:-1]
    assert block == [
        "- marked-commit (omnimarket@dev:src/a.py)",
        "  > # before-writing: at commit.",
        "- marked-push (omnimarket@dev:src/a.py, omnimarket@dev:contracts/OMN-1.yaml)",
        "  > # A push check.",
        "  > # before-writing: at push, no pattern.",
    ]


def test_marked_hooks_of_this_repository_are_told_to_a_queued_line(
    tmp_path: Path,
) -> None:
    _clone(tmp_path)
    store = InMemoryFloorStateStore()
    line = _line(
        "q-marked",
        1,
        "creates: omnimarket@dev:src/omnimarket/nodes/node_x/contract.yaml",
        "creates: omnimarket@dev:tests/nodes/test_x.py",
        "creates: omnimarket@dev:contracts/OMN-1.yaml",
    )
    assert _load(tmp_path, store, line) == 0

    lines = _stored(store, "q-marked").splitlines()
    for hook_id in (
        "contract-lab-surface",
        "test-duration-record-check",
        "lab-boundary",
        "ticket-contract-prerequisite",
        "dod-evidence-binds-listed-criterion",
    ):
        named = [n for n, t in enumerate(lines) if t.startswith(f"- {hook_id} (")]
        assert named, f"{hook_id} is not named"
        comment = []
        for text in lines[named[0] + 1 :]:
            if not text.startswith("  > "):
                break
            comment.append(text)
        assert any(t.startswith("  > # before-writing: ") for t in comment), (
            f"{hook_id} carries no quoted marker sentence"
        )


def test_a_code_line_is_told_every_declared_ticket_contract_rule(
    tmp_path: Path,
) -> None:
    """The line declares a src/ site only; its ticket contract is written too (OMN-24650 AC11).

    Which hooks judge a ticket contract, and what each rule says, is read from this repository's config here as
    queue-load reads it, so a rule declared there and absent from the brief fails this test.
    """
    declared: dict[str, list[str]] = {}
    for repo in yaml.safe_load(CONFIG.read_text(encoding="utf-8"))["repos"]:
        for hook in repo["hooks"]:
            declared[hook["id"]] = [str(hook.get("files") or "")]
    text = CONFIG.read_text(encoding="utf-8").splitlines()
    rules: dict[str, str] = {}
    for number, line in enumerate(text):
        found = re.match(r"\s*- id: (\S+)", line)
        if not found or not declared.get(found[1], [""])[0].startswith(
            ("^contracts/OMN-", "^(contracts/OMN-")
        ):
            continue
        above = number - 1
        while above >= 0 and text[above].strip().startswith("#"):
            if text[above].strip().startswith("# before-writing:"):
                rules[found[1]] = text[above].strip()
            above -= 1
    assert {
        "dod-evidence-binds-listed-criterion",
        "ticket-contract-schema",
        "provisioning-ratchet",
    } <= set(rules)

    _clone(tmp_path)
    store = InMemoryFloorStateStore()
    src = _line("q-src", 7, "fix-site: omnimarket@dev:src/omnimarket/x.py")
    assert _load(tmp_path, store, src) == 0

    brief = _stored(store, "q-src")
    for hook_id, rule in rules.items():
        assert f"- {hook_id} (" in brief, f"{hook_id} is not named"
        assert f"  > {rule}" in brief, f"the rule of {hook_id} is absent"
    assert "omnimarket@dev:contracts/OMN-7.yaml" in brief


def _declared_contract_hooks(contract: str) -> dict[str, str]:
    """Each commit or push hook of this repository whose own ``files`` pattern singles out a ticket contract.

    Read here straight from the config, apart from the code under test, so a declared rule it drops fails the test.
    """
    elsewhere = f"x/{Path(contract).name}"
    declared: dict[str, str] = {}
    for repo in yaml.safe_load(CONFIG.read_text(encoding="utf-8"))["repos"]:
        for hook in repo["hooks"]:
            files = hook.get("files")
            if "manual" in hook.get("stages", ()) or not files:
                continue
            if re.search(files, contract) and not re.search(files, elsewhere):
                declared[hook["id"]] = files
    return declared


def _comment_of(hook_id: str) -> list[str]:
    """The comment lines directly above ``- id: <hook_id>`` in this repository's config."""
    lines = CONFIG.read_text(encoding="utf-8").splitlines()
    index = next(n for n, t in enumerate(lines) if t.strip() == f"- id: {hook_id}")
    above: list[str] = []
    while index and lines[index - 1].strip().startswith("#"):
        index -= 1
        above.insert(0, lines[index].strip())
    return above


def test_a_code_line_is_told_every_declared_contract_hook_rule(tmp_path: Path) -> None:
    """A code lane writes its ticket contract, so it is told each contract rule though its line declares source only."""
    declared = _declared_contract_hooks("contracts/OMN-1.yaml")
    assert "dod-evidence-binds-listed-criterion" in declared
    _clone(tmp_path)
    store = InMemoryFloorStateStore()
    src = _line("q-src", 1, "fix-site: omnimarket@dev:src/omnimarket/a.py")
    assert _load(tmp_path, store, src) == 0

    brief = _stored(store, "q-src")
    for hook_id in declared:
        assert f"- {hook_id} (" in brief, f"{hook_id} is absent"
        comment = _comment_of(hook_id)
        assert comment, f"{hook_id} declares no rule"
        for text in comment:
            assert f"  > {re.sub(r'(?<=[\w.-])#(?=\d)', ' #', text)}" in brief


def test_a_newly_declared_contract_hook_is_told_without_a_mark(tmp_path: Path) -> None:
    config = tmp_path / "config.yaml"
    config.write_text(
        "repos:\n"
        "  - repo: local\n"
        "    hooks:\n"
        "      # A new contract rule at commit.\n"
        "      - id: new-contract-rule\n"
        "        files: ^contracts/OMN-[0-9]+\\.yaml$\n"
        "      # A new contract rule at push.\n"
        "      - id: new-contract-push-rule\n"
        "        files: ^(src/b/|contracts/)\n"
        "        stages: [pre-push]\n"
        "      # Any YAML file, not a contract rule.\n"
        "      - id: any-yaml\n"
        "        files: \\.yaml$\n"
        "      # Run by hand.\n"
        "      - id: manual-contract-rule\n"
        "        files: ^contracts/\n"
        "        stages: [manual]\n",
        encoding="utf-8",
    )
    _clone(tmp_path, config=config)
    store = InMemoryFloorStateStore()
    src = _line("q-src", 1, "fix-site: omnimarket@dev:src/a.py")
    assert _load(tmp_path, store, src) == 0

    brief = _stored(store, "q-src")
    assert brief[brief.index(SENTENCE) :].splitlines()[2:-1] == [
        "- new-contract-rule (omnimarket@dev:contracts/OMN-1.yaml)",
        "  > # A new contract rule at commit.",
        "- new-contract-push-rule (omnimarket@dev:contracts/OMN-1.yaml)",
        "  > # A new contract rule at push.",
    ]


PROOF = "the lab proof runs these on the pushed head, before handoff"


def _proof_block(brief: str) -> str:
    block = brief[brief.index(PROOF) :]
    return block[: block.index("\n```", block.index("```text") + 7)]


def test_the_lab_proof_names_touched_node_test_folders_and_manual_ratchets(
    tmp_path: Path,
) -> None:
    """A line is told the checks a push meets that no commit runs (OMN-24650 AC12)."""
    _clone(
        tmp_path,
        files=(
            "tests/nodes/node_a/test_a.py",
            "tests/unit/nodes/node_a/test_b.py",
            "tests/nodes/node_other/test_o.py",
            "src/omnimarket/nodes/node_a/tests/test_c.py",
        ),
    )
    store = InMemoryFloorStateStore()
    src = _line(
        "q-src",
        1,
        "fix-site: omnimarket@dev:src/omnimarket/nodes/node_a/handlers/h.py",
        "creates: omnimarket@dev:src/omnimarket/nodes/node_new/contract.yaml",
    )
    assert _load(tmp_path, store, src) == 0

    block = _proof_block(_stored(store, "q-src"))
    assert "tests/nodes/node_a/" in block
    assert "tests/unit/nodes/node_a/" in block
    assert "src/omnimarket/nodes/node_a/tests/" in block
    assert "node_other" not in block
    # A node the base has no test folder for is still named.
    assert "node_new: no test folder at dev" in block
    assert "effect-bypass-ratchet" in block
    assert "--hook-stage manual" in block
    # A commit-stage hook is in the other block only.
    assert RATCHET not in block
    # No workflow file is declared, so the workflow checks are not asked for.
    assert "tests/ci" not in block
    # Every line of the block is quoted, so no intake rule reads it as the line's words.
    body = block.split("```text\n", 1)[1].splitlines()
    assert all(line.startswith(">") for line in body), body


def test_a_workflow_site_asks_for_the_required_check_tests(tmp_path: Path) -> None:
    _clone(tmp_path, files=("tests/ci/test_w.py",))
    store = InMemoryFloorStateStore()
    line = _line("q-ci", 1, "fix-site: omnimarket@dev:.github/workflows/ci.yml")
    assert _load(tmp_path, store, line) == 0

    assert "tests/ci" in _proof_block(_stored(store, "q-ci"))


def test_the_lab_proof_block_is_added_once_and_not_to_a_read_only_line(
    tmp_path: Path,
) -> None:
    _clone(tmp_path)
    store = InMemoryFloorStateStore()
    site = "fix-site: omnimarket@dev:src/omnimarket/nodes/node_a/h.py"
    src = _line("q-src", 1, site)
    read = _line("q-read", 2, "kind: analysis", site)
    assert _load(tmp_path, store, src, read) == 0
    assert PROOF not in _stored(store, "q-read")
    first = _stored(store, "q-src")
    again = src.replace(src.split("\t")[5], first.replace("\n", "\\n"))
    assert _load(tmp_path, store, again) == 0
    assert _stored(store, "q-src").count(PROOF) == 1


def test_manual_ratchets_are_read_from_the_config_given() -> None:
    config = """
repos:
  - repo: local
    hooks:
      # Shrink-only count.
      - id: manual-ratchet
        stages: [manual]
      # A format check.
      - id: manual-format
        stages: [manual]
      # Shrink-only, and it also runs at commit.
      - id: both
        stages: [pre-commit, manual]
"""
    result = create_handler_repo_commit_checks().handle(
        ModelRepoCommitChecksRequest(config_text=config, paths=("src/a.py",))
    )
    assert result.manual_ratchets == ("manual-ratchet",)
