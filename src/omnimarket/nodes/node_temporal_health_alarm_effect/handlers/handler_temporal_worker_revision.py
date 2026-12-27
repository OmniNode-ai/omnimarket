# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether the checkout a Temporal worker serves has advanced past what the worker loaded (OMN-26935).

A worker holds the code of the minute it started. The start reading records the checkout's revision and the files of
``src/`` that the hosted worker modules import, followed through ``import`` statements (those inside functions too). A
later reading names the files of that set that differ between the loaded revision and the checkout's current one. A
module loaded by name at run time (``importlib``) and an installed dependency are not followed.
"""

from __future__ import annotations

import ast
import subprocess
from collections.abc import Iterator
from pathlib import Path

from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.handlers.process_environment import process_environment
from omnimarket.nodes.node_temporal_health_alarm_effect.models.model_temporal_worker_revision import (
    ModelTemporalWorkerRevisionRequest,
    ModelTemporalWorkerRevisionResult,
)


def _source(src: Path, module: str) -> Path | None:
    base = src.joinpath(*module.split("."))
    for path in (base / "__init__.py", base.with_suffix(".py")):
        if path.is_file():
            return path
    return None


def _imports(path: Path, package: list[str]) -> Iterator[str]:
    try:
        tree = ast.parse(path.read_bytes())
    except (OSError, SyntaxError, ValueError):
        return
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            parent = package[: len(package) - node.level + 1] if node.level else []
            base = ".".join([*parent, *([node.module] if node.module else [])])
            if base:
                yield base
                yield from (f"{base}.{alias.name}" for alias in node.names)


def imported_files(project: Path, modules: tuple[str, ...]) -> frozenset[str]:
    """The files under ``src/`` that the modules import, as paths relative to the checkout."""
    src = project / "src"
    # ``python -m <package>`` runs its __main__.
    pending = [*modules, *(f"{module}.__main__" for module in modules)]
    seen: set[str] = set()
    files: set[str] = set()
    while pending:
        module = pending.pop()
        if module in seen:
            continue
        seen.add(module)
        path = _source(src, module)
        if path is None:
            continue
        files.add(path.relative_to(project).as_posix())
        parts = module.split(".")
        package = parts if path.name == "__init__.py" else parts[:-1]
        pending.extend(".".join(parts[:end]) for end in range(1, len(parts)))
        pending.extend(_imports(path, package))
    return frozenset(files)


def _git(request: ModelTemporalWorkerRevisionRequest, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(request.project), *args],
        capture_output=True,
        text=True,
        check=True,
        # A git hook's GIT_DIR overrides -C and would read another repository.
        env=scrub_git_location_env(process_environment()),
        timeout=request.git_timeout_s,
    ).stdout


class HandlerTemporalWorkerRevision:
    """Read the checkout's revision, and the imported files that differ from the loaded one."""

    def handle(
        self, request: ModelTemporalWorkerRevisionRequest
    ) -> ModelTemporalWorkerRevisionResult:
        loaded = request.loaded_revision
        files = request.loaded_files
        changed: tuple[str, ...] = ()
        try:
            revision = _git(request, "rev-parse", "HEAD").strip()
            if not loaded:
                files = imported_files(request.project, request.modules)
            elif revision != loaded:
                names = _git(
                    request,
                    "diff",
                    "--name-only",
                    "--no-renames",
                    "-z",
                    loaded,
                    revision,
                )
                changed = tuple(sorted(files.intersection(names.split("\0"))))
        except (OSError, subprocess.SubprocessError) as error:
            return ModelTemporalWorkerRevisionResult(
                revision=loaded, loaded_files=files, error=type(error).__name__
            )
        return ModelTemporalWorkerRevisionResult(
            revision=revision, loaded_files=files, changed_files=changed
        )
