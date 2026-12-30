# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Opens a pull request through ``onex scm`` (pr-list, pr-create), with no shell."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Sequence

from omnimarket.handlers.declared_repositories import owner_repo


def scm_argv(
    onex: Sequence[str], verb: str, repo: str, bus_lane: str, *options: str
) -> list[str]:
    """``onex scm <verb>`` over ``repo``; the one place the node names a repository to the CLI."""
    return [*onex, "scm", verb, owner_repo(repo), "--bus-lane", bus_lane, *options]


class OnexScmPrOpener:
    def __init__(
        self,
        onex: Sequence[str] = ("onex",),
        bus_lane: str = "dev",
        timeout_s: float = 600.0,
        run: Callable[..., subprocess.CompletedProcess[str]] | None = None,
    ) -> None:
        self._onex = tuple(onex)
        self._bus_lane = bus_lane
        self._timeout_s = timeout_s
        self._run = run

    def has_open_pr(self, repo: str, branch: str) -> bool:
        done = (self._run or subprocess.run)(
            scm_argv(self._onex, "pr-list", repo, self._bus_lane, "--limit", "300"),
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
        argv = scm_argv(
            self._onex, "pr-create", repo, self._bus_lane, "--head", branch,
            "--lane", lane, "--title", title, "--body-file", body_file,
        )  # fmt: skip
        if base:
            argv += ["--base", base]
        done = (self._run or subprocess.run)(
            argv, capture_output=True, text=True, timeout=self._timeout_s, check=False
        )
        return done.returncode, (done.stdout + done.stderr)
