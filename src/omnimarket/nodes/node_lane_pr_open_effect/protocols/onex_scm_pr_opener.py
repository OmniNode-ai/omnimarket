# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Opens a pull request through ``onex scm`` (pr-list, pr-create), with no shell."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence


class OnexScmPrOpener:
    def __init__(
        self,
        onex: Sequence[str] = ("onex",),
        bus_lane: str = "dev",
        timeout_s: float = 600.0,
    ) -> None:
        self._onex = tuple(onex)
        self._bus_lane = bus_lane
        self._timeout_s = timeout_s

    def has_open_pr(self, repo: str, branch: str) -> bool:
        done = subprocess.run(
            [
                *self._onex,
                "scm",
                "pr-list",
                repo,
                "--bus-lane",
                self._bus_lane,
                "--limit",
                "300",
            ],
            capture_output=True,
            text=True,
            timeout=self._timeout_s,
            check=False,
        )
        if done.returncode != 0:
            raise RuntimeError(f"pr-list rc={done.returncode}: {done.stderr[-300:]}")
        line = next(
            (ln for ln in reversed(done.stdout.splitlines()) if ln.startswith("{")), ""
        )
        prs = json.loads(line)["result"]["prs"]
        return any(str(pr.get("head_ref")) == branch for pr in prs)

    def create_pr(
        self,
        repo: str,
        branch: str,
        base: str | None,
        title: str,
        body_file: str,
        lane: str,
    ) -> tuple[int, str]:
        argv = [
            *self._onex, "scm", "pr-create", repo, "--head", branch,
            "--lane", lane, "--bus-lane", self._bus_lane, "--title", title,
            "--body-file", body_file,
        ]  # fmt: skip
        if base:
            argv += ["--base", base]
        done = subprocess.run(
            argv, capture_output=True, text=True, timeout=self._timeout_s, check=False
        )
        return done.returncode, (done.stdout + done.stderr)
