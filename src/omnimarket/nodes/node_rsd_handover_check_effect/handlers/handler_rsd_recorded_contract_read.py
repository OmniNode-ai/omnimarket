# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the regular blob ``contracts/<ticket>.yaml`` at one commit of a local repository (OMN-28584).

Nothing is checked out, fetched or run from the file; replace refs and lazy fetches are off. It
decides nothing about the contract.
"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

from omnimarket.models.model_rsd_recorded_contract import ModelRsdRecordedContract
from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_recorded_contract_read import (
    ModelRsdRecordedContractRequest,
)

_REGULAR_MODES = frozenset({"100644", "100755"})
# Variables a hook exports that would point git at another repository than ``-C`` names.
_DROPPED = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    unset = [arg for name in _DROPPED for arg in ("-u", name)]
    return subprocess.run(
        [
            "env",
            *unset,
            "GIT_NO_LAZY_FETCH=1",
            "GIT_NO_REPLACE_OBJECTS=1",
            "git",
            "-C",
            str(root),
            *args,
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
    )


class HandlerRsdRecordedContractRead:
    """One request in; the blob, or the reason it is unavailable, out."""

    def handle(
        self, request: ModelRsdRecordedContractRequest
    ) -> ModelRsdRecordedContract:
        path = f"contracts/{request.expected_ticket}.yaml"

        def unavailable(why: str) -> ModelRsdRecordedContract:
            return ModelRsdRecordedContract(
                expected_ticket=request.expected_ticket,
                commit=request.commit,
                path=path,
                unavailable=why,
            )

        root = request.repository_path
        if not root.is_dir():
            return unavailable("repository not found")
        kind = _git(root, "cat-file", "-t", request.commit)
        if kind.returncode != 0 or kind.stdout.strip() != b"commit":
            return unavailable("commit not found")
        tree = _git(root, "ls-tree", "--full-tree", request.commit, "--", path)
        entry = tree.stdout.decode("utf-8", "replace").split()
        if tree.returncode != 0:
            return unavailable("tree listing failed")
        if not entry:
            return unavailable("no file at the conventional path")
        if entry[0] not in _REGULAR_MODES or entry[1] != "blob":
            return unavailable("not a regular blob")
        blob = _git(root, "cat-file", "blob", entry[2])
        if blob.returncode != 0:
            return unavailable("blob unreadable")
        try:
            text = blob.stdout.decode("utf-8")
        except UnicodeDecodeError:
            return unavailable("not UTF-8")
        return ModelRsdRecordedContract(
            expected_ticket=request.expected_ticket,
            commit=request.commit,
            path=path,
            sha256=hashlib.sha256(blob.stdout).hexdigest(),
            text=text,
        )
