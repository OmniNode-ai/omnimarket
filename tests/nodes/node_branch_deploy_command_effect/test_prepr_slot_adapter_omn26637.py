# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The slot adapter runs the host's slot script on the first free slot and returns its descriptor (OMN-26637)."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_branch_deploy_command_effect.adapters.adapter_prepr_slot_script import (
    AdapterPreprSlotScript,
)
from omnimarket.nodes.node_branch_deploy_command_effect.overlay import (
    ModelPreprSlotOverlay,
)

pytestmark = pytest.mark.unit

HEAD_BEHIND = "a" * 40


def _clone(path: Path) -> Path:
    path.mkdir()
    for argv in (
        ["init", "-q", "-b", "dev"],
        [
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@e.invalid",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "c",
        ],
    ):
        subprocess.run(
            ["git", "-C", str(path), *argv],
            check=True,
            env=scrub_git_location_env(os.environ),
        )
    return path


def _overlay(
    tmp_path: Path, script: Path, slots: tuple[int, ...]
) -> ModelPreprSlotOverlay:
    infra, market = _clone(tmp_path / "infra"), _clone(tmp_path / "market")
    return ModelPreprSlotOverlay(
        script=str(script),
        infra_clone=str(infra),
        infra_ref="dev",
        omnimarket_clone=str(market),
        worktree_root=str(tmp_path / "wt"),
        slots=slots,
        timeout_seconds=30,
    )


def _head(tmp_path: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(tmp_path / "market"), "rev-parse", "HEAD"],
        check=True,
        env=scrub_git_location_env(os.environ),
        capture_output=True,
        text=True,
    ).stdout.strip()


def _script(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "slot.sh"
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(0o755)
    return path


async def test_first_slot_held_second_slot_answers_its_descriptor(
    tmp_path: Path,
) -> None:
    script = _script(
        tmp_path,
        'if [ "$2" = 1 ]; then exit 8; fi\n'
        'echo "{\\"slot\\": $2, \\"composed\\": \\"$6\\"}"\n',
    )
    overlay = _overlay(tmp_path, script, (1, 2))
    reading = await AdapterPreprSlotScript(overlay).bring_up(
        pr_number=7, head=_head(tmp_path), reason="r"
    )
    assert reading.status == "read"
    assert json.loads(reading.slot_descriptor)["slot"] == 2
    assert list((tmp_path / "wt").iterdir()) == []


async def test_every_slot_held_is_refused(tmp_path: Path) -> None:
    overlay = _overlay(tmp_path, _script(tmp_path, "exit 8\n"), (1, 2))
    reading = await AdapterPreprSlotScript(overlay).bring_up(
        pr_number=7, head=_head(tmp_path), reason="r"
    )
    assert reading.status == "refused"
    assert "held" in reading.detail


async def test_script_failure_is_refused_with_its_exit_code(tmp_path: Path) -> None:
    overlay = _overlay(tmp_path, _script(tmp_path, "echo boom >&2; exit 10\n"), (1,))
    reading = await AdapterPreprSlotScript(overlay).bring_up(
        pr_number=7, head=_head(tmp_path), reason="r"
    )
    assert reading.status == "refused"
    assert "exited 10" in reading.detail
    assert "boom" in reading.detail


async def test_unknown_head_is_refused_before_the_script_runs(tmp_path: Path) -> None:
    overlay = _overlay(tmp_path, _script(tmp_path, "echo '{}'\n"), (1,))
    reading = await AdapterPreprSlotScript(overlay).bring_up(
        pr_number=7, head=HEAD_BEHIND, reason="r"
    )
    assert reading.status == "refused"
    assert "worktree" in reading.detail
