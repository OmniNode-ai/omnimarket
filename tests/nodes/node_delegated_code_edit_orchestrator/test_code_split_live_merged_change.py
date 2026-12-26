# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A merged change of this repository, made again by a split code job against a real model (OMN-28244 AC6, AC9).

Opt-in: CI never runs it. A lab host runs it with ``OMN_ALLOW_LIVE_LADDER=1``. The tree is the change's parent; the
model is given the names, signatures and written rules, never the merged code or its tests. The merged change's own
tests are read with ``git show`` and held outside the tree; the declared check prints only their counts. The size limit
is read from the lane's own settings store. Every turn is pinned to one backend and must be answered by the model the
limit is stored for. The test passes on what the record shows, whatever the tests' verdict is.
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import uuid
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.cli.cli_code_edit import code_edit_group
from omnimarket.handlers.code_answer_limits import CODE_ANSWER_LIMITS_OVERLAY_ID
from omnimarket.handlers.overlay_store import customer_path_settings, declared_source
from omnimarket.models.model_code_job import ModelCodeAnswerLimits

#: The backend that serves the model the stored limit was measured for.
BACKEND_ID = "local-coder"

_REPO = Path(__file__).parents[3]
_NODES = "src/omnimarket/nodes"
_INTAKE = f"{_NODES}/node_lab_fill_temporal_effect/handlers/queue_intake.py"
_GATE = f"{_NODES}/node_delegation_quality_gate_reducer/handlers"
_BLOCKS = f"{_GATE}/code_artifact_blocks.py"
_HANDLER = f"{_GATE}/handler_quality_gate.py"

#: name, signature, requirement, path, the declared names it calls
QUEUE_JOB = (
    (
        "_lines_to_put",
        "def _lines_to_put(ticket: str, brief: str, live_criteria: Collection[str]) -> str:",
        "New function. The exact lines that answer a CRITERIA-FIT refusal. The quoted criteria are "
        "_quoted(ticket, brief). Return the empty string when no line of live_criteria and no quoted line "
        "carries a criterion label (_QUOTE_LABEL matches its _norm). Otherwise return the text "
        "'; lines to put in the brief, replacing any `proves:` line: `appends-criterion: LABEL` with the "
        "first step `VERB TICKET --label LABEL --line-file <f>`' where LABEL is _next_label of the live "
        "criteria and the quoted ones together, VERB is APPEND_VERB and TICKET is the ticket. When "
        "_labelled(quoted) holds showable labels and the line is not a five whys repair (a repair is when "
        "_own_lines(brief) matches all of _KIND_CODE, _OWN_PR_NEW and _FIVE_WHYS_REPORT), add "
        "', or `proves: LABELS` cut to the labels this change proves', LABELS being those showable labels "
        "in order, without repeats, joined by a comma and a space.",
        _INTAKE,
        (),
    ),
    (
        "_criteria_fit_refusals",
        "def _criteria_fit_refusals(ticket: str, brief: str, live_criteria: Collection[str]) -> list[str]:",
        "Changed: it takes live_criteria. Its rules and refusal texts stay as they are now; each refusal it "
        "returns, from every rule including the five whys one, additionally ends with "
        "_lines_to_put(ticket, brief, live_criteria). With no refusal it returns an empty list.",
        _INTAKE,
        ("_lines_to_put",),
    ),
    (
        "intake_problems",
        "def intake_problems(ticket, pr, brief, *, ..., live_criteria: Collection[str] = (), ...) -> tuple[str, ...]:",
        "Changed: a new keyword-only parameter live_criteria: Collection[str] = () that it passes to "
        "_criteria_fit_refusals. Every other parameter and line stays as it is.",
        _INTAKE,
        ("_criteria_fit_refusals",),
    ),
    (
        "row_verdict",
        "def row_verdict(...) -> tuple[str, ...]:  # parameters unchanged",
        "Changed: it passes its own live_criteria on to intake_problems. Every other line stays as it is.",
        _INTAKE,
        ("intake_problems",),
    ),
)

FENCE_JOB = (
    (
        "_closing_fence",
        "def _closing_fence(content: str, lang: str, body_start: int) -> re.Match[str] | None:",
        "New function, with a new module constant _MARKDOWN_FENCE_CLOSE_RE that you define above it: a "
        "multi-line pattern of a whole line made of up to three spaces, three or more backticks, then only "
        "spaces or tabs and an optional carriage return. Return the match of the fence line that closes the "
        "block whose body starts at body_start, or None. That is the first such line, unless lang is in "
        "_PYTHON_FENCE_LANG_TAGS and ast.parse of the body cut there raises a SyntaxError whose msg starts "
        "with 'unterminated triple-quoted'; then take the first later fence line for which the body up to "
        "it parses, and the first one when none does.",
        _BLOCKS,
        (),
    ),
    (
        "_fenced_code_blocks",
        "def _fenced_code_blocks(content: str) -> list[tuple[int, int, str, str]]:",
        "New function, with a new module constant _MARKDOWN_FENCE_OPEN_RE that you define above it: three "
        "or more backticks, a captured language tag of letters, digits, underscore or hyphen (may be "
        "empty), the rest of the line, then the line break. Return (start, end, lang, body) for every "
        "closed fence in mixed content, in order: start is where the opening fence starts, end is where "
        "the closing match ends, lang is the lowercased tag, body is the text between the opening line and "
        "the closing match. The closing line is _closing_fence(content, lang, opening end); stop at an "
        "opening with no closing line, and search for the next opening after the previous block's end.",
        _BLOCKS,
        ("_closing_fence",),
    ),
    (
        "_extract_fenced_code_blocks",
        "def _extract_fenced_code_blocks(content: str) -> list[str]:",
        "Changed: the bodies of _fenced_code_blocks(content).",
        _BLOCKS,
        ("_fenced_code_blocks",),
    ),
    (
        "_extract_fenced_code_blocks_with_lang",
        "def _extract_fenced_code_blocks_with_lang(content: str) -> list[tuple[str, str]]:",
        "Changed: (lang, body) of each of _fenced_code_blocks(content).",
        _BLOCKS,
        ("_fenced_code_blocks",),
    ),
    (
        "_remove_fenced_code_blocks",
        "def _remove_fenced_code_blocks(content: str) -> str:",
        "Changed: the text of content outside every block of _fenced_code_blocks(content), joined and "
        "stripped.",
        _BLOCKS,
        ("_fenced_code_blocks",),
    ),
    (
        "_check_final_artifact_only",
        "def _check_final_artifact_only(content: str) -> str | None:",
        "Changed: it finds the fences with _fenced_code_blocks(content) from the module "
        "code_artifact_blocks, which returns (start, end, lang, body) tuples, in place of the "
        "_MARKDOWN_FENCE_RE matches. Add the import of _fenced_code_blocks from "
        "omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.code_artifact_blocks. Its rule "
        "about text outside the fences and between them stays as it is.",
        _HANDLER,
        ("_fenced_code_blocks",),
    ),
)

JOBS = {
    "queue": (
        "cd076275ce",
        "01ca6499c5",
        "tests/nodes/node_lab_fill_temporal_effect/test_queue_intake_row_verdict.py",
        "A CRITERIA-FIT refusal of queue-load now ends with the lines to put in the brief.",
        QUEUE_JOB,
    ),
    "fence": (
        "54b9136958",
        "595c259e39",
        "tests/unit/delegation/test_quality_gate_fence_in_string.py",
        "A fence line inside a Python triple-quoted string no longer closes its code block; closing "
        "fences of more than three backticks are accepted.",
        FENCE_JOB,
    ),
}

#: Runs the hidden tests on the tree's own source, restores the tree and prints only the counts.
_CHECK = """#!{python}
import os, shutil, subprocess, sys
from pathlib import Path

target, hidden, out = Path({tree!r}) / {test!r}, Path({hidden!r}), Path({out!r})
before = target.read_bytes() if target.exists() else None
shutil.copyfile(hidden, target)
try:
    env = dict(os.environ, PYTHONPATH={src!r}, PYTHONDONTWRITEBYTECODE="1")
    done = subprocess.run(
        [sys.executable, "-m", "pytest", {test!r}, "-q", "--no-cov", "-p", "no:cacheprovider",
         "-p", "no:randomly"], cwd={tree!r}, env=env, capture_output=True, text=True)
finally:
    target.write_bytes(before) if before is not None else target.unlink()
out.write_text(done.stdout + done.stderr)
print((done.stdout.strip().splitlines() or ["no output"])[-1])
sys.exit(done.returncode)
"""


def _git(where: Path, *argv: str) -> bytes:
    return subprocess.run(
        ["git", "-C", str(where), *argv],
        check=True,
        capture_output=True,
        env=scrub_git_location_env(os.environ),
    ).stdout


def _tree(root: Path, base: str) -> Path:
    tree = root / "tree"
    tree.mkdir()
    with tarfile.open(fileobj=io.BytesIO(_git(_REPO, "archive", base))) as archive:
        archive.extractall(tree, filter="data")
    author = ["-c", "user.name=lab", "-c", "user.email=lab@invalid"]
    _git(tree, "init", "-q")
    _git(tree, "add", "-A")
    _git(tree, *author, "commit", "-qm", "base")
    return tree


def _measured_model() -> str:
    """The one model the lane's store holds a code answer limit for; no model id is written here."""
    lane = declared_source.resolve_lane_overlay_store(os.environ)
    assert lane is not None, "no lane settings store can be named"
    document = customer_path_settings.load_store_setting(
        CODE_ANSWER_LIMITS_OVERLAY_ID,
        ModelCodeAnswerLimits,
        os.environ,
        store=lane.store,
    )
    models = [entry.model for entry in document.limits]
    assert len(models) == 1, f"expected one measured model, found {models}"
    return models[0]


@pytest.mark.live_model
@pytest.mark.kafka
@pytest.mark.timeout(2400)
@pytest.mark.skipif(
    os.environ.get("OMN_ALLOW_LIVE_LADDER") != "1",
    reason="live model job; set OMN_ALLOW_LIVE_LADDER=1 on a lab host",
)
@pytest.mark.parametrize("job_id", os.environ.get("OMN_LIVE_JOBS", "queue").split(","))
def test_live_merged_change_is_split_and_tested_on_the_joined_result(
    job_id: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The suite's per-test patches (a stand-in settings store, a stripped bus binding) are for unit tests; this
    # run reads the lane's own store and calls the deployed route.
    monkeypatch.undo()
    base, change, test_path, summary, names = JOBS[job_id]
    limit_model = _measured_model()
    tree = _tree(tmp_path, base)
    hidden, output = tmp_path / "hidden_test.py", tmp_path / "check_output.txt"
    hidden.write_bytes(_git(_REPO, "show", f"{change}:{test_path}"))
    check = tmp_path / "check.py"
    check.write_text(
        _CHECK.format(
            python=sys.executable,
            tree=str(tree),
            test=test_path,
            hidden=str(hidden),
            out=str(output),
            src=str(tree / "src"),
        ),
        encoding="utf-8",
    )
    check.chmod(0o755)
    paths = list(dict.fromkeys(item[3] for item in names))
    correlation = str(uuid.uuid4())
    parts_and_one_more = {"queue": 3, "fence": 6}[job_id]
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "correlation_id": correlation,
                "task": summary,
                "workspace_root": str(tree),
                "writable_globs": paths,
                "checks": [{"name": "tests", "argv": [sys.executable, str(check)]}],
                "max_turns": parts_and_one_more,
                "ticket": "OMN-28244",
                "code_interface": {
                    "model": limit_model,
                    "summary": summary,
                    "names": [
                        {
                            "name": name,
                            "signature": signature,
                            "requirement": requirement,
                            "node_kind": "compute",
                            "path": path,
                            "calls": list(calls),
                        }
                        for name, signature, requirement, path, calls in names
                    ],
                },
            }
        ),
        encoding="utf-8",
    )
    state = tmp_path / "state"
    argv = ["run", "--request", str(request), "--state-root", str(state)]
    argv += ["--backend-id", BACKEND_ID]
    if onex := os.environ.get("OMN_ONEX"):
        argv += ["--onex", onex]
    started = time.monotonic()
    try:
        code_edit_group.main(argv, standalone_mode=False)
    except SystemExit as ended:
        print(f"code-edit exit {ended.code}")
    seconds = round(time.monotonic() - started)

    if evidence := os.environ.get("OMN_LIVE_EVIDENCE_DIR"):
        shutil.copytree(state, Path(evidence) / job_id / "state", dirs_exist_ok=True)
        if output.exists():
            shutil.copy(output, Path(evidence) / job_id / "check_output.txt")
        (Path(evidence) / job_id / "tree.diff").write_bytes(_git(tree, "diff"))
    receipt = json.loads(
        (state / "runs" / correlation / "loop_receipt.json").read_text()
    )
    job = receipt["code_job"]
    keys = ("turn", "run_id", "ok", "model", "tokens_in", "tokens_out")
    turns = [{key: turn.get(key) for key in keys} for turn in receipt["turns"]]
    tests = output.read_text().strip().splitlines()[-1] if output.exists() else ""
    print("LIVE_RESULT " + json.dumps(receipt["result"])[:1200])
    build = Path(sys.modules[code_edit_group.callback.__module__].__file__ or "")
    print(f"LIVE_BUILD {build.relative_to(_REPO)}")
    assert build.is_relative_to(_REPO), "the run must use this checkout's code"
    print("LIVE_TURNS " + json.dumps(turns))
    print("LIVE_CODE_JOB " + json.dumps(job))
    print(f"LIVE_SECONDS {seconds}")
    print("LIVE_TESTS " + re.sub(r"\s+", " ", tests))
    print(
        "LIVE_FAILED "
        + json.dumps(
            re.findall(r"^FAILED \S+::(\S+)", output.read_text(), re.M)
            if output.exists()
            else []
        )
    )

    assert job["limit"]["state"] == "stored", job["limit"]
    assert job["fit"] == "over"
    assert job["split"]["status"] == "split"
    assert job["split"]["planned_before_turn"] == 1
    assert all(
        part["called_at_ms"] is not None
        and part["called_at_ms"] >= job["split"]["planned_at_ms"]
        for part in job["split"]["parts"]
    )
    assert {turn["model"] for turn in turns} == {limit_model}, turns
    assert job["join"]["status"] == "joined", job["join"]
    assert [item["name"] for item in job["parent_checks"]] == ["tests"]
