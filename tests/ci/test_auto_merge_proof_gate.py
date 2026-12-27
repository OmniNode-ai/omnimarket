# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""auto-merge.yml arms a pull request only after the proof gate answers PROVEN at the exact head.

A pull request armed early merges itself at green and bypasses every gate: omnimarket#6765 was armed by this workflow
on open and merged with a Lab comment naming another commit. The arming path now reads the pull request's text and
changed files and asks the proof gate node; any answer but PROVEN leaves the pull request unarmed. The structural
tests pin where the gate sits; the behavioural tests run the workflow's own step script with a stub ``gh``.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_landing_proof_gate_compute.adapters.policy import (
    load_policy,
)
from omnimarket.nodes.node_landing_proof_gate_compute.handlers.handler_landing_proof_gate import (
    HandlerLandingProofGate,
)
from omnimarket.nodes.node_landing_proof_gate_compute.models.model_proof_gate import (
    EnumProofAnswer,
    EnumProofCode,
    ModelLedgerNotice,
    ModelProofGateRequest,
    ModelProofText,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
_PAGES = ROOT / "tests" / "fixtures" / "proof_gate" / "auto_merge_pr_pages.json"
_WORKFLOW = ROOT / ".github" / "workflows" / "auto-merge.yml"
HEAD = "a" * 40
OTHER = "b" * 40
AUTHOR = "change-author"
WRITER = "write-login"
CODE = "src/omnimarket/nodes/node_x/handlers/handler_x.py"

PROVEN = "steps.proof_gate.outputs.proven == 'true'"


def _steps() -> list[dict[str, Any]]:
    data = yaml.safe_load(_WORKFLOW.read_text())
    steps: list[dict[str, Any]] = data["jobs"]["auto-merge"]["steps"]
    return steps


def _named(name: str) -> dict[str, Any]:
    found = [s for s in _steps() if s.get("name") == name]
    assert len(found) == 1, name
    return found[0]


def _index(step_id: str) -> int:
    return next(i for i, s in enumerate(_steps()) if s.get("id") == step_id)


def test_a_proof_gate_step_exists_and_runs_before_arming() -> None:
    gate = _index("proof_gate")
    assert gate > _index("hold_gate")
    arm = next(
        i for i, s in enumerate(_steps()) if s.get("name") == "Enable auto-merge"
    )
    assert gate < arm


def test_arming_needs_the_gate_to_answer_proven() -> None:
    assert PROVEN in str(_named("Enable auto-merge")["if"])
    assert PROVEN in str(_named("Refuse feature-base auto-merge")["if"])


def test_enqueueing_needs_the_gate_to_answer_proven() -> None:
    enqueue = next(s for s in _steps() if "Enqueue armed PR" in str(s.get("name")))
    assert enqueue["env"]["PROVEN"] == "${{ steps.proof_gate.outputs.proven }}"
    run = str(enqueue["run"])
    assert run.index('if [ "$PROVEN" != "true" ]') < run.index("OWNER=")


@pytest.mark.parametrize("proven", ["false", ""])
def test_the_enqueue_step_does_nothing_unless_proven(
    tmp_path: Path, proven: str
) -> None:
    stub_dir = tmp_path / "stub"
    stub_dir.mkdir()
    gh = stub_dir / "gh"
    gh.write_text(STUB)
    gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
    enqueue = next(s for s in _steps() if "Enqueue armed PR" in str(s.get("name")))
    script = tmp_path / "enqueue.sh"
    script.write_text(str(enqueue["run"]))
    env = {
        **os.environ,
        "PATH": f"{stub_dir}{os.pathsep}{os.environ['PATH']}",
        "STUB_DIR": str(stub_dir),
        "GH_REPO": "OmniNode-ai/omnimarket",
        "PR": "6765",
        "PROVEN": proven,
    }
    done = subprocess.run(
        ["bash", str(script)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        cwd=ROOT,
    )
    assert done.returncode == 0, done.stderr  # the stub gh exits 9 on any call
    assert "not enqueued" in done.stdout


def test_the_gate_step_asks_the_node_at_the_live_head() -> None:
    run = str(next(s for s in _steps() if s.get("id") == "proof_gate")["run"])
    assert "omnimarket.nodes.node_landing_proof_gate_compute" in run
    assert "headRefOid" in run
    assert "--pr-text-file" in run


def test_the_existing_guards_are_unchanged() -> None:
    arm = str(_named("Enable auto-merge")["if"])
    assert "steps.hold_gate.outputs.hold == 'false'" in arm
    assert "steps.resolve.outputs.skip != 'true'" in arm
    hold = next(s for s in _steps() if s.get("id") == "hold_gate")
    assert "steps.resolve.outputs.actor ==" in str(hold["if"])
    gate = next(s for s in _steps() if s.get("id") == "proof_gate")
    assert "steps.hold_gate.outputs.hold == 'false'" in str(gate["if"])
    assert "steps.resolve.outputs.skip != 'true'" in str(gate["if"])
    base = _named("Refuse feature-base auto-merge")
    assert "steps.hold_gate.outputs.hold == 'false'" in str(base["if"])
    enqueue = next(s for s in _steps() if "Enqueue armed PR" in str(s.get("name")))
    assert "steps.hold_gate.outputs.hold != 'true'" in str(enqueue["if"])
    assert "steps.resolve.outputs.actor ==" in str(enqueue["if"])


# behaviour: the step's own script, with a stub gh ----------------------------------------------------------------
STUB = """#!/usr/bin/env bash
# a stand-in for gh: answers from files named by STUB_DIR
case "$*" in
  *"api graphql --paginate"*) cat "$STUB_DIR/pages.json" ;;
  # the narrower reads gh also answers; they name no author
  *"--json headRefOid,baseRefName"*) cat "$STUB_DIR/view.json" ;;
  *"--json body,comments"*) cat "$STUB_DIR/text.json" ;;
  *"pr view"*"--json headRefOid"*) cat "$STUB_DIR/head_after.txt" ;;
  *"/files"*) cat "$STUB_DIR/files.txt" ;;
  *) echo "unexpected gh call: $*" >&2; exit 9 ;;
esac
"""


def _stub(tmp_path: Path, script: str) -> Path:
    stub_dir = tmp_path / "stub"
    stub_dir.mkdir()
    gh = stub_dir / "gh"
    gh.write_text(script)
    gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
    return stub_dir


def _bash(
    tmp_path: Path, step_script: str, stub_dir: Path, **env: str
) -> tuple[subprocess.CompletedProcess[str], dict[str, str]]:
    script = tmp_path / "step.sh"
    script.write_text(step_script)
    out = tmp_path / "github_output"
    out.write_text("")
    done = subprocess.run(
        ["bash", str(script)],
        env={
            **os.environ,
            "PATH": f"{stub_dir}{os.pathsep}{os.environ['PATH']}",
            "STUB_DIR": str(stub_dir),
            "GITHUB_OUTPUT": str(out),
            "PR": "6765",
            "REPO": "OmniNode-ai/omnimarket",
            "GH_REPO": "OmniNode-ai/omnimarket",
            "GH_TOKEN": "unused",
            "RUNNER_TEMP": str(tmp_path),
            "PYTHONPATH": str(ROOT / "src"),
            **env,
        },
        capture_output=True,
        text=True,
        check=False,
        cwd=ROOT,
    )
    lines = out.read_text().splitlines()
    return done, dict(ln.split("=", 1) for ln in lines if "=" in ln)


def _page(
    comments: list[tuple[str | None, str]],
    *,
    head: str = HEAD,
    author: str | None = AUTHOR,
    fork: bool | None = False,
    total: int | None = None,
    has_next: bool = False,
) -> dict[str, Any]:
    nodes = [
        {"author": None if who is None else {"login": who}, "body": body}
        for who, body in comments
    ]
    return {
        "data": {
            "repository": {
                "pullRequest": {
                    "headRefOid": head,
                    "baseRefName": "dev",
                    "isCrossRepository": fork,
                    "body": "",
                    "author": None if author is None else {"login": author},
                    "comments": {
                        "totalCount": len(nodes) if total is None else total,
                        "pageInfo": {"hasNextPage": has_next, "endCursor": "c"},
                        "nodes": nodes,
                    },
                }
            }
        }
    }


def _run_pages(
    tmp_path: Path, pages: str, *, files: list[str], head_after: str = HEAD
) -> tuple[str, dict[str, str]]:
    stub_dir = _stub(tmp_path, STUB)
    (stub_dir / "pages.json").write_text(pages)
    docs = [
        json.loads(doc)["data"]["repository"]["pullRequest"]
        for doc in pages.replace('}{"data"', '}\n{"data"').splitlines()
    ]
    (stub_dir / "view.json").write_text(
        json.dumps({"headRefOid": docs[0]["headRefOid"], "baseRefName": "dev"})
    )
    (stub_dir / "text.json").write_text(
        json.dumps(
            {
                "body": docs[0]["body"],
                "comments": [
                    node["body"] for d in docs for node in d["comments"]["nodes"]
                ],
            }
        )
    )
    (stub_dir / "head_after.txt").write_text(head_after + "\n")
    (stub_dir / "files.txt").write_text("\n".join(files) + "\n")
    step = str(next(s for s in _steps() if s.get("id") == "proof_gate")["run"])
    done, outputs = _bash(tmp_path, step, stub_dir)
    assert done.returncode == 0, done.stderr
    return done.stdout, outputs


def _run_gate(
    tmp_path: Path,
    comments: list[tuple[str | None, str]],
    *,
    files: list[str] | None = None,
    head_after: str = HEAD,
    **page: Any,
) -> tuple[str, dict[str, str]]:
    return _run_pages(
        tmp_path,
        json.dumps(_page(comments, **page)),
        files=files or [CODE],
        head_after=head_after,
    )


PASSED = f"Lab: head={HEAD} exit 0"
FAILED = f"Lab: head={HEAD} exit 1"


def test_control_a_lab_line_by_the_author_arms_and_hands_on_the_head(
    tmp_path: Path,
) -> None:
    _, got = _run_gate(tmp_path, [(AUTHOR, PASSED)])
    assert got == {"proven": "true", "head": HEAD}


def test_control_recorded_output_over_two_pages_keeps_each_author(
    tmp_path: Path,
) -> None:
    _, got = _run_pages(tmp_path, _PAGES.read_text(), files=[CODE])
    assert got == {"proven": "true", "head": HEAD}
    handed = json.loads((tmp_path / "pr_text.json").read_text())
    assert handed["author"] == AUTHOR
    assert handed["is_cross_repository"] is False
    assert [c["author"] for c in handed["comments"]] == [
        AUTHOR,
        "review-bot",
        None,
        "Change-Author",
    ]


def test_a_lab_line_by_another_author_does_not_arm(tmp_path: Path) -> None:
    _, got = _run_gate(tmp_path, [("someone-else", PASSED)])
    assert got == {"proven": "false"}


def test_a_proof_by_the_write_login_of_another_author_is_none_here(
    tmp_path: Path,
) -> None:
    out, got = _run_gate(tmp_path, [(WRITER, PASSED)])
    assert got == {"proven": "false"}
    assert "lab_line_missing" in out


@pytest.mark.parametrize("author", [None, ""])
def test_a_change_with_no_author_is_unread_even_for_documents(
    tmp_path: Path, author: str | None
) -> None:
    out, got = _run_gate(tmp_path, [], files=["docs/a.md"], author=author)
    assert got == {"proven": "false"}
    assert "proof_unreadable" in out


def test_an_unknown_fork_state_of_the_author_is_unread_for_documents(
    tmp_path: Path,
) -> None:
    out, got = _run_gate(tmp_path, [], files=["docs/a.md"], fork=None)
    assert got == {"proven": "false"}
    assert "proof_unreadable" in out


@pytest.mark.parametrize("files", [[CODE], ["docs/a.md"]])
def test_a_change_from_a_fork_is_named_and_does_not_arm(
    tmp_path: Path, files: list[str]
) -> None:
    out, got = _run_gate(tmp_path, [(AUTHOR, PASSED)], files=files, fork=True)
    assert got == {"proven": "false"}
    assert "comes from a fork" in out


@pytest.mark.parametrize(
    "page",
    [{"total": 2}, {"has_next": True}],
    ids=["fewer_than_the_total", "a_page_left"],
)
def test_a_partial_read_that_leaves_out_a_later_failure_is_unread(
    tmp_path: Path, page: dict[str, Any]
) -> None:
    out, got = _run_gate(tmp_path, [(AUTHOR, PASSED)], **page)
    assert got == {"proven": "false"}
    assert "not shown complete" in out


def test_pages_that_name_two_heads_are_unread(tmp_path: Path) -> None:
    first = _page([(AUTHOR, PASSED)], total=1, has_next=True)
    second = _page([], head=OTHER, total=1)
    out, got = _run_pages(
        tmp_path, json.dumps(first) + json.dumps(second), files=[CODE]
    )
    assert got == {"proven": "false"}
    assert "not shown complete" in out


def test_a_head_that_moves_while_the_files_are_read_does_not_arm(
    tmp_path: Path,
) -> None:
    # the files listed are documents, taken from a head that is not the one read
    out, got = _run_gate(tmp_path, [], files=["docs/a.md"], head_after=OTHER)
    assert got == {"proven": "false"}
    assert "the head moved" in out


def test_a_lab_line_naming_another_commit_does_not_arm(tmp_path: Path) -> None:
    _, got = _run_gate(tmp_path, [(AUTHOR, f"Lab: head={OTHER}")])
    assert got == {"proven": "false"}


def test_no_lab_line_does_not_arm(tmp_path: Path) -> None:
    _, got = _run_gate(tmp_path, [(AUTHOR, "looks fine")])
    assert got == {"proven": "false"}


def test_control_a_documentation_only_change_arms_without_a_lab_line(
    tmp_path: Path,
) -> None:
    _, got = _run_gate(tmp_path, [], files=["docs/guide.md"])
    assert got == {"proven": "true", "head": HEAD}


# the two arming operations demand the proved head ----------------------------------------------------------------
ARM_STUB = r"""#!/usr/bin/env bash
# GitHub as far as the arming steps see it: it refuses a head that is not the live one
live="$(cat "$STUB_DIR/live_head")"
case "$*" in
  *"--json autoMergeRequest"*) echo false ;;
  "pr merge"*)
    case "$*" in
      *"--match-head-commit $live"*) touch "$STUB_DIR/armed" ;;
      *"--match-head-commit"*) echo "Head branch was modified" >&2; exit 1 ;;
      *) touch "$STUB_DIR/armed" ;;
    esac ;;
  *"repo view"*) echo dev ;;
  *"/protection/"*) echo false ;;
  *enqueuePullRequest*)
    case "$*" in
      *"expectedHeadOid"*"head=$live"*) touch "$STUB_DIR/queued" ;;
      *"expectedHeadOid"*) echo "Head branch was modified" >&2; exit 1 ;;
      *) touch "$STUB_DIR/queued" ;;
    esac ;;
  *isInMergeQueue*)
    queued=false; [ -f "$STUB_DIR/queued" ] && queued=true
    echo "{\"isInMergeQueue\": $queued, \"mergeStateStatus\": \"CLEAN\"}" ;;
  *"{id}"*) echo PR_node_id ;;
  *) echo "unexpected gh call: $*" >&2; exit 9 ;;
esac
"""


def _arm(
    tmp_path: Path, step_name: str, *, proved: str, live: str
) -> tuple[subprocess.CompletedProcess[str], Path]:
    stub_dir = _stub(tmp_path, ARM_STUB)
    (stub_dir / "live_head").write_text(live)
    step = next(s for s in _steps() if step_name in str(s.get("name")))
    assert step["env"]["PROVED_HEAD"] == "${{ steps.proof_gate.outputs.head }}"
    done, _ = _bash(
        tmp_path, str(step["run"]), stub_dir, PROVEN="true", PROVED_HEAD=proved
    )
    return done, stub_dir


@pytest.mark.parametrize(
    ("step_name", "mark"),
    [("Enable auto-merge", "armed"), ("Enqueue armed PR", "queued")],
)
def test_control_arming_at_the_proved_head_goes_through(
    tmp_path: Path, step_name: str, mark: str
) -> None:
    done, stub_dir = _arm(tmp_path, step_name, proved=HEAD, live=HEAD)
    assert done.returncode == 0, done.stdout + done.stderr
    assert (stub_dir / mark).exists()


@pytest.mark.parametrize(
    ("step_name", "mark"),
    [("Enable auto-merge", "armed"), ("Enqueue armed PR", "queued")],
)
def test_a_new_head_between_proof_and_arming_is_not_armed(
    tmp_path: Path, step_name: str, mark: str
) -> None:
    done, stub_dir = _arm(tmp_path, step_name, proved=HEAD, live=OTHER)
    assert done.returncode != 0
    assert HEAD in done.stdout
    assert not (stub_dir / mark).exists()


@pytest.mark.parametrize(
    ("step_name", "mark"),
    [("Enable auto-merge", "armed"), ("Enqueue armed PR", "queued")],
)
def test_no_proved_head_arms_nothing(tmp_path: Path, step_name: str, mark: str) -> None:
    done, stub_dir = _arm(tmp_path, step_name, proved="", live=HEAD)
    assert done.returncode == 0, done.stderr
    assert not (stub_dir / mark).exists()


# the way by an equal patch ---------------------------------------------------------------------------------------
def _proof_text(
    comments: list[tuple[str, str]], *, body: str = "", path: str = CODE
) -> ModelProofText:
    """The reader's answer in the shape the model declares; the author goes where the model holds one."""
    with_author = "author" in ModelProofText.model_fields
    fields: dict[str, Any] = {"body": body, "files": (path,)}
    if with_author:
        fields |= {"author": AUTHOR, "is_cross_repository": False}
    fields["comments"] = tuple(
        {"author": who, "body": text} if with_author else text for who, text in comments
    )
    return ModelProofText.model_validate(fields)


class _Text:
    def __init__(self, text: ModelProofText) -> None:
        self._text = text

    def read(
        self, repo: str, number: int, base: str, head: str
    ) -> ModelProofText | None:
        return self._text


class _NoNotice:
    def open_notices(
        self, repo: str, number: int
    ) -> tuple[ModelLedgerNotice, ...] | None:
        return ()


class _EveryPatchIsTheSame:
    def patch_id(self, repo: str, base: str, sha: str) -> str | None:
        return "one-id"


def _gate(text: ModelProofText) -> Any:
    return HandlerLandingProofGate(
        load_policy(), _Text(text), _NoNotice(), _EveryPatchIsTheSame()
    ).handle(ModelProofGateRequest(repo="omnimarket", number=1, base="dev", head=HEAD))


def _gate_over(comments: list[str]) -> Any:
    return _gate(_proof_text([(AUTHOR, c) for c in comments]))


@pytest.mark.parametrize(
    "comments",
    [
        [FAILED],
        [f"Lab: head={OTHER} exit 0", FAILED],
        [FAILED, f"Lab: head={OTHER} exit 0"],
        [f"Lab: head={HEAD[:7]} exit 1"],
    ],
)
def test_the_present_head_is_not_a_patch_twin(comments: list[str]) -> None:
    got = _gate_over(comments)
    assert got.answer is EnumProofAnswer.DRAFT
    assert [r.code for r in got.reasons] == [EnumProofCode.LAB_RUN_FAILED]


def test_control_the_present_head_is_not_a_patch_twin_of_other_commits() -> None:
    got = _gate_over([f"Lab: head={OTHER} exit 0"])
    assert got.proof == "patch_id"


def test_the_present_head_is_not_a_patch_twin_nor_is_a_failed_line_one() -> None:
    got = _gate_over([f"Lab: head={OTHER} exit 1"])
    assert got.answer is EnumProofAnswer.DRAFT
    assert got.proof == ""


def test_a_known_answer_supplied_by_another_author_does_not_count() -> None:
    got = _gate(
        _proof_text(
            [("someone-else", "Known good passed.\nKnown bad failed.")],
            body=PASSED,
            path="src/omnimarket/nodes/node_x/handlers/handler_gate.py",
        )
    )
    assert [r.code for r in got.reasons] == [
        EnumProofCode.KNOWN_GOOD_MISSING,
        EnumProofCode.KNOWN_BAD_MISSING,
    ]


@pytest.mark.parametrize(
    "raw",
    [
        {"body": "", "comments": [], "files": ["docs/a.md"]},
        {"body": PASSED, "comments": [PASSED], "files": ["docs/a.md"]},
    ],
)
def test_input_without_the_author_is_unread_and_arms_nothing(
    tmp_path: Path, raw: dict[str, Any]
) -> None:
    from omnimarket.nodes.node_landing_proof_gate_compute.runtime_landing_proof_gate import (
        main,
    )

    path = tmp_path / "old.json"
    path.write_text(json.dumps(raw))
    argv = ["--repo", "omnimarket", "--number", "1", "--base", "dev", "--head", HEAD]
    assert main([*argv, "--pr-text-file", str(path), "--no-ledger"]) == 1
