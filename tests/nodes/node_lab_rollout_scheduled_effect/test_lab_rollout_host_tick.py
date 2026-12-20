# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host tick, the check command and the status command of the lab rollout (OMN-27589)."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.handlers.lab_rollout_decision import build_time
from omnimarket.nodes.node_lab_rollout_scheduled_effect import (
    runtime_lab_rollout_apply,
    runtime_lab_rollout_check,
    runtime_lab_rollout_status,
    runtime_lab_rollout_tick,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.container.container_lab_rollout_scheduled import (
    load_lab_rollout_keys,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    EnumRolloutVerdict,
    ModelRolloutStatusRow,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 17, 16, 0, tzinfo=UTC)


def test_build_time_reads_both_stamp_shapes() -> None:
    assert build_time("20261217T150159Z-46578dc8") == datetime(
        2026, 12, 17, 15, 1, 59, tzinfo=UTC
    )
    assert build_time("20261214T1345Z-06b13144") == datetime(
        2026, 12, 14, 13, 45, tzinfo=UTC
    )
    assert build_time("20261216T005118Z-1c069d77-api06b13144") is None
    assert build_time("latest") is None


def test_tick_with_no_namespace_key_is_unreadable_and_writes_evidence(
    tmp_path: Path,
) -> None:
    code = runtime_lab_rollout_tick.run_once(
        environ={"PATH": "/usr/bin"}, now=NOW, state_dir=tmp_path, command_timeout_s=5
    )
    assert code == runtime_lab_rollout_tick.EXIT_UNREADABLE
    reading = json.loads((tmp_path / "last-run.json").read_text())
    assert reading["exit_code"] == 3
    assert set(reading["unset_keys"]) == set(load_lab_rollout_keys().values())


def test_tick_probe_names_unset_keys_and_runs_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    keys = load_lab_rollout_keys()

    code = runtime_lab_rollout_tick.run_once(
        environ={keys["namespace"]: "ns-under-test"},
        now=NOW,
        state_dir=tmp_path,
        command_timeout_s=5,
        probe=True,
    )
    assert code == 0
    out = capsys.readouterr().out
    assert out.startswith("PROBE unset_keys=")
    assert keys["namespace"] not in out
    assert keys["apply_command"] in out


def test_tick_failed_run_exits_one(tmp_path: Path) -> None:
    """A bound namespace with no registry address is a failed run that names nothing secret."""
    keys = load_lab_rollout_keys()

    code = runtime_lab_rollout_tick.run_once(
        environ={keys["namespace"]: "ns-under-test"},
        now=NOW,
        state_dir=tmp_path,
        command_timeout_s=5,
    )
    assert code == runtime_lab_rollout_tick.EXIT_FAILED
    reading = json.loads((tmp_path / "last-run.json").read_text())
    assert reading["outcome"] == "failed"
    assert "registry could not be read" in reading["detail"]


def test_file_roll_hold_keeps_a_roll_between_processes(tmp_path: Path) -> None:
    from omnimarket.models.lab_rollout.model_lab_rollout_decision import ModelRoll
    from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
        FileRollHold,
    )

    path = tmp_path / "state" / "held-roll.json"
    roll = ModelRoll(
        namespace="ns",
        from_tag="20261214T1345Z-06b13144",
        to_tag="20261217T150159Z-46578dc8",
    )
    assert FileRollHold(path).read() is None
    FileRollHold(path).write(roll)
    assert FileRollHold(path).read() == roll
    FileRollHold(path).write(None)
    assert FileRollHold(path).read() is None
    assert not path.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json", encoding="utf-8")
    assert FileRollHold(path).read() is None


SMOKE_OK = """== onex-api pod: onex-api-1
== delegation_events row for correlation 1f2e3d4c-0000-4000-8000-000000000001 ==
1f2e3d4c-0000-4000-8000-000000000001|tenant|uuid|2026-12-17|local|qwen|t|0.01
== is delegation_events.tenant_id the UUID or the slug? (OMN-15583) ==
"""
SMOKE_NO_ROW = """== delegation_events row for correlation 1f2e3d4c-0000-4000-8000-000000000001 ==
== is delegation_events.tenant_id the UUID or the slug? (OMN-15583) ==
"""


def _runner(
    smoke_out: str, *, smoke_code: int = 0, not_rolled: tuple[str, ...] = ()
) -> runtime_lab_rollout_check.Run:
    def run(
        argv: Sequence[str], env: dict[str, str] | None
    ) -> subprocess.CompletedProcess[str]:
        if argv[0] == "kubectl" and "jobs" in argv:
            return subprocess.CompletedProcess(list(argv), 0, "", "")
        if argv[0] == "kubectl":
            name = argv[-2].split("/", 1)[1]
            code = 1 if name in not_rolled else 0
            return subprocess.CompletedProcess(list(argv), code, "", "")
        assert env == {"NAMESPACE": "ns-under-test"}
        return subprocess.CompletedProcess(list(argv), smoke_code, smoke_out, "boom")

    return run


def test_check_answer_needs_the_projected_row() -> None:
    ok = runtime_lab_rollout_check.check(
        "ns-under-test", Path("smoke.sh"), "300s", _runner(SMOKE_OK)
    )
    assert ok.signin_ok
    assert ok.answer_ok
    no_row = runtime_lab_rollout_check.check(
        "ns-under-test", Path("smoke.sh"), "300s", _runner(SMOKE_NO_ROW)
    )
    assert no_row.signin_ok
    assert not no_row.answer_ok
    assert "no delegation_events row" in no_row.detail


def test_check_signin_fails_when_the_api_did_not_roll_or_submit() -> None:
    api_down = runtime_lab_rollout_check.check(
        "ns-under-test",
        Path("smoke.sh"),
        "300s",
        _runner(SMOKE_OK, not_rolled=("onex-api",)),
    )
    assert not api_down.signin_ok
    assert api_down.answer_ok
    refused = runtime_lab_rollout_check.check(
        "ns-under-test", Path("smoke.sh"), "300s", _runner("", smoke_code=1)
    )
    assert not refused.signin_ok
    assert not refused.answer_ok


def test_status_row_is_one_status_row_with_the_tags_and_verdict() -> None:
    row = ModelRolloutStatusRow(
        namespace="ns-under-test",
        from_tag="20261216T190310Z-fab0c85a",
        to_tag="20261217T150159Z-46578dc8",
        verdict=EnumRolloutVerdict.ROLLED,
        at=NOW,
        detail="rolled a | b",
    )
    sent: list[str] = []

    def append(line: str) -> tuple[bool, str]:
        sent.append(line)
        return True, ""

    assert runtime_lab_rollout_status.main(row.model_dump_json(), append) == 0
    (line,) = sent
    cells = line.split(" | ")
    assert cells[:6] == [
        "2026-12-17T16:00:00Z",
        "STATUS",
        "lane=lab-rollout",
        "actor=node:node_lab_rollout_scheduled_effect",
        "model=none",
        "ticket=OMN-27589",
    ]
    assert "verdict=rolled" in cells
    assert cells[-1] == "rolled a ; b"
    assert (
        runtime_lab_rollout_status.main(
            row.model_dump_json(), lambda _line: (False, "exit 1")
        )
        == 1
    )


def _apply_runner(
    archive_code: int = 0, script_code: int = 0
) -> tuple[
    runtime_lab_rollout_apply.Run,
    list[tuple[tuple[str, ...], Path | None, dict[str, str]]],
]:
    calls: list[tuple[tuple[str, ...], Path | None, dict[str, str]]] = []

    def run(argv: Sequence[str], cwd: Path | None, env: Mapping[str, str]) -> int:
        calls.append((tuple(argv), cwd, dict(env)))
        if argv[0] == "git":
            return archive_code
        if argv[0] == "tar":
            return 0
        assert cwd is not None
        assert cwd.is_dir()
        return script_code

    return run, calls


def test_apply_runs_the_script_in_an_archive_never_in_the_clone(tmp_path: Path) -> None:
    run, calls = _apply_runner(script_code=0)
    flags = ("--runtime-image", "r:t", "--api-image", "a:t")
    code = runtime_lab_rollout_apply.apply(
        overlay_clone=Path("/clone"),
        ref="origin/dev",
        script="overlay/apply.sh",
        namespace="ns-under-test",
        image_args=flags,
        environ={"KUBECONFIG": "/k"},
        scratch_root=tmp_path,
        run=run,
    )
    assert code == 0
    archive, extract, script = calls
    assert archive[0][:4] == ("git", "-C", "/clone", "archive")
    assert archive[0][-1] == "origin/dev"
    assert extract[0][0] == "tar"
    argv, cwd, env = script
    assert cwd is not None
    assert cwd != Path("/clone")
    assert argv[:2] == ("bash", str(cwd / "overlay/apply.sh"))
    assert argv[2:] == (
        "--tier",
        "shared",
        "--namespace",
        "ns-under-test",
        "--namespaced-only",
        *flags,
    )
    assert env["KUBECONFIG"] == "/k"
    assert env["LAB_WORK_DIR"].startswith(str(tmp_path))
    assert list(tmp_path.iterdir()) == []


def test_apply_returns_the_script_exit_and_applies_nothing_on_a_failed_archive(
    tmp_path: Path,
) -> None:
    run, calls = _apply_runner(script_code=7)
    assert (
        runtime_lab_rollout_apply.apply(
            overlay_clone=Path("/clone"),
            ref="origin/dev",
            script="s.sh",
            namespace="ns-under-test",
            image_args=(),
            environ={},
            scratch_root=tmp_path,
            run=run,
        )
        == 7
    )
    run, calls = _apply_runner(archive_code=128)
    assert (
        runtime_lab_rollout_apply.apply(
            overlay_clone=Path("/clone"),
            ref="origin/dev",
            script="s.sh",
            namespace="ns-under-test",
            image_args=(),
            environ={},
            scratch_root=tmp_path,
            run=run,
        )
        == runtime_lab_rollout_apply.EXIT_ARCHIVE_FAILED
    )
    assert [c[0][0] for c in calls] == ["git"]
    assert list(tmp_path.iterdir()) == []
