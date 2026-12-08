# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The merge sha of a merged change, read through ``onex scm pr-merge-commit`` (the PR watcher state and the clones)."""

from __future__ import annotations

import json
import subprocess


def _is_sha(token: object) -> bool:
    return (
        isinstance(token, str)
        and len(token) == 40
        and all(c in "0123456789abcdef" for c in token)
    )


def parse_merge_sha(stdout: str) -> str | None:
    """The merge sha in ``onex scm pr-merge-commit`` output: the verb's JSON line (``result.merge_commit_sha``), or a
    bare 40-hex token on an older verb that printed one."""
    for line in reversed(stdout.splitlines()):
        try:
            doc = json.loads(line)
        except ValueError:
            continue
        result = doc.get("result") if isinstance(doc, dict) else None
        sha = result.get("merge_commit_sha") if isinstance(result, dict) else None
        if _is_sha(sha):
            return str(sha)
    for token in reversed(stdout.split()):
        if _is_sha(token):
            return token
    return None


class MergeShaToolError(RuntimeError):
    """The scm verb could not run (no such command, exit 2, or output that is neither a sha nor a not-found answer).

    Raised so the step fails once; returning None here would write one ``merge sha unread`` row per change."""


def _says_not_found(stdout: str) -> bool:
    for line in reversed(stdout.splitlines()):
        try:
            doc = json.loads(line)
        except ValueError:
            continue
        result = doc.get("result") if isinstance(doc, dict) else None
        if isinstance(result, dict) and "merge_commit_sha" in result:
            return True
    return "not found" in stdout.lower()


class CliMergeShaResolver:
    """The merge sha through ``onex scm pr-merge-commit`` (the PR watcher state and the clones, never GitHub).

    ``scm_bin`` is the onex binary, taken from the declared ``ONEX_SCM_BIN`` setting by the runtime."""

    def __init__(
        self,
        owner: str,
        override_argv: tuple[str, ...] = (),
        scm_bin: str = "onex",
    ) -> None:
        self._owner = owner
        self._override_argv = override_argv
        self._scm_bin = scm_bin or "onex"

    def merge_sha(self, repository: str, number: int) -> str | None:
        change_key = f"{repository}#{number}"
        argv = (
            [*self._override_argv, change_key]
            if self._override_argv
            else [
                self._scm_bin,
                "scm",
                "pr-merge-commit",
                f"{self._owner}/{change_key}",
            ]
        )
        try:
            proc = subprocess.run(argv, capture_output=True, text=True, check=False)
        except OSError as exc:
            raise MergeShaToolError(f"{argv[0]} cannot run: {exc}") from exc
        if self._override_argv:
            lines = proc.stdout.strip().splitlines()
            return lines[-1].strip() if proc.returncode == 0 and lines else None
        combined = f"{proc.stdout}\n{proc.stderr}"
        if proc.returncode == 2 or "No such command" in combined:
            raise MergeShaToolError(
                f"{self._scm_bin} scm pr-merge-commit exited {proc.returncode}: "
                f"{combined.strip()[-300:]}"
            )
        sha = parse_merge_sha(proc.stdout)
        if sha is not None:
            return sha
        if _says_not_found(proc.stdout):
            return None
        raise MergeShaToolError(
            f"{self._scm_bin} scm pr-merge-commit exited {proc.returncode} with no sha and no "
            f"not-found answer: {combined.strip()[-300:]}"
        )
