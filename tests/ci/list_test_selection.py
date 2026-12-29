# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Print the list tests of the tree, for the Joined Tree List Tests job (OMN-28718).

A list test is a test file that reads a committed list against the tree. The job takes them from the tree it has
joined, so nobody writes them down: a test is one when a string in it names a committed list file, or when its own
name carries census, inventory, ratchet or burndown (for one that reaches its list through an imported module). A
new list test gets into the job through one of those two.
"""

from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path

from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

# A committed list: a data file whose name says it holds one, anything under the ratchet folder, or a text file kept
# beside the tests. Contracts, workflows and recorded fixtures are not lists.
_LIST_FILE = re.compile(
    r"(?:^|/)[^/]*(?:allow_?list|baseline|ceiling|census|inventory|ownership|ratchet|_list)[^/]*\.(?:json|toml|txt|ya?ml)$"
    r"|^\.onex_ratchets/"
    r"|^tests/(?:[^/]+/)*[^/]+\.txt$"
)
_NOT_A_LIST = re.compile(r"(?:^|/)(?:contracts|fixtures)/|^\.github/")
_LIST_TEST_NAME = re.compile(r"census|inventory|ratchet|burndown")
_TEST_FILE = re.compile(r"^tests/(?:[^/]+/)*test_[^/]*\.py$")


def is_list_file(path: str) -> bool:
    return bool(_LIST_FILE.search(path)) and not _NOT_A_LIST.search(path)


def list_tests(root: Path, tracked: list[str]) -> list[str]:
    """The test files among ``tracked`` that read a committed list."""
    names = {path.rsplit("/", 1)[-1] for path in tracked if is_list_file(path)}
    found = []
    for path in tracked:
        if not _TEST_FILE.search(path):
            continue
        if _LIST_TEST_NAME.search(path.rsplit("/", 1)[-1]):
            found.append(path)
            continue
        source = (root / path).read_text(encoding="utf-8")
        if not any(name in source for name in names):
            continue  # most files; parsing them all takes most of a minute
        tree = ast.parse(source)
        if any(
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and node.value.rsplit("/", 1)[-1] in names
            for node in ast.walk(tree)
        ):
            found.append(path)
    return found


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
