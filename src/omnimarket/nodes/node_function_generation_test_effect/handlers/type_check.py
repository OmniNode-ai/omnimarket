# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The repository's strict type check on the sources of one test request (OMN-28423).

The settings below are the repository's ``[tool.mypy]`` and ``[tool.pydantic-mypy]``; a test holds them equal.
Exemplar: node_mypy_check_effect. A check that cannot run is no verdict, never a pass.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import subprocess
import sys
import tempfile
from functools import cache
from importlib.machinery import PathFinder
from pathlib import Path

from omnimarket.models.function_generation import (
    TYPE_CHECK,
    ModelCheckResult,
    ModelTypeIdentity,
    sources_digest,
)

SETTINGS = """[mypy]
strict = True
plugins = pydantic.mypy
python_version = 3.12
namespace_packages = True
explicit_package_bases = True

[pydantic-mypy]
init_forbid_extra = True
init_typed = False
warn_required_dynamic_aliases = True
warn_untyped_fields = True
"""
_TARGET = "artifact.py"


class TypeCheckNotRunError(RuntimeError):
    """The check did not judge the sources."""


@cache
def _dependency_cache() -> tempfile.TemporaryDirectory[str]:
    """What mypy read of installed packages, kept for the life of the process."""
    return tempfile.TemporaryDirectory(prefix="function_generation_mypy_")


def _tool() -> str:
    if importlib.util.find_spec("mypy") is None:
        raise TypeCheckNotRunError("mypy is not installed where the runner runs")
    from mypy.version import __version__

    return f"mypy {__version__}"


def _errors_of(source: str, limit_seconds: int) -> str:
    """The error lines of one source, empty when it passes."""
    with tempfile.TemporaryDirectory(prefix="function_generation_types_") as tmp:
        root = Path(tmp)
        (root / "mypy.ini").write_text(SETTINGS, encoding="utf-8")
        (root / _TARGET).write_text(source, encoding="utf-8", errors="replace")
        try:
            done = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-B",
                    "-m",
                    "mypy",
                    "--config-file=mypy.ini",
                    f"--cache-dir={_dependency_cache().name}",
                    "--no-error-summary",
                    "--no-color-output",
                    _TARGET,
                ],
                cwd=root,
                env={},
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
                timeout=limit_seconds,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise TypeCheckNotRunError(f"mypy did not run: {exc}") from exc
    found = [
        line
        for line in done.stdout.splitlines()
        if line.startswith(f"{_TARGET}:") and ": error:" in line
    ]
    if done.returncode == 0:
        return ""
    if not found:
        raise TypeCheckNotRunError(
            f"mypy exit {done.returncode} without a verdict: "
            f"{(done.stdout + done.stderr).strip()[-300:]}"
        )
    return "\n".join(found[:5])


def _module_files(name: str) -> list[Path]:
    """The source files of one module, found without importing it or a parent."""
    parts = name.split(".")
    spec = importlib.util.find_spec(parts[0])
    for end in range(2, len(parts) + 1):
        if spec is None:
            break
        spec = PathFinder.find_spec(
            ".".join(parts[:end]), spec.submodule_search_locations
        )
    if spec is None or spec.origin is None:
        return []
    origin = Path(spec.origin)
    if spec.submodule_search_locations is not None:
        # A package may hand on a type defined in a module under it.
        return sorted(origin.parent.rglob("*.py"))
    return [origin] if origin.is_file() else []


def _revisions(source: str) -> str:
    """One digest over every module the source imports."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
        elif isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
    importlib.invalidate_caches()
    digest = hashlib.sha256()
    for name in sorted(names):
        digest.update(name.encode("utf-8"))
        for path in _module_files(name):
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def check_types(sources: tuple[str, ...], limit_seconds: int) -> ModelCheckResult:
    """One result for all sources, bound to them, the settings and the tool version."""
    tool = _tool()
    errors = "\n".join(e for s in sources if (e := _errors_of(s, limit_seconds)))
    identity = ModelTypeIdentity(
        sources=sources_digest(sources),
        settings=hashlib.sha256(SETTINGS.encode("utf-8")).hexdigest(),
        tool=tool,
        # The last source is the assembled one, with the run's own import lines.
        modules=_revisions(sources[-1]),
    )
    return ModelCheckResult(
        check_id=TYPE_CHECK,
        passed=not errors,
        error=errors,
        detail=identity.model_dump_json(),
    )


__all__ = ["SETTINGS", "TypeCheckNotRunError", "check_types"]
