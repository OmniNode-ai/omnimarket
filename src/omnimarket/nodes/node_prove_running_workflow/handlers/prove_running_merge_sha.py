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


class ScmVerbUnavailableError(RuntimeError):
    """The scm verb could not answer (no such command, exit 2, or any failure that is not "PR not found")."""


_NOT_FOUND = "not found"
_NO_SUCH_COMMAND = "no such command"
_USAGE_EXIT = 2


class CliMergeShaResolver:
    """The merge sha through ``onex scm pr-merge-commit`` (the PR watcher state and the clones, never GitHub).

    ``onex_bin`` is the declared binary (``ONEX_SCM_BIN``); an empty value falls back to ``onex`` on the PATH. The
    resolver returns ``None`` only when the verb answers that the PR is not found (or is not merged); a binary with no
    ``scm`` group, an exit of 2 or any other failure raises, so the starter step fails once instead of every change
    being written as unread.
    """

    def __init__(
        self,
        owner: str,
        override_argv: tuple[str, ...] = (),
        *,
        onex_bin: str = "",
    ) -> None:
        self._owner = owner
        self._override_argv = override_argv
        self._onex_bin = onex_bin.strip() or "onex"

    def merge_sha(self, repository: str, number: int) -> str | None:
        change_key = f"{repository}#{number}"
        argv = (
            [*self._override_argv, change_key]
            if self._override_argv
            else [
                self._onex_bin,
                "scm",
                "pr-merge-commit",
                f"{self._owner}/{change_key}",
            ]
        )
        proc = subprocess.run(argv, capture_output=True, text=True, check=False)
        if self._override_argv:
            lines = proc.stdout.strip().splitlines()
            return lines[-1].strip() if proc.returncode == 0 and lines else None
        output = f"{proc.stdout}\n{proc.stderr}".lower()
        if proc.returncode == _USAGE_EXIT or _NO_SUCH_COMMAND in output:
            raise ScmVerbUnavailableError(
                f"{argv[0]} scm pr-merge-commit unavailable (exit {proc.returncode}): "
                f"{(proc.stderr or proc.stdout).strip()[:300]}"
            )
        if proc.returncode == 0:
            return parse_merge_sha(proc.stdout)
        if _NOT_FOUND in output:
            return None
        raise ScmVerbUnavailableError(
            f"{argv[0]} scm pr-merge-commit failed (exit {proc.returncode}): "
            f"{(proc.stderr or proc.stdout).strip()[:300]}"
        )
