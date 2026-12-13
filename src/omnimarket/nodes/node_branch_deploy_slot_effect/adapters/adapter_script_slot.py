# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The slot effect's real adapters: the infra pre-PR slot scripts and the PR watcher's open-head listing (OMN-24027).

``ScriptPreprSlot`` drives the one sanctioned slot entrypoint (``prepr_verify_lane.sh --composed-omnimarket``) and its
teardown counterpart; it never touches a declared lane, because those scripts refuse every lane by name. Every setting
is a constructor argument: this node reads no overlay.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import subprocess
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path

from omnimarket.nodes.node_branch_deploy_slot_effect.protocols.protocol_prepr_slot import (
    SlotStepError,
)

RunCommand = Callable[[Sequence[str]], tuple[int, str]]
HttpStatus = Callable[[str], int]

_TAIL_CHARS = 300
# The slot's readiness port is published on this host's loopback address (the stdlib constant, not a typed endpoint).
_LOOPBACK_HOST = str(ipaddress.IPv4Address(socket.INADDR_LOOPBACK))
_OPEN_HEAD_LINE = re.compile(
    r"^(?P<repo>[\w.-]+)#(?P<number>\d+) .*\bhead=(?P<sha>[0-9a-f]{40})\b"
)


def _subprocess_run(argv: Sequence[str]) -> tuple[int, str]:
    done = subprocess.run(argv, capture_output=True, text=True, check=False)
    return done.returncode, done.stdout + done.stderr


def _urllib_status(url: str) -> int:
    try:
        with urllib.request.urlopen(url, timeout=10) as answer:
            return int(answer.status)
    except Exception:
        return 0


class ScriptPreprSlot:
    """One pre-PR slot driven through the infra scripts, claimed by an exclusive claim file per slot."""

    def __init__(
        self,
        script_dir: Path,
        claim_dir: Path,
        clone: Path,
        worktree_root: Path,
        descriptor_root: Path,
        slot_numbers: tuple[int, ...] = (1, 2),
        ready_ports: dict[int, int] | None = None,
        run: RunCommand | None = None,
        http_status: HttpStatus | None = None,
    ) -> None:
        self._script_dir = script_dir
        self._claim_dir = claim_dir
        self._clone = clone
        self._worktree_root = worktree_root
        self._descriptor_root = descriptor_root
        self._slot_numbers = slot_numbers
        self._ready_ports = ready_ports or {1: 28085, 2: 38085}
        self._run = run or _subprocess_run
        self._http_status = http_status or _urllib_status
        self._worktrees: dict[int, Path] = {}

    def _claim_path(self, slot: int) -> Path:
        return self._claim_dir / f"slot-{slot}.claim"

    def _descriptor_path(self, slot: int) -> Path:
        return self._descriptor_root / f"slot-{slot}" / "descriptor.json"

    def acquire(self, reason: str) -> int:
        self._claim_dir.mkdir(parents=True, exist_ok=True)
        for slot in self._slot_numbers:
            try:
                fd = os.open(
                    self._claim_path(slot), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600
                )
            except FileExistsError:
                continue
            with os.fdopen(fd, "w") as claim:
                claim.write(reason)
            return slot
        raise SlotStepError("no free pre-PR slot")

    def compose(self, slot: int, repo: str, head_sha: str, reason: str) -> None:
        worktree = self._worktree_root / f"slot-{slot}-{head_sha[:12]}"
        self._worktrees[slot] = worktree
        self._must(
            [
                "git",
                "-C",
                str(self._clone),
                "worktree",
                "add",
                "--detach",
                str(worktree),
                head_sha,
            ],
            "worktree add",
        )
        self._must(
            [
                str(self._script_dir / "prepr_verify_lane.sh"),
                "--slot", str(slot),
                "--worktree", str(worktree),
                "--composed-omnimarket", str(worktree),
                "--descriptor-out", str(self._descriptor_path(slot)),
                "--reason", reason,
            ],
            "prepr_verify_lane",
        )  # fmt: skip

    def read_ready(self, slot: int) -> bool:
        status = self._http_status(
            f"http://{_LOOPBACK_HOST}:{self._ready_ports[slot]}/ready"
        )
        return 200 <= status < 300

    def read_descriptor(self, slot: int) -> tuple[str, str]:
        try:
            document = json.loads(self._descriptor_path(slot).read_text())
            composed = document["composed"]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise SlotStepError(
                f"slot descriptor unreadable: {type(exc).__name__}"
            ) from exc
        if not composed:
            return "", ""
        try:
            return str(composed["omnimarket"]["commit"]), str(
                composed["omnimarket"]["image_id"]
            )
        except (KeyError, TypeError) as exc:
            raise SlotStepError(
                "slot descriptor composed block names no omnimarket"
            ) from exc

    def release(self, slot: int, reason: str) -> None:
        code, output = self._run(
            [
                str(self._script_dir / "prepr_teardown_slot.sh"),
                "--slot", str(slot),
                "--reason", reason,
            ]
        )  # fmt: skip
        worktree = self._worktrees.pop(slot, None)
        if worktree is not None:
            self._run(
                [
                    "git",
                    "-C",
                    str(self._clone),
                    "worktree",
                    "remove",
                    "--force",
                    str(worktree),
                ]
            )
        if code != 0:
            # The slot stays claimed: a slot that did not tear down is not free to hand out again.
            raise SlotStepError(
                f"prepr_teardown_slot exit {code}: {output[-_TAIL_CHARS:]}"
            )
        self._claim_path(slot).unlink(missing_ok=True)

    def _must(self, argv: Sequence[str], step: str) -> None:
        code, output = self._run(argv)
        if code != 0:
            raise SlotStepError(f"{step} exit {code}: {output[-_TAIL_CHARS:]}")


class WatcherOpenHeads:
    """The open pull requests of a repository from the PR watcher's open-head listing."""

    def __init__(self, argv: Sequence[str], run: RunCommand | None = None) -> None:
        self._argv = list(argv)
        self._run = run or _subprocess_run

    def open_heads(self, repo: str) -> tuple[dict[int, str], str | None]:
        code, output = self._run([*self._argv, repo])
        if code != 0 or output.startswith("PR-STATE STALE"):
            return {}, output[:200]
        heads: dict[int, str] = {}
        for line in output.splitlines():
            match = _OPEN_HEAD_LINE.match(line)
            if match is not None and match["repo"] == repo:
                heads[int(match["number"])] = match["sha"]
        return heads, None
