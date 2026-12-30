# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A job's declared limit, read from its workflow file in the registry clone.

The runner's job message does not carry the limit. The file is read at the workflow's commit when the clone
holds it, else at the clone's default branch (a pull request's merge commit is never in the clone).
"""

from __future__ import annotations

import re
import subprocess
from importlib.resources import files
from pathlib import Path

import yaml

from omnimarket.nodes.node_ci_job_record_collect_effect.models import (
    ModelDeclaredLimit,
)

#: The limit GitHub applies to a job that declares none.
_UNDECLARED_MINUTES: int = yaml.safe_load(
    (
        files("omnimarket.nodes.node_ci_job_record_collect_effect") / "contract.yaml"
    ).read_text(encoding="utf-8")
)["settings"]["defaults"]["undeclared_job_limit_minutes"]
_NAME = re.compile(r"^[A-Za-z0-9._-]+$")
_UNKNOWN = ModelDeclaredLimit(minutes=None, source="unknown")


class CloneDeclaredLimits:
    def __init__(self, registry_root: Path) -> None:
        self._root = registry_root

    def declared(
        self, *, repository: str, path: str, sha: str, job: str, timeout_s: float
    ) -> ModelDeclaredLimit:
        name = repository.rsplit("/", 1)[-1]
        if not _NAME.match(name) or name.startswith("."):
            return _UNKNOWN
        for ref, source in (
            (sha, "workflow_at_sha"),
            ("refs/remotes/origin/HEAD", "workflow_at_default"),
        ):
            text = self._show(self._root / name, f"{ref}:{path}", timeout_s)
            if text is None:
                continue
            try:
                entry = yaml.safe_load(text)["jobs"][job]
                minutes = entry.get("timeout-minutes", _UNDECLARED_MINUTES)
            except (yaml.YAMLError, KeyError, TypeError, AttributeError):
                return _UNKNOWN
            # An expression is evaluated by the server only.
            if not isinstance(minutes, int) or minutes < 1:
                return _UNKNOWN
            return ModelDeclaredLimit(minutes=minutes, source=source)
        return _UNKNOWN

    def _show(self, clone: Path, spec: str, timeout_s: float) -> str | None:
        if not clone.is_dir():
            return None
        done = subprocess.run(
            ["git", "-C", str(clone), "show", "--end-of-options", spec],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        return done.stdout if done.returncode == 0 else None
