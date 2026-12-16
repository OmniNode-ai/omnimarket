# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Scoped normalization symmetry checker.

Reads every ``*.py`` under *root* as plain text, keeps only files whose
text contains ``TopicBase``, parses those, and collects candidate model
names via a recording registry.  For every other file whose text matches
``class\\s+<Name>\\b`` for a collected name, that file is parsed too.
Finally ``scan_source_modules`` is called on the union (sorted by path)
and the findings are returned.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from omnibase_core.validation.checker_normalization_symmetry import (
    ModelAlias,
    ModelPydanticSchema,
    ModelRegistry,
    NormalizationSymmetryChecker,
    SourceModule,
    SymmetryFinding,
    parse_source_module,
    scan_source_modules,
)


@dataclass(frozen=True)
class _RecordingRegistry(ModelRegistry):
    """A ``ModelRegistry`` that resolves nothing and records the model names asked for.

    ``resolve(alias, module_names)`` records ``alias.model_name`` and returns
    ``None`` so the checker never needs real Pydantic schemas.
    """

    candidates: set[str] = field(default_factory=set)

    def resolve(
        self, alias: ModelAlias, current_module_names: frozenset[str]
    ) -> ModelPydanticSchema | None:
        self.candidates.add(alias.model_name)
        return None


def _read_py_files(root: Path) -> list[tuple[Path, str]]:
    """Return ``(path, text)`` for every ``*.py`` under *root*.

    Files are sorted by path, read as UTF-8, and files that raise
    ``OSError`` are silently skipped.
    """
    result: list[tuple[Path, str]] = []
    for path in sorted(root.rglob("*.py")):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        result.append((path, text))
    return result


def scoped_scan(root: Path) -> list[SymmetryFinding]:
    """Run a scoped normalization-symmetry check over *root*.

    Only files containing ``TopicBase`` are fully parsed first.  Model
    names referenced by those files are then searched for in the
    remaining files via ``class\\s+<Name>\\b``; matching files are
    parsed as well.  The union of parsed modules is passed to
    ``scan_source_modules`` and the findings are returned.
    """
    all_files = _read_py_files(root)

    # Step 1 - keep files whose text contains "TopicBase".
    topic_files: list[tuple[Path, str]] = [
        (p, t) for p, t in all_files if "TopicBase" in t
    ]
    topic_paths: set[Path] = {p for p, _ in topic_files}

    # Step 2 - parse topic files and collect candidate model names.
    topic_modules: list[SourceModule] = []
    registry = _RecordingRegistry(by_name={}, by_qualified_name={})
    for path, source in topic_files:
        module = parse_source_module(root, path, source)
        if module is not None:
            topic_modules.append(module)
            checker = NormalizationSymmetryChecker(
                str(path),
                module_names=module.module_names,
                model_registry=registry,
            )
            checker.visit(module.tree)

    # Step 3 - parse additional files that define a collected name.
    extra_modules: list[SourceModule] = []
    if registry.candidates:
        for path, text in all_files:
            if path in topic_paths:
                continue
            for name in registry.candidates:
                if re.search(rf"class\s+{re.escape(name)}\b", text):
                    module = parse_source_module(root, path, text)
                    if module is not None:
                        extra_modules.append(module)
                    break

    # Step 4 - union sorted by path, then scan.
    union = sorted(
        topic_modules + extra_modules,
        key=lambda m: m.path,
    )
    return scan_source_modules(union)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry-point mirroring ``runtime_normalization_symmetry_check.main``.

    Accepts optional positional directory arguments (default ``"src"``),
    prints each finding's ``.message`` to *stderr*, and returns ``1``
    when any findings exist, ``0`` otherwise.
    """
    if argv is None:
        argv = sys.argv[1:]

    dirs = list(argv) if argv else ["src"]
    exit_code = 0

    for dir_str in dirs:
        root = Path(dir_str)
        findings = scoped_scan(root)
        for finding in findings:
            sys.stderr.write(finding.message + "\n")
        if findings:
            exit_code = 1

    return exit_code


if __name__ == "__main__":
    sys.exit(main())
