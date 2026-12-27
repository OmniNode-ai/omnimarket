# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A caller-named policy makes the node judge another repository's durations record (OMN-23560).

The fixture repository is invented: its record is a JSON object with ``schema`` 1 and a ``tests``
map of test id to seconds, and its limit is the larger of 10 and one twentieth of its test files.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.nodes.node_test_duration_record_check_effect.adapters.source_tree_snapshot_in_memory import (
    SourceTreeSnapshotInMemory,
)
from omnimarket.nodes.node_test_duration_record_check_effect.adapters.timer_in_memory import (
    TimerInMemory,
)
from omnimarket.nodes.node_test_duration_record_check_effect.handlers.handler_test_duration_record_check import (
    HandlerTestDurationRecordCheck,
)
from omnimarket.nodes.node_test_duration_record_check_effect.models.model_test_duration_record_check import (
    EnumTestDurationRecordOperation,
    ModelTestDurationRecordCheckRequest,
    ModelTestDurationRecordCheckResult,
)
from omnimarket.nodes.node_test_duration_record_check_effect.runtime_test_duration_record_check import (
    main,
)

pytestmark = pytest.mark.unit

POLICY_PATH = "ci/widget_duration_policy.yaml"
RECORD_PATH = "tests/widget_timings.json"
OLD_FILE = "tests/widgets/test_old_widget.py"
NEW_FILE = "tests/widgets/test_new_widget.py"
WRITE_DURATIONS = (
    "import json,sys;"
    "json.dump({'schema':1,'tests':{sys.argv[2]+'::test_a':0.5,sys.argv[2]+'::test_b[x]':0.25}},"
    "open(sys.argv[1],'w'))"
)


def _policy(**overrides: Any) -> dict[str, Any]:
    policy: dict[str, Any] = {
        "record_shape": "test_id_seconds",
        "record_path": RECORD_PATH,
        "max_unrecorded_files": 10,
        "unrecorded_share_divisor": 20,
        "warn_numerator": 2,
        "warn_denominator": 3,
        "tests_dir": "tests",
        "test_file_patterns": ["test_*.py"],
        "norecurse_patterns": [".*"],
        "record_command": "widget-record {files}",
        "measure_command": [
            "python",
            "-c",
            WRITE_DURATIONS,
            "{durations_path}",
            "{file}",
        ],
        "decimals": 3,
        "min_seconds": 0.001,
    }
    policy.update(overrides)
    return policy


def _document(tests: dict[str, float]) -> str:
    return (
        json.dumps({"schema": 1, "tests": tests}, indent=0, separators=(",", ":"))
        + "\n"
    )


def _checkout(
    root: Path,
    tests: dict[str, float],
    files: tuple[str, ...],
    policy: dict[str, Any] | None = None,
) -> Path:
    for name, text in (
        (POLICY_PATH, yaml.safe_dump(policy or _policy())),
        (RECORD_PATH, _document(tests)),
        *((name, "def test_a():\n    pass\n") for name in files),
    ):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    return root


def _run(
    root: Path,
    handler: HandlerTestDurationRecordCheck | None = None,
    **fields: Any,
) -> ModelTestDurationRecordCheckResult:
    return (handler or HandlerTestDurationRecordCheck()).handle(
        ModelTestDurationRecordCheckRequest(
            repo_root=str(root), policy_path=POLICY_PATH, **fields
        )
    )


def test_check_reads_test_ids_and_refuses_a_file_with_no_id(tmp_path: Path) -> None:
    root = _checkout(tmp_path, {f"{OLD_FILE}::test_a": 1.0}, (OLD_FILE, NEW_FILE))
    assert _run(root, added_files=(OLD_FILE,)).admitted is True
    refused = _run(root, added_files=(NEW_FILE,))
    assert refused.exit_code == 1
    assert refused.unrecorded == (NEW_FILE,)
    assert refused.output_lines[-1] == f"widget-record {NEW_FILE}"


def test_record_writes_test_id_entries_in_the_record_shape(tmp_path: Path) -> None:
    root = _checkout(
        tmp_path,
        {f"{OLD_FILE}::test_a": 1.0, f"{NEW_FILE}::test_gone": 9.0},
        (OLD_FILE, NEW_FILE),
    )
    timer = TimerInMemory({f"{NEW_FILE}::test_b": 0.12345, f"{NEW_FILE}::test_a": 0.0})
    recorded = _run(
        root,
        HandlerTestDurationRecordCheck(timer=timer),
        added_files=(NEW_FILE,),
        operation=EnumTestDurationRecordOperation.RECORD,
    )
    assert recorded.recorded == (NEW_FILE,)
    assert (root / RECORD_PATH).read_text(encoding="utf-8") == _document(
        {
            f"{NEW_FILE}::test_a": 0.001,
            f"{NEW_FILE}::test_b": 0.123,
            f"{OLD_FILE}::test_a": 1.0,
        }
    )
    assert _run(root, added_files=(NEW_FILE,)).admitted is True


def test_record_from_the_command_line_runs_the_policy_measure_command(
    tmp_path: Path,
) -> None:
    root = _checkout(tmp_path, {}, (NEW_FILE,))
    argv = ["--repo-root", str(root), "--policy", POLICY_PATH, "--record", NEW_FILE]
    assert main(argv) == 0
    record = json.loads((root / RECORD_PATH).read_text(encoding="utf-8"))
    assert record == {
        "schema": 1,
        "tests": {f"{NEW_FILE}::test_a": 0.5, f"{NEW_FILE}::test_b[x]": 0.25},
    }


def test_record_refuses_a_per_file_entry_when_the_policy_has_no_entry_directory(
    tmp_path: Path,
) -> None:
    root = _checkout(tmp_path, {}, (NEW_FILE,))
    result = _run(
        root,
        HandlerTestDurationRecordCheck(timer=TimerInMemory({})),
        added_files=(NEW_FILE,),
        operation=EnumTestDurationRecordOperation.RECORD,
        sidecar=True,
    )
    assert result.exit_code == 2
    assert (root / RECORD_PATH).read_text(encoding="utf-8") == _document({})


def _freshness(
    root: Path, total: int, unrecorded: int
) -> ModelTestDurationRecordCheckResult:
    files = tuple(f"tests/widgets/test_{n:04d}.py" for n in range(total))
    record = {f"{name}::test_a": 1.0 for name in files[unrecorded:]}
    handler = HandlerTestDurationRecordCheck(
        snapshots=SourceTreeSnapshotInMemory({"tip": (files, record)})
    )
    return _run(
        root,
        handler,
        operation=EnumTestDurationRecordOperation.FRESHNESS,
        commits=("tip",),
    )


@pytest.mark.parametrize(
    ("total", "unrecorded", "exit_code"),
    [(30, 6, 0), (30, 7, 1), (600, 19, 0), (600, 20, 1)],
)
def test_freshness_turns_red_at_the_warn_count_below_the_share_limit(
    tmp_path: Path, total: int, unrecorded: int, exit_code: int
) -> None:
    root = _checkout(tmp_path, {}, ())
    result = _freshness(root, total, unrecorded)
    assert result.exit_code == exit_code
    limit = max(10, total // 20)
    assert f"limit {limit}" in result.output_lines[0]


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
        env=scrub_git_location_env(),
    )


def test_freshness_from_the_command_line_reads_the_record_from_git(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        monkeypatch.delenv(key, raising=False)
    files = tuple(f"tests/widgets/test_{n}.py" for n in range(8))
    root = _checkout(tmp_path, {f"{files[0]}::test_a": 1.0}, files)
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "widgets", "--no-gpg-sign")
    argv = ["--repo-root", str(root), "--policy", POLICY_PATH, "--freshness"]
    assert main(argv) == 1
    assert "takes the unrecorded test files" in capsys.readouterr().out


@pytest.mark.parametrize(
    "policy_text",
    [None, "record_shape: test_id_seconds\n", "[", "- 1\n"],
)
def test_a_policy_file_that_cannot_be_read_is_a_typed_refusal(
    tmp_path: Path, policy_text: str | None
) -> None:
    root = _checkout(tmp_path, {}, (NEW_FILE,))
    if policy_text is None:
        (root / POLICY_PATH).unlink()
    else:
        (root / POLICY_PATH).write_text(policy_text, encoding="utf-8")
    result = _run(root, added_files=(NEW_FILE,))
    assert result.exit_code == 2
    assert f"cannot read {POLICY_PATH}" in result.output_lines[0]
    argv = ["--repo-root", str(root), "--policy", POLICY_PATH, "--record", NEW_FILE]
    assert main(argv) == 2


def test_a_record_that_is_not_schema_one_is_a_typed_refusal(tmp_path: Path) -> None:
    root = _checkout(tmp_path, {}, (NEW_FILE,))
    (root / RECORD_PATH).write_text('{"schema": 2, "tests": {}}', encoding="utf-8")
    assert _run(root, added_files=(NEW_FILE,)).exit_code == 2
