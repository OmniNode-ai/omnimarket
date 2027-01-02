# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The live reads and the three writes of the lane verdict close, through ``onex scm`` and the PR claim registry.

A pull request is read with ``onex scm pr-view`` (state, head, title, author); its net diff is read from the
canonical clone with ``git diff --numstat``, and a diff that cannot be read stays None, which the rule
treats as not empty. The claim is the registry CLI's ``claim --action close``; the comment and the close are
``onex scm pr-comment`` and ``onex scm pr-close``. No call reads GitHub directly.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path

from omnimarket.nodes.node_lane_verdict_close_effect.models import ModelLivePr

Runner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]
_CALL_BUDGET = 120


def _run(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(argv),
        capture_output=True,
        text=True,
        timeout=_CALL_BUDGET,
        check=False,
    )


def _result_of(stdout: str) -> dict[str, object] | None:
    """The ``result`` object of the last JSON line of an ``onex scm`` answer."""
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                answer = json.loads(line)
            except ValueError:
                return None
            result = answer.get("result") if isinstance(answer, dict) else None
            return result if isinstance(result, dict) else None
    return None


class OnexScmGateway:
    """``ProtocolPrScm`` over the onex CLI, the registry's claim CLI and the canonical clones."""

    def __init__(
        self,
        onex: str,
        claim_cli: str,
        registry_root: Path,
        lane: str,
        runner: Runner = _run,
    ) -> None:
        self._onex = onex
        self._claim_cli = claim_cli
        self._home = registry_root
        self._lane = lane
        self._run = runner

    def _view(self, ref: str) -> dict[str, object] | None:
        done = self._run([self._onex, "scm", "pr-view", ref])
        return _result_of(done.stdout) if done.returncode == 0 else None

    def read_state(self, ref: str) -> str | None:
        view = self._view(ref)
        if view is None:
            return None
        if view.get("merged_at"):
            return "MERGED"
        return str(view.get("state") or "") or None

    def read_pr(self, ref: str) -> ModelLivePr | None:
        view = self._view(ref)
        if view is None or not view.get("head_sha"):
            return None
        author = str(view.get("author") or "")
        additions, deletions, files = self._net_diff(
            ref, str(view.get("base") or ""), str(view["head_sha"])
        )
        return ModelLivePr(
            state=str(view.get("state") or ""),
            head=str(view["head_sha"]),
            title=str(view.get("title") or ""),
            author_is_bot=author.endswith("[bot]") or author.startswith("app/"),
            additions=additions,
            deletions=deletions,
            changed_files=files,
        )

    def _net_diff(
        self, ref: str, base: str, head: str
    ) -> tuple[int | None, int | None, int | None]:
        repo = ref.split("/", 1)[-1].split("#", 1)[0]
        done = self._run(
            [
                "git",
                "-C",
                str(self._home / repo),
                "diff",
                "--numstat",
                f"origin/{base}...{head}",
            ]
        )
        if done.returncode != 0 or not base:
            return None, None, None
        added = removed = files = 0
        for line in done.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) < 3:
                continue
            files += 1
            added += int(parts[0]) if parts[0].isdigit() else 1
            removed += int(parts[1]) if parts[1].isdigit() else 1
        return added, removed, files

    def claim(self, ref: str) -> bool:
        done = self._run(
            ["python3", self._claim_cli, "claim", ref.lower(), "--action", "close"]
        )
        return done.returncode == 0

    def comment(self, ref: str, body: str) -> bool:
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "comment.md"
            path.write_text(body, encoding="utf-8")
            done = self._run(
                [
                    self._onex,
                    "scm",
                    "pr-comment",
                    ref,
                    "--lane",
                    self._lane,
                    "--body-file",
                    str(path),
                ]
            )
        return done.returncode == 0

    def close(self, ref: str) -> bool:
        done = self._run([self._onex, "scm", "pr-close", ref, "--lane", self._lane])
        return done.returncode == 0


__all__ = ["OnexScmGateway"]
