# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One over-limit code job through ``onex code-edit run`` against a real model (OMN-28244 AC6).

Opt-in: CI never runs it. A lab host runs it with ``OMN_ALLOW_LIVE_LADDER=1``. The limit it splits against is held
in a settings store that lives only in this test process, so no shared store is read for it or written; the figure is
test data, the provisional one a trial measured for the model behind this route. The job, its parent tests included, is fixed here
before any model sees it. The test passes on what the record shows, whatever the parent tests' verdict is.
Each turn goes over the bus to the dev lane's deployed delegate orchestrator, which chooses the model; the code
under test, the edit loop with its measure, split and join, runs from this checkout.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from collections.abc import Mapping
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.cli.cli_code_edit import code_edit_group
from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.models.model_code_limit_record import CODE_ANSWER_LIMITS_OVERLAY_ID

#: The model name the job declares; it keys the run-local limit and pins no route.
LIMIT_MODEL = "local-heavy-reasoning"

#: The host's own environment, read at import: the suite's autouse fixtures move HOME and strip the bus and overlay
#: bindings for unit tests, and this is a live readback of the deployed route (the pattern of
#: tests/test_live_document_delegation_omn16868.py).
_HOST_ENVIRON = dict(os.environ)

MODULE = '''"""Word statistics of a text file."""

from __future__ import annotations


def normalise(text: str) -> str:
    """Lower case with runs of white space collapsed."""
    return " ".join(text.lower().split())
'''

PARENT_TESTS = """import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
import textstats


def test_words():
    assert textstats.words("The  cat, the DOG.") == ["the", "cat", "the", "dog"]


def test_word_counts():
    assert textstats.word_counts("a b a") == {"a": 2, "b": 1}


def test_top_words():
    assert textstats.top_words("b b a a c", 2) == [("a", 2), ("b", 2)]


def test_read_text(tmp_path):
    source = tmp_path / "in.txt"
    source.write_text("Hi  There", encoding="utf-8")
    assert textstats.read_text(source) == "hi there"


def test_write_report(tmp_path):
    source, target = tmp_path / "in.txt", tmp_path / "out.txt"
    source.write_text("x y x", encoding="utf-8")
    assert textstats.write_report(source, target, 2) == 2
    assert target.read_text(encoding="utf-8") == "x 2\\ny 1\\n"
"""

#: name, signature, requirement, node kind, the declared names it calls
NAMES = (
    (
        "words",
        "def words(text: str) -> list[str]:",
        "The words of normalise(text), in order, each stripped of leading and "
        "trailing .,;:!? characters; drop empty words.",
        "compute",
        (),
    ),
    (
        "word_counts",
        "def word_counts(text: str) -> dict[str, int]:",
        "How many times each word of words(text) occurs.",
        "compute",
        ("words",),
    ),
    (
        "top_words",
        "def top_words(text: str, n: int) -> list[tuple[str, int]]:",
        "The n most frequent words with their counts, highest count first, ties in "
        "alphabetical order.",
        "compute",
        ("word_counts",),
    ),
    (
        "read_text",
        "def read_text(path) -> str:",
        "Read the UTF-8 file at path and return normalise() of its content.",
        "effect",
        (),
    ),
    (
        "write_report",
        "def write_report(source, target, n: int) -> int:",
        "Write to target (UTF-8) one line 'word count' followed by a newline for "
        "each of top_words(read_text(source), n); return the number of lines.",
        "effect",
        ("read_text", "top_words"),
    ),
)


def _tree(root: Path) -> Path:
    tree = root / "tree"
    (tree / "src").mkdir(parents=True)
    (tree / "tests").mkdir()
    (tree / "src/textstats.py").write_text(MODULE, encoding="utf-8")
    (tree / "tests/test_textstats.py").write_text(PARENT_TESTS, encoding="utf-8")
    author = ["-c", "user.name=lab", "-c", "user.email=lab@invalid"]
    for argv in (["init", "-q"], ["add", "-A"], [*author, "commit", "-qm", "base"]):
        subprocess.run(
            ["git", "-C", str(tree), *argv],
            check=True,
            env=scrub_git_location_env(os.environ),
        )
    return tree


def _request(tree: Path, correlation: str) -> dict[str, object]:
    check = [sys.executable, "-m", "pytest", "tests/test_textstats.py", "-q"]
    return {
        "correlation_id": correlation,
        "task": "Add word statistics to src/textstats.py. "
        "tests/test_textstats.py decides.",
        "workspace_root": str(tree),
        "writable_globs": ["src/textstats.py"],
        "context_paths": ["src/textstats.py", "tests/test_textstats.py"],
        "checks": [
            {
                "name": "tests",
                "argv": [*check, "-p", "no:cacheprovider"],
                "targets": ["tests/test_textstats.py"],
            }
        ],
        "max_turns": 6,
        "ticket": "OMN-28244",
        "code_interface": {
            "model": LIMIT_MODEL,
            "summary": "Change to the module src/textstats.py, which already has "
            "normalise(text: str) -> str.",
            "names": [
                {
                    "name": name,
                    "signature": signature,
                    "requirement": requirement,
                    "node_kind": kind,
                    "path": "src/textstats.py",
                    "calls": list(calls),
                }
                for name, signature, requirement, kind, calls in NAMES
            ],
        },
    }


@pytest.mark.live_model
# Its turns go over the dev lane's broker, which the hosted test matrix does not provision (-m "not kafka").
@pytest.mark.kafka
@pytest.mark.timeout(1800)
@pytest.mark.skipif(
    os.environ.get("OMN_ALLOW_LIVE_LADDER") != "1",
    reason="live model job; set OMN_ALLOW_LIVE_LADDER=1 on a lab host",
)
def test_live_over_limit_job_is_split_before_its_first_model_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in set(os.environ) - set(_HOST_ENVIRON):
        monkeypatch.delenv(name)
    for name, value in _HOST_ENVIRON.items():
        monkeypatch.setenv(name, value)
    store = InMemoryOverlayStore()

    async def read_current(overlay_id: str) -> Mapping[str, object] | None:
        if overlay_id != CODE_ANSWER_LIMITS_OVERLAY_ID:
            return None
        limit = {"model": LIMIT_MODEL, "expected_answer_tokens": 1000}
        return {"document": {"limits": [limit]}}

    monkeypatch.setattr(store, "read_current", read_current)
    declared = customer_path_settings.declared_store_from_inputs
    monkeypatch.setattr(
        customer_path_settings,
        "declared_store_from_inputs",
        lambda overlay_id, environ: (
            store
            if overlay_id == "code_answer_size_limits"
            else declared(overlay_id, environ)
        ),
    )
    correlation = str(uuid.uuid4())
    request = tmp_path / "request.json"
    request.write_text(json.dumps(_request(_tree(tmp_path), correlation)))
    state = tmp_path / "state"
    argv = ["run", "--request", str(request), "--state-root", str(state)]
    try:
        code_edit_group.main(argv, standalone_mode=False)
    except SystemExit as ended:
        print(f"code-edit exit {ended.code}")

    receipt = json.loads(
        (state / "runs" / correlation / "loop_receipt.json").read_text()
    )
    job = receipt["code_job"]
    turns = [
        {
            key: turn.get(key)
            for key in ("turn", "run_id", "ok", "model", "tokens_in", "tokens_out")
        }
        | {"invalid": str(turn.get("invalid_reason"))[:300]}
        for turn in receipt["turns"]
    ]
    print("LIVE_RESULT " + json.dumps(receipt["result"])[:900])
    print("LIVE_TURNS " + json.dumps(turns))
    print("LIVE_CODE_JOB " + json.dumps(job))
    print("LIVE_DIFF " + json.dumps(receipt["diff"][:3000]))

    assert job["size_of_work"]["functions_to_write"] == len(NAMES)
    assert job["fit"] == "over"
    assert job["split"]["status"] == "split"
    assert job["split"]["planned_before_turn"] == 1
    assert all(
        part["called_at_ms"] is not None
        and part["called_at_ms"] >= job["split"]["planned_at_ms"]
        for part in job["split"]["parts"]
    )
    assert job["join"]["status"] == "joined", job["join"]
    assert [check["name"] for check in job["parent_checks"]] == ["tests"]
