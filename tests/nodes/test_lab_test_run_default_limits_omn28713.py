# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28713 AC3: the default time and memory of a whole lab test run are
computed from the measured end records of its host."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.lab_work.bus import LabWorkCaller
from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_lab_work_unit_effect import (
    HandlerLabWorkUnitEffect,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    ModelLabWorkUnitRequest,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_test_run_limits import (
    ModelTestRunLimits,
    ModelTestRunLimitsRequest,
    ModelTestRunRecord,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_shell_work_runner import (
    LocalShellLabWorkExecutor,
)

pytestmark = pytest.mark.unit

GIB = 1024**3
WHOLE = ["uv", "run", "pytest", "tests/ci", "tests/contracts", "-q"]


def guarded(mem: int, command: list[str] = WHOLE) -> list[str]:
    return ["python3", "-c", "guard", "run", "--mem-bytes", str(mem), "--", *command]


def records(count: int, seconds: float, peak: int | None) -> list[ModelTestRunRecord]:
    return [
        ModelTestRunRecord(duration_seconds=seconds, mem_peak_bytes=peak)
        for _ in range(count)
    ]


def limits(
    argv: list[str],
    held: list[ModelTestRunRecord],
    stated: int = 1800,
) -> ModelTestRunLimits:
    return HandlerLabWorkUnitEffect.default_limits(
        ModelTestRunLimitsRequest(
            argv=argv,
            timeout_seconds=stated,
            records=held,
            policy=HandlerLabWorkUnitEffect.limits_policy(),
        )
    )


def test_the_contract_declares_the_present_defaults_and_their_ceilings() -> None:
    policy = HandlerLabWorkUnitEffect.limits_policy()
    assert (policy.timeout_seconds, policy.max_timeout_seconds) == (1800, 3600)
    assert (policy.mem_bytes, policy.max_mem_bytes) == (8 * GIB, 16 * GIB)
    assert (policy.records_min, policy.records_used) == (5, 20)
    assert policy.headroom_percent == 25


def test_measured_records_set_time_and_memory() -> None:
    got = limits(guarded(8 * GIB), records(5, 2000.0, 9 * GIB))
    assert got.whole_run is True
    assert got.records_used == 5
    # 2000 s and 9 GiB, each with 25 percent more, rounded up to a minute and a GiB.
    assert got.timeout_seconds == 2520
    assert got.mem_bytes == 12 * GIB
    assert got.argv == guarded(12 * GIB)


def test_the_longest_and_largest_record_decides() -> None:
    held = records(4, 100.0, GIB) + records(1, 2000.0, 9 * GIB)
    got = limits(guarded(8 * GIB), held)
    assert (got.timeout_seconds, got.mem_bytes) == (2520, 12 * GIB)


def test_small_records_never_lower_the_present_defaults() -> None:
    got = limits(guarded(8 * GIB), records(9, 30.0, GIB))
    assert (got.timeout_seconds, got.mem_bytes) == (1800, 8 * GIB)


def test_large_records_stop_at_the_ceilings() -> None:
    got = limits(guarded(8 * GIB), records(9, 9000.0, 30 * GIB))
    assert (got.timeout_seconds, got.mem_bytes) == (3600, 16 * GIB)


def test_too_few_records_keep_the_present_defaults() -> None:
    got = limits(guarded(8 * GIB), records(4, 3000.0, 12 * GIB))
    assert (got.timeout_seconds, got.mem_bytes) == (1800, 8 * GIB)
    assert got.records_used == 0


def test_only_the_newest_records_count() -> None:
    # Oldest first, as the runner reads them.
    held = records(1, 3000.0, 14 * GIB) + records(20, 30.0, GIB)
    got = limits(guarded(8 * GIB), held)
    assert (got.timeout_seconds, got.mem_bytes) == (1800, 8 * GIB)


def test_records_with_no_memory_peak_set_time_only() -> None:
    got = limits(guarded(8 * GIB), records(5, 2000.0, None))
    assert (got.timeout_seconds, got.mem_bytes) == (2520, 8 * GIB)


def test_a_stated_time_is_kept() -> None:
    got = limits(WHOLE, records(5, 2000.0, None), stated=900)
    assert got.timeout_seconds == 900


@pytest.mark.parametrize("mem", [4 * GIB, 20 * GIB])
def test_a_stated_memory_is_kept(mem: int) -> None:
    got = limits(guarded(mem), records(5, 2000.0, 9 * GIB))
    assert got.argv == guarded(mem)


@pytest.mark.parametrize(
    "command",
    [
        ["uv", "run", "pytest", "tests/ci/test_one.py"],
        ["uv", "run", "pytest", "tests/ci", "tests/test_one.py"],
        ["uv", "run", "pytest", "tests/ci/test_one.py::test_a"],
        ["uv", "run", "pytest", "tests/ci", "-k", "one"],
        ["uv", "run", "pytest", "tests/ci", "-kone"],
        ["uv", "run", "pytest", "tests/ci", "--lf"],
        ["uv", "run", "pytest", "tests/ci", "--last-failed"],
        ["uv", "run", "pytest", "-q"],
        ["uv", "run", "ruff", "check", "tests"],
    ],
)
def test_a_run_that_is_not_whole_keeps_the_present_defaults(
    command: list[str],
) -> None:
    got = limits(guarded(8 * GIB, command), records(5, 3000.0, 14 * GIB))
    assert got.whole_run is False
    assert (got.timeout_seconds, got.argv) == (1800, guarded(8 * GIB, command))


def test_a_marker_option_and_the_tests_root_are_a_whole_run() -> None:
    command = ["pytest", "tests/", "-m", "not kafka"]
    assert limits(command, []).whole_run is True


def test_the_memory_peak_is_the_guards_end_line() -> None:
    log = 'noise\nLANE-GUARD-END {"mem_peak_bytes": 5121208320, "rc": 0}\n'
    read = HandlerLabWorkUnitEffect.mem_peak_from_log
    assert read(log) == 5121208320
    assert read("LANE-GUARD-END {broken\n") is None
    assert read('LANE-GUARD-END {"mem_peak_bytes": null}\n') is None
    assert read('LANE-GUARD-END {"mem_peak_bytes": "9"}\n') is None
    assert read("no end line\n") is None


def test_the_caller_waits_as_long_as_a_host_may_run() -> None:
    def bound(argv: list[str], **changes: Any) -> int:
        request = ModelLabWorkUnitRequest.model_validate(
            unit_fields("a" * 40, argv, **changes)
        )
        held = HandlerLabWorkUnitEffect.held_unit(request, 1.0)
        assert held.limit_seconds == HandlerLabWorkUnitEffect.wait_seconds(request)
        return HandlerLabWorkUnitEffect.wait_seconds(request)

    assert bound(WHOLE) == 3600
    assert bound(["true"]) == 1800
    assert bound(WHOLE, timeout_seconds=900) == 900


def unit_fields(sha: str, argv: list[str], **changes: Any) -> dict[str, Any]:
    return {
        "work_unit_id": f"lw-{uuid.uuid4().hex[:16]}",
        "target_host": "h1",
        "repo": "OmniNode-ai/sample",
        "commit_sha": sha,
        "argv": argv,
        "lane": "lane-x",
        **changes,
    }


@pytest.fixture
def origin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, str]:
    for name in ("OMNI_HOME", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(name, raising=False)
    repo = tmp_path / "origin" / "OmniNode-ai" / "sample.git"
    repo.mkdir(parents=True)

    def git(*args: str) -> str:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
        return subprocess.run(
            ["git", "-C", str(repo), *identity, *args],
            check=True,
            capture_output=True,
            text=True,
            env=scrub_git_location_env(os.environ),
        ).stdout.strip()

    git("init", "-q")
    git("commit", "-q", "--allow-empty", "-m", "one")
    return tmp_path, git("rev-parse", "HEAD")


# A stand-in for a guarded whole test run: it prints the words it was given and
# the guard's end line, and runs no test.
STAND_IN = (
    "import json,sys\n"
    "print('WORDS', json.dumps(sys.argv[1:]))\n"
    "print('LANE-GUARD-END', json.dumps({'mem_peak_bytes': 9 * 1024**3}))\n"
)


def whole_unit(sha: str, **changes: Any) -> ModelLabWorkUnitRequest:
    argv = [sys.executable, "-c", STAND_IN, "--mem-bytes", str(8 * GIB), "--"]
    return ModelLabWorkUnitRequest.model_validate(
        unit_fields(sha, [*argv, "pytest", "tests/ci"], **changes)
    )


def host(root: Path) -> HandlerLabWorkUnitEffect:
    executor = LocalShellLabWorkExecutor(root / "work", f"file://{root / 'origin'}")
    return HandlerLabWorkUnitEffect(
        "h1",
        executor,
        allowed_executables=frozenset({Path(sys.executable).name}),
        records_root=root / "work",
    )


def run(root: Path, request: ModelLabWorkUnitRequest) -> tuple[str, list[str]]:
    receipt = asyncio.run(host(root).handle(request))
    assert receipt.exit_code == 0, receipt.detail
    log = Path(receipt.log_path).read_text(encoding="utf-8")
    words = next(line for line in log.splitlines() if line.startswith("WORDS "))
    return receipt.detail, json.loads(words.removeprefix("WORDS "))


def test_a_host_records_its_whole_runs_and_uses_them(
    origin: tuple[Path, str],
) -> None:
    root, sha = origin
    for _ in range(5):
        detail, words = run(root, whole_unit(sha))
        assert words[:2] == ["--mem-bytes", str(8 * GIB)]
    detail, words = run(root, whole_unit(sha))
    assert words[:2] == ["--mem-bytes", str(12 * GIB)]
    assert "default limits from 5 end records" in detail
    held = sorted((root / "work" / "test-run-records").glob("*.json"))
    assert len(held) == 6
    assert (
        ModelTestRunRecord.model_validate_json(
            held[0].read_text(encoding="utf-8")
        ).mem_peak_bytes
        == 9 * GIB
    )


def test_a_run_that_is_not_whole_leaves_no_record(origin: tuple[Path, str]) -> None:
    root, sha = origin
    request = ModelLabWorkUnitRequest.model_validate(
        unit_fields(sha, [sys.executable, "-c", "print('WORDS []')"])
    )
    run(root, request)
    assert not (root / "work" / "test-run-records").exists()


def test_a_host_keeps_no_more_records_than_it_reads(
    origin: tuple[Path, str],
) -> None:
    root, sha = origin
    folder = root / "work" / "test-run-records"
    folder.mkdir(parents=True)
    for index in range(25):
        path = folder / f"old-{index:02d}.json"
        path.write_text(records(1, 1.0, None)[0].model_dump_json(), encoding="utf-8")
        os.utime(path, (index + 1, index + 1))
    (folder / "bad.json").write_text("{", encoding="utf-8")
    run(root, whole_unit(sha))
    assert len(list(folder.glob("*.json"))) == 20
    assert not (folder / "old-00.json").exists()


def test_a_run_past_its_time_is_recorded(origin: tuple[Path, str]) -> None:
    root, sha = origin
    argv = [sys.executable, "-c", "import time; time.sleep(30)", "pytest", "tests/ci"]
    request = ModelLabWorkUnitRequest.model_validate(
        unit_fields(sha, argv, timeout_seconds=1)
    )
    receipt = asyncio.run(host(root).handle(request))
    assert receipt.status.value == "timed_out"
    held = list((root / "work" / "test-run-records").glob("*.json"))
    assert len(held) == 1


def test_a_serving_host_keeps_its_records_under_its_work_root(tmp_path: Path) -> None:
    handler = HandlerLabWorkUnitEffect.serving(
        object(), "h1", tmp_path, allowed_owners=(), allowed_executables=()
    )
    assert handler._records_root == tmp_path


def test_a_narrowed_test_run_leaves_no_record(origin: tuple[Path, str]) -> None:
    root, sha = origin
    argv = [sys.executable, "-c", "print('WORDS []')", "pytest", "tests/ci", "-k", "x"]
    run(root, ModelLabWorkUnitRequest.model_validate(unit_fields(sha, argv)))
    assert not (root / "work" / "test-run-records").exists()


def test_a_commands_own_memory_word_is_not_the_guards() -> None:
    command = ["pytest", "tests/ci", "--mem-bytes", str(8 * GIB)]
    assert limits(command, records(5, 100.0, 9 * GIB)).argv == command


def test_the_caller_waits_for_the_hosts_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def never(*_: Any, **__: Any) -> None:
        raise TimeoutError

    async def main() -> str:
        bus = EventBusInmemory()
        await bus.start()
        caller = LabWorkCaller(bus, wait_slack_seconds=1)
        monkeypatch.setattr(asyncio, "wait_for", never)
        request = ModelLabWorkUnitRequest.model_validate(unit_fields("a" * 40, WHOLE))
        receipt = await caller.dispatch(request)
        return receipt.detail

    assert "within 3601s" in asyncio.run(main())
