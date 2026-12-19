# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The sanctioned ``onex scm`` and PR-claim adapters of node_lane_verdict_close_effect (OMN-27913).

The first draft of this module came from a lab model; every call, parse and failure path was reviewed and edited here.
"""

from __future__ import annotations

import json
import subprocess

from omnimarket.nodes.node_lane_verdict_close_effect.models import ModelPrLive

OWNER = "OmniNode-ai"


def target_of(key: str, owner: str = OWNER) -> str:
    """``<owner>/<repo>#<n>`` for a key that is ``<repo>#<n>`` or already carries its owner."""
    return key if "/" in key else f"{owner}/{key}"


class ScmCliPrWrites:
    """The PR claim, the verdict comment and the close, each one sanctioned write."""

    def __init__(self, lane: str, clones_root: str, owner: str = OWNER) -> None:
        self._lane = lane
        self._root = clones_root
        self._owner = owner

    def claim(self, key: str) -> None:
        subprocess.run(
            [
                "python3",
                f"{self._root}/omniclaude/scripts/pr_claim_registry_cli.py",
                "claim",
                target_of(key, self._owner).lower(),
                "--action",
                "close",
            ],
            check=True,
        )

    def comment(self, key: str, body: str) -> None:
        subprocess.run(
            [
                "onex",
                "scm",
                "pr-comment",
                target_of(key, self._owner),
                "--lane",
                self._lane,
                "--body",
                body,
            ],
            check=True,
        )

    def close(self, key: str) -> None:
        subprocess.run(
            [
                "onex",
                "scm",
                "pr-close",
                target_of(key, self._owner),
                "--lane",
                self._lane,
            ],
            check=True,
        )


def _net_diff(clone: str, base: str, head_ref: str) -> tuple[int, int, int] | None:
    """Additions, deletions and files of the PR's net diff against its base, or None when it cannot be read."""
    try:
        done = subprocess.run(
            [
                "git",
                "-C",
                clone,
                "diff",
                "--numstat",
                f"origin/{base}...origin/{head_ref}",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
    except (subprocess.CalledProcessError, OSError):
        return None
    added = removed = files = 0
    for line in done.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        files += 1
        try:
            added += 0 if parts[0] == "-" else int(parts[0])
            removed += 0 if parts[1] == "-" else int(parts[1])
        except ValueError:
            return None
    return added, removed, files


class ScmCliPrLiveRead:
    """One live read: ``onex scm pr-view`` for state and head, the canonical clone for the net diff."""

    def __init__(self, clones_root: str, owner: str = OWNER) -> None:
        self._root = clones_root
        self._owner = owner

    def read(self, key: str) -> ModelPrLive | None:
        target = target_of(key, self._owner)
        done = subprocess.run(
            ["onex", "scm", "pr-view", target], capture_output=True, text=True
        )
        if done.returncode != 0:
            return None
        try:
            result = json.loads(done.stdout).get("result")
            state = str(result["state"])
            head = str(result["head_sha"])
            base = str(result["base"])
            head_ref = str(result["head_ref"])
        except (ValueError, KeyError, TypeError, AttributeError):
            return None
        repo = target.split("/", 1)[1].partition("#")[0]
        diff = _net_diff(f"{self._root}/{repo}", base, head_ref)
        if diff is None:
            return ModelPrLive(state=state, head=head)
        return ModelPrLive(
            state=state,
            head=head,
            additions=diff[0],
            deletions=diff[1],
            changed_files=diff[2],
        )
