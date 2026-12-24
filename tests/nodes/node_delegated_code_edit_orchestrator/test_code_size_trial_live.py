# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""How large a code job a lab model gets right: real merged changes run whole and in parts (OMN-28282).

The six changes are frozen in ``size_trial_changes.json``: the parent commit, the writable product files, the test
files of the merge commit, the task and the names to write. The model sees the parent tree and those tests, never the
merged product code. Each run goes through ``onex code-edit run`` on the deployed delegate route; after it ends this
module restores the frozen tests and runs them itself, and that result alone decides right or wrong.

The limit rule, fixed before the first run:

* A row is *answered* unless the loop wrote no receipt, ended ``delegate_failed`` or ``infra_error``, stopped on its
  wall budget, or got no usable reply. An unanswered row says nothing about right or wrong; it stays a row and the run
  is repeated, at most twice for each change and way. A loop that used its turn cap answered, and is wrong.
* A row belongs to a model only when every usable reply in it came from that model.
* For each model, only answered whole runs count. A change has a verdict after three of them and passes when at least
  two of its first three passed the frozen tests.
* The limit is the largest expected answer size at which every frozen change of that size or smaller passes. A change
  with no verdict keeps the limit below its size. If no size qualifies the limit is none.
* Beside the limit, the unanswered runs at each size are counted: a bound set by the server, not by the model.

Opt-in: ``OMN_ALLOW_LIVE_LADDER=1`` on a lab host. ``OMN_SIZE_TRIAL_CHANGES`` (default ``c1,c2``) selects changes,
``OMN_SIZE_TRIAL_ROOT`` keeps the trees and their environments between sessions, and ``OMN_SIZE_TRIAL_ROWS`` names the
row file (default ``size_trial_rows.jsonl`` beside this module). Rows already in that file count, so a rerun continues.
At most two changes run side by side, one run each.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
CHANGES_FILE = HERE / "size_trial_changes.json"

#: The model name each job declares; it keys the run-local limit and pins no route.
LIMIT_MODEL = "size-trial"
#: A run-local limit no job reaches, and one that puts every declared name in its own part. Test data.
WHOLE_LIMIT = 10**9
PARTS_LIMIT = 1
ANSWERED_RUNS = 3
MAX_REPEATS = 2
MAX_TURNS = 8
LOOP_WALL_SECONDS = 900
RUN_TIMEOUT_SECONDS = 1500

#: The host's own environment, read at import (the pattern of test_code_split_live_job.py).
_HOST_ENVIRON = dict(os.environ)


def load_changes() -> list[dict[str, Any]]:
    changes: list[dict[str, Any]] = json.loads(CHANGES_FILE.read_text())["changes"]
    return changes


def expected_tokens(change: Mapping[str, Any]) -> int:
    from omnimarket.nodes.node_routing_complexity_compute.handlers.code_size import (
        packaged_size_rule,
    )

    return len(change["names"]) * int(
        str(packaged_size_rule()["tokens_per_declared_name"])
    )


def limit_for_model(
    rows: list[dict[str, Any]], sizes: Mapping[str, int], model: str
) -> int | None:
    """The limit rule of the module docstring."""
    answered: dict[str, list[dict[str, Any]]] = {}
    for row in sorted(rows, key=lambda item: int(item["run"])):
        if row["way"] == "whole" and row["answered"] and row["model"] == model:
            answered.setdefault(row["change"], []).append(row)

    def passes(change: str) -> bool:
        counted = answered.get(change, [])[:ANSWERED_RUNS]
        return len(counted) == ANSWERED_RUNS and sum(r["passed"] for r in counted) >= 2

    limit: int | None = None
    for size in sorted(set(sizes.values())):
        if not all(passes(change) for change, held in sizes.items() if held == size):
            break
        limit = size
    return limit


def outcome_of(
    receipt: dict[str, Any] | None, turn_meta: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    """What a loop receipt says about one run; it never says whether the code is right."""
    if receipt is None:
        return {
            "loop_status": "no_receipt",
            "turns": [],
            "turns_used": 0,
            "models": [],
            "answered": False,
            "reason": "no receipt",
        }

    status: str = receipt["result"]["status"]
    detail: str = receipt["result"]["detail"]

    turns: list[dict[str, Any]] = []
    for t in receipt["turns"]:
        meta = turn_meta.get(t["run_id"], {})
        turns.append(
            {
                "turn": t["turn"],
                "run_id": t["run_id"],
                "model": t["model"] or meta.get("model", ""),
                "backend": meta.get("backend", ""),
                "answer_tokens": t["tokens_out"],
                "seconds": meta.get("seconds"),
                "ok": t["ok"],
            }
        )

    models = sorted({t["model"] for t in turns if t["ok"] and t["model"]})
    answered = (
        status not in ("delegate_failed", "infra_error")
        and "wall budget" not in detail
        and any(t["ok"] for t in turns)
    )
    reason = "" if answered else (detail if detail else "no receipt")

    return {
        "loop_status": status,
        "turns": turns,
        "turns_used": len(turns),
        "models": models,
        "answered": answered,
        "reason": reason,
    }


# --- trees ---------------------------------------------------------------


def _run(
    argv: list[str], cwd: Path, **options: Any
) -> subprocess.CompletedProcess[str]:
    env = scrub_git_location_env(options.pop("env", _HOST_ENVIRON))
    env.pop("VIRTUAL_ENV", None)
    env.pop("PYTHONPATH", None)
    return subprocess.run(
        argv, cwd=cwd, env=env, capture_output=True, text=True, check=False, **options
    )


def _checked(argv: list[str], cwd: Path) -> str:
    done = _run(argv, cwd)
    if done.returncode != 0:
        raise RuntimeError(f"{argv[:4]} exited {done.returncode}: {done.stderr[-800:]}")
    return done.stdout


def _show(commit: str, path: str) -> str:
    return _checked(["git", "-C", str(REPO), "show", f"{commit}:{path}"], REPO)


def lay_tests(change: Mapping[str, Any], tree: Path) -> None:
    """The frozen test files of the merge commit, written over whatever is there."""
    for path in change["test_files"]:
        (tree / path).parent.mkdir(parents=True, exist_ok=True)
        (tree / path).write_text(_show(change["merge"], path), encoding="utf-8")


def build_tree(change: Mapping[str, Any], root: Path) -> Path:
    """A repository of the parent tree with the frozen tests, and its environment; built once."""
    tree = root / change["id"]
    ready = root / f"{change['id']}.ready"
    if ready.exists():
        return tree
    tree.mkdir(parents=True)
    archive = root / f"{change['id']}.tar"
    _checked(
        ["git", "-C", str(REPO), "archive", "-o", str(archive), change["parent"]], REPO
    )
    _checked(["tar", "-xf", str(archive), "-C", str(tree)], root)
    archive.unlink()
    lay_tests(change, tree)
    author = ["-c", "user.name=lab", "-c", "user.email=lab@invalid"]
    for argv in (["init", "-q"], ["add", "-A"], [*author, "commit", "-qm", "base"]):
        _checked(["git", *argv], tree)
    _checked(["uv", "sync", "--all-extras", "--frozen", "-q"], tree)
    ready.touch()
    return tree


def reset_tree(tree: Path) -> None:
    """Back to the base commit; the ignored environment stays."""
    _checked(["git", "reset", "-q", "--hard", "HEAD"], tree)
    _checked(["git", "clean", "-qfd"], tree)


def check_argv(change: Mapping[str, Any], tree: Path) -> list[str]:
    python = str(tree / ".venv/bin/python")
    return [
        python,
        "-m",
        "pytest",
        *change["test_files"],
        "-q",
        "-p",
        "no:cacheprovider",
    ]


def run_frozen_tests(change: Mapping[str, Any], tree: Path) -> tuple[bool, str]:
    lay_tests(change, tree)
    done = _run(check_argv(change, tree), tree, timeout=600)
    tail = (done.stdout + done.stderr)[-1500:].replace(str(tree), "<tree>")
    return done.returncode == 0, tail


# --- one run -------------------------------------------------------------


def request_for(
    change: Mapping[str, Any], tree: Path, correlation: str
) -> dict[str, Any]:
    names = "\n".join(
        f"- {n['name']} in {n['path']}\n  signature: {n['signature']}\n"
        f"  requirement: {n['requirement']}"
        for n in change["names"]
    )
    return {
        "correlation_id": correlation,
        "task": f"{change['task']}\n\nFunctions to write:\n{names}\n\n"
        f"These tests decide: {' '.join(change['test_files'])}.",
        "workspace_root": str(tree),
        "writable_globs": change["product_files"],
        "context_paths": [*change["product_files"], *change["test_files"]],
        "checks": [
            {
                "name": "tests",
                "argv": check_argv(change, tree),
                "targets": change["test_files"],
            }
        ],
        "max_turns": MAX_TURNS,
        "wall_budget_seconds": LOOP_WALL_SECONDS,
        "ticket": "OMN-28282",
        "traffic_class": "synthetic",
        "source_surface": "code-size-trial",
        "code_interface": {
            "model": LIMIT_MODEL,
            "summary": change["task"],
            "names": change["names"],
        },
    }


def _turn_meta(state: Path, run_ids: list[str]) -> dict[str, dict[str, Any]]:
    meta: dict[str, dict[str, Any]] = {}
    for run_id in filter(None, run_ids):
        path = state / "runs" / run_id / "receipt.json"
        if not path.is_file():
            continue
        saved = json.loads(path.read_text())
        inner = saved.get("receipt") or {}
        millis = inner.get("duration_ms")
        meta[run_id] = {
            "backend": saved.get("backend_id") or "",
            "model": saved.get("model") or "",
            "seconds": None if millis is None else round(millis / 1000, 1),
        }
    return meta


def one_run(
    change: Mapping[str, Any], way: str, run: int, tree: Path, work: Path
) -> dict[str, Any]:
    """One loop over a clean tree, then the frozen tests; returns its row."""
    reset_tree(tree)
    correlation = str(uuid.uuid4())
    state = work / "state" / f"{change['id']}-{way}-{run}-{correlation[:8]}"
    state.mkdir(parents=True)
    request = state / "request.json"
    request.write_text(json.dumps(request_for(change, tree, correlation)))
    limit = WHOLE_LIMIT if way == "whole" else PARTS_LIMIT
    started = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    clock = time.monotonic()
    crash = ""
    argv = [sys.executable, str(Path(__file__).resolve()), str(request), str(state)]
    try:
        done = _run([*argv, str(limit)], REPO, timeout=RUN_TIMEOUT_SECONDS)
        (state / "loop.log").write_text(done.stdout + done.stderr)
    except subprocess.TimeoutExpired:
        crash = f"run ran past {RUN_TIMEOUT_SECONDS} s"
    path = state / "runs" / correlation / "loop_receipt.json"
    receipt = json.loads(path.read_text()) if path.is_file() else None
    turns = (receipt or {}).get("turns", [])
    outcome = outcome_of(receipt, _turn_meta(state, [t["run_id"] for t in turns]))
    if crash:
        outcome.update(answered=False, reason=crash)
    passed, tail = run_frozen_tests(change, tree)
    (state / "frozen_tests.txt").write_text(tail)
    job = (receipt or {}).get("code_job") or {}
    loop_passed = outcome["loop_status"] == "accepted"
    return {
        "change": change["id"],
        "merge": change["merge"][:10],
        "added_lines": change["added_product_lines"],
        "way": way,
        "run": run,
        "started": started,
        "seconds": round(time.monotonic() - clock, 1),
        "expected_answer_tokens": expected_tokens(change),
        "split": (job.get("split") or {}).get("status"),
        "join": (job.get("join") or {}).get("status"),
        "model": "+".join(outcome["models"]) or "none-answered",
        "frozen_tests": "pass" if passed else "fail",
        "passed": passed,
        "loop_disagrees": loop_passed != passed,
        "delegate_run_ids": [t["run_id"] for t in outcome["turns"] if t["run_id"]],
        **outcome,
    }


# --- the trial -----------------------------------------------------------


def run_trial(changes: list[dict[str, Any]], root: Path, rows_file: Path) -> None:
    lock = threading.Lock()

    def held() -> list[dict[str, Any]]:
        if not rows_file.exists():
            return []
        return [json.loads(line) for line in rows_file.read_text().splitlines() if line]

    def run_change(change: dict[str, Any]) -> None:
        tree = build_tree(change, root)
        while True:
            with lock:
                mine = [r for r in held() if r["change"] == change["id"]]
            wanted = []
            for way in ("whole", "parts"):
                done = [r for r in mine if r["way"] == way]
                answered = sum(r["answered"] for r in done)
                if answered < ANSWERED_RUNS and len(done) < ANSWERED_RUNS + MAX_REPEATS:
                    wanted.append((len(done), way))
            if not wanted:
                return
            count, way = min(wanted, key=lambda item: item[0])
            row = one_run(change, way, count + 1, tree, root)
            with lock, rows_file.open("a") as sink:
                sink.write(json.dumps(row, sort_keys=True) + "\n")

    with ThreadPoolExecutor(max_workers=2) as pool:
        for future in [pool.submit(run_change, change) for change in changes]:
            future.result()


def _loop_child(request: str, state: str, limit: int) -> None:
    """``onex code-edit run`` with the limit held in a store of this process only."""
    from omnimarket.cli.cli_code_edit import code_edit_group
    from omnimarket.handlers.overlay_store import customer_path_settings
    from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore

    store = InMemoryOverlayStore()

    async def read_current(overlay_id: str) -> Mapping[str, object] | None:
        entry = {"model": LIMIT_MODEL, "expected_answer_tokens": limit}
        return {"document": {"limits": [entry]}}

    store.read_current = read_current  # type: ignore[method-assign]
    declared = customer_path_settings.declared_store_from_inputs
    customer_path_settings.declared_store_from_inputs = lambda overlay_id, environ: (
        store
        if overlay_id == "code_answer_size_limits"
        else declared(overlay_id, environ)
    )
    code_edit_group.main(
        ["run", "--request", request, "--state-root", state], standalone_mode=False
    )


# --- tests ---------------------------------------------------------------


def _rows(change: str, *passed: bool) -> list[dict[str, Any]]:
    return [
        {
            "change": change,
            "way": "whole",
            "model": "m",
            "answered": True,
            "passed": p,
            "run": i,
        }
        for i, p in enumerate(passed)
    ]


@pytest.mark.unit
def test_the_limit_stops_below_the_first_size_without_a_passing_verdict() -> None:
    sizes = {"a": 610, "b": 1220, "c": 1220}
    rows = _rows("a", True, True, False) + _rows("b", True, True, True)
    assert limit_for_model(rows, sizes, "m") == 610
    assert limit_for_model(rows + _rows("c", True, False, True), sizes, "m") == 1220
    assert limit_for_model(_rows("a", True, False, False), sizes, "m") is None
    assert limit_for_model(_rows("a", True, True), sizes, "m") is None


@pytest.mark.unit
def test_a_run_that_ran_out_of_time_is_unanswered_and_names_its_reason() -> None:
    turn = {
        "turn": 1,
        "run_id": "r1",
        "ok": True,
        "model": "m",
        "tokens_out": 9,
        "invalid_reason": "",
    }
    meta = {"r1": {"backend": "b", "seconds": 2.0, "model": "m"}}
    result = {"status": "checks_failed", "detail": "d"}
    held = outcome_of({"result": result, "turns": [turn]}, meta)
    assert held["answered"]
    assert held["models"] == ["m"]
    assert held["reason"] == ""
    assert held["turns"][0]["backend"] == "b"
    assert held["turns"][0]["seconds"] == 2.0
    assert held["turns"][0]["answer_tokens"] == 9
    assert held["turns_used"] == 1
    late = {"status": "delegate_failed", "detail": "ran past"}
    lost = outcome_of({"result": late, "turns": [turn]}, meta)
    assert not lost["answered"]
    assert lost["reason"] == "ran past"
    assert outcome_of(None, {})["loop_status"] == "no_receipt"


@pytest.mark.unit
def test_the_frozen_changes_are_six_of_40_to_120_added_lines() -> None:
    changes = load_changes()
    assert len({c["id"] for c in changes}) == 6
    assert all(40 <= c["added_product_lines"] <= 120 for c in changes)
    assert all(len(c["names"]) >= 2 for c in changes)


@pytest.mark.live_model
@pytest.mark.kafka
@pytest.mark.timeout(14400)
@pytest.mark.skipif(
    os.environ.get("OMN_ALLOW_LIVE_LADDER") != "1",
    reason="live model trial; set OMN_ALLOW_LIVE_LADDER=1 on a lab host",
)
def test_live_size_trial(tmp_path: Path) -> None:
    wanted = _HOST_ENVIRON.get("OMN_SIZE_TRIAL_CHANGES", "c1,c2").split(",")
    changes = [c for c in load_changes() if c["id"] in wanted]
    root = Path(_HOST_ENVIRON.get("OMN_SIZE_TRIAL_ROOT") or tmp_path)
    rows = Path(
        _HOST_ENVIRON.get("OMN_SIZE_TRIAL_ROWS") or HERE / "size_trial_rows.jsonl"
    )
    run_trial(changes, root, rows)
    held = [json.loads(line) for line in rows.read_text().splitlines()]
    assert {r["change"] for r in held} >= set(wanted)


if __name__ == "__main__":
    _loop_child(sys.argv[1], sys.argv[2], int(sys.argv[3]))
