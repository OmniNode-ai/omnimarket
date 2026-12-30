# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The slot effect's script adapter over faked commands: the argv it builds, the claim it keeps, the listing it parses."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from omnimarket.nodes.node_branch_deploy_slot_effect.adapters import (
    adapter_script_slot,
)
from omnimarket.nodes.node_branch_deploy_slot_effect.adapters.adapter_script_slot import (
    ScriptPreprSlot,
    WatcherOpenHeads,
)
from omnimarket.nodes.node_branch_deploy_slot_effect.protocols.protocol_prepr_slot import (
    SlotStepError,
)

pytestmark = pytest.mark.unit

HEAD = "a" * 40


class Runner:
    def __init__(self, codes: dict[str, int] | None = None) -> None:
        self.argvs: list[list[str]] = []
        self._codes = codes or {}

    def __call__(self, argv: Sequence[str]) -> tuple[int, str]:
        self.argvs.append(list(argv))
        for name, code in self._codes.items():
            if name in argv[0] or name in argv:
                return code, "boom"
        return 0, ""


def slot(tmp_path: Path, runner: Runner, status: int = 200) -> ScriptPreprSlot:
    return ScriptPreprSlot(
        script_dir=Path("/scripts"),
        claim_dir=tmp_path / "claims",
        clone=Path("/clone"),
        worktree_root=tmp_path / "wt",
        descriptor_root=tmp_path / "descriptors",
        run=runner,
        http_status=lambda _url: status,
    )


def test_acquire_claims_each_slot_once_then_refuses(tmp_path: Path) -> None:
    pool = slot(tmp_path, Runner())
    assert pool.acquire("r") == 1
    assert pool.acquire("r") == 2
    with pytest.raises(SlotStepError, match="no free"):
        pool.acquire("r")


def test_compose_runs_the_one_sanctioned_entrypoint_with_the_composed_flag(
    tmp_path: Path,
) -> None:
    runner = Runner()
    slot(tmp_path, runner).compose(2, "omnimarket", HEAD, "why")
    worktree = str(tmp_path / "wt" / f"slot-2-{HEAD[:12]}")
    assert runner.argvs[0] == [
        "git", "-C", "/clone", "worktree", "add", "--detach", worktree, HEAD,
    ]  # fmt: skip
    verify = runner.argvs[1]
    assert verify[0] == "/scripts/prepr_verify_lane.sh"
    assert verify[verify.index("--slot") + 1] == "2"
    assert verify[verify.index("--composed-omnimarket") + 1] == worktree
    assert verify[verify.index("--reason") + 1] == "why"


def test_a_failed_compose_names_the_step(tmp_path: Path) -> None:
    with pytest.raises(SlotStepError, match="prepr_verify_lane exit 3"):
        slot(tmp_path, Runner({"prepr_verify_lane.sh": 3})).compose(
            1, "omnimarket", HEAD, "r"
        )


def test_ready_reads_the_slot_port(tmp_path: Path) -> None:
    assert slot(tmp_path, Runner(), 200).read_ready(1) is True
    assert slot(tmp_path, Runner(), 503).read_ready(1) is False
    assert slot(tmp_path, Runner(), 0).read_ready(2) is False


def test_descriptor_composed_block(tmp_path: Path) -> None:
    pool = slot(tmp_path, Runner())
    path = tmp_path / "descriptors" / "slot-1"
    path.mkdir(parents=True)
    (path / "descriptor.json").write_text(
        json.dumps(
            {"composed": {"omnimarket": {"commit": HEAD, "image_id": "sha256:x"}}}
        )
    )
    assert pool.read_descriptor(1) == (HEAD, "sha256:x")
    (path / "descriptor.json").write_text(json.dumps({"composed": {}}))
    assert pool.read_descriptor(1) == ("", "")
    with pytest.raises(SlotStepError, match="unreadable"):
        pool.read_descriptor(2)


def test_release_tears_down_removes_the_worktree_and_frees_the_claim(
    tmp_path: Path,
) -> None:
    runner = Runner()
    pool = slot(tmp_path, runner)
    assert pool.acquire("r") == 1
    pool.compose(1, "omnimarket", HEAD, "r")
    pool.release(1, "r")
    assert runner.argvs[-2][0] == "/scripts/prepr_teardown_slot.sh"
    assert runner.argvs[-1][:5] == ["git", "-C", "/clone", "worktree", "remove"]
    assert pool.acquire("r") == 1


def test_a_failed_teardown_keeps_the_slot_claimed(tmp_path: Path) -> None:
    pool = slot(tmp_path, Runner({"prepr_teardown_slot.sh": 1}))
    assert pool.acquire("r") == 1
    with pytest.raises(SlotStepError, match="prepr_teardown_slot exit 1"):
        pool.release(1, "r")
    assert pool.acquire("r") == 2


def test_watcher_open_heads_parse_and_stale_state() -> None:
    line = f"omnimarket#7700 head_ref=omn-1-x head={HEAD}\nomnimarket#7701 head_ref=y head={'b' * 40}\nother#9 head_ref=z head={'c' * 40}\n"
    heads, error = WatcherOpenHeads(["w"], lambda _argv: (0, line)).open_heads(
        "omnimarket"
    )
    assert error is None
    assert heads == {7700: HEAD, 7701: "b" * 40}
    heads, error = WatcherOpenHeads(
        ["w"], lambda _argv: (3, "PR-STATE STALE: x")
    ).open_heads("omnimarket")
    assert heads == {}
    assert error is not None
    heads, error = WatcherOpenHeads(
        ["w"],
        lambda _argv: (0, "PR-STATE OPEN-HEADS: no open PR of omnimarket in the state"),
    ).open_heads("omnimarket")
    assert heads == {}
    assert error is None


def test_ready_probe_hits_the_loopback_slot_port_with_no_suppression_comment(
    tmp_path: Path,
) -> None:
    seen: list[str] = []

    def status(url: str) -> int:
        seen.append(url)
        return 200

    pool = ScriptPreprSlot(
        script_dir=Path("/scripts"),
        claim_dir=tmp_path / "claims",
        clone=Path("/clone"),
        worktree_root=tmp_path / "wt",
        descriptor_root=tmp_path / "descriptors",
        run=Runner(),
        http_status=status,
    )
    assert pool.read_ready(1) is True
    assert seen == ["http://127.0.0.1:28085/ready"]
    source = Path(adapter_script_slot.__file__).read_text()
    assert "url-authority-ok" not in source
