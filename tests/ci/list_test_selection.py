# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Print the list tests of the tree, for the Joined Tree List Tests job (OMN-28718).

A list test reads a committed list against the tree. Find direct readers and tests that reach the list
through an imported module. Keep the name-based checks for tests that build paths at runtime.
"""

from __future__ import annotations

import ast
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path

from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.nodes.node_test_selection_selector_compute.adapters.source_text_file import (
    SourceTextFile,
)
from omnimarket.nodes.node_test_selection_selector_compute.handlers.handler_test_path_resolution import (
    _importing_tests,
    dotted_module,
)

_SOURCE = SourceTextFile()

# Lists kept beside tests can have domain-specific names. Include their data files even
# when the file name alone does not identify a list. Keep contracts and fixtures out.
_LIST_FILE = re.compile(
    r"(?:^|/)[^/]*(?:allow_?list|baseline|ceiling|census|inventory|ownership|ratchet|_list)[^/]*\.(?:json|toml|txt|ya?ml)$"
    r"|^\.onex_ratchets/"
    r"|^tests/.*\.txt$"
)
_TEST_DATA = re.compile(r"^tests/.*\.(?:json|toml|ya?ml)$")
_NOT_A_LIST = re.compile(r"(?:^|/)(?:contracts|fixtures)/|^\.github/")
_LIST_TEST_NAME = re.compile(r"census|inventory|ratchet|burndown")
_TEST_FILE = re.compile(r"^tests/(?:[^/]+/)*(?:test_[^/]*|[^/]+_test)\.py$")


def is_list_file(path: str) -> bool:
    if _NOT_A_LIST.search(path):
        return False
    return bool(_LIST_FILE.search(path) or _TEST_DATA.match(path))


def _list_literals(path: Path, names: set[str]) -> Iterator[str]:
    source = path.read_text(encoding="utf-8")
    if not any(name in source for name in names):
        return  # Avoid parsing the many modules that never name a list.
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.value


def list_tests(root: Path, tracked: list[str]) -> list[str]:
    """Return tracked test files in git order, including transitive importers."""
    lists = {path for path in tracked if is_list_file(path)}
    names = {path.rsplit("/", 1)[-1] for path in lists}
    # Only distinctive list names match anywhere. A generic name like overlay.yaml
    # must resolve relative to the reader or the repository root.
    global_names = {
        path.rsplit("/", 1)[-1] for path in lists if _LIST_FILE.search(path)
    }

    direct: set[str] = set()
    helpers: set[str] = set()
    for path in tracked:
        if not path.endswith(".py") or not path.startswith(
            ("tests/", "src/omnimarket/")
        ):
            continue
        parent, _, name = path.rpartition("/")
        is_test = _TEST_FILE.match(path)
        if is_test and _LIST_TEST_NAME.search(name):
            direct.add(path)
        elif any(
            value.rsplit("/", 1)[-1] in global_names
            or value in lists
            or f"{parent}/{value}" in lists
            for value in _list_literals(root / path, names)
        ):
            if is_test:
                direct.add(path)
            else:
                helpers.add(dotted_module(path))

    # The selection node returns directories for conftest.py and package initializers.
    # Expand those only against tracked tests, just like individual file results.
    imported = _importing_tests(helpers, root, _SOURCE) if helpers else set()
    directories = tuple(path for path in imported if path.endswith("/"))
    return [
        path
        for path in tracked
        if _TEST_FILE.search(path)
        and (path in direct or path in imported or path.startswith(directories))
    ]


def tracked_files(root: Path) -> list[str]:
    completed = subprocess.run(
        ["git", "-C", str(root), "ls-files"],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(),
    )
    return completed.stdout.splitlines()


def main() -> int:
    root = Path.cwd()
    found = list_tests(root, tracked_files(root))
    print("\n".join(found))
    return 0 if found else 1


if __name__ == "__main__":
    raise SystemExit(main())
