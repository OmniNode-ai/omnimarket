# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run the three replay cases with the real version before the change (OMN-28612).

``python -m tests.chains.pr_landing.goal_binding_proof --base <sha>`` writes the
``src`` tree of that commit into a scratch folder and uses it as the version
before: it records the old history and reads the head's unbound one. Exit 0 is a
pass, 1 a failed case, 2 not judged.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Mapping
from pathlib import Path

from tests.chains.pr_landing.goal_binding_cases import (
    REPO_ROOT,
    NotJudgedError,
    case_before,
    case_bound,
    case_never_on,
    cluster,
    record,
)

FIXTURE = Path(__file__).with_name("goal_binding_history_before.json")


def scrub_git_location_env(env: Mapping[str, str]) -> dict[str, str]:
    """The environment without the git location variables a hook exports."""
    return {
        key: value
        for key, value in env.items()
        if key not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")
    }


def source_of(commit: str, into: Path) -> Path:
    """The ``src`` folder of a commit, written under ``into``."""
    archived = subprocess.run(
        ["git", "archive", "--format=tar", commit, "src"],
        cwd=REPO_ROOT,
        capture_output=True,
        check=False,
        env=scrub_git_location_env(os.environ),
    )
    if archived.returncode != 0:
        msg = f"not judged: the tree of {commit} is not in this clone"
        raise NotJudgedError(msg)
    with tarfile.open(fileobj=io.BytesIO(archived.stdout)) as tar:
        tar.extractall(into, filter="data")
    return into / "src"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("--head-src", type=Path, default=REPO_ROOT / "src")
    parser.add_argument("--write-fixture", action="store_true")
    parser.add_argument("--cases", default="abc")
    args = parser.parse_args(argv)
    head = args.head_src.resolve()
    failed = False
    try:
        with tempfile.TemporaryDirectory() as scratch:
            base = source_of(args.base, Path(scratch) / "base")
            (Path(scratch) / "pg").mkdir()
            with cluster(Path(scratch) / "pg") as server:
                before = record(base, server, "unset")
                if args.write_fixture:
                    FIXTURE.write_text(
                        json.dumps(
                            {"recorded_from": args.base, **before},
                            indent=1,
                            sort_keys=True,
                        )
                        + "\n",
                        encoding="utf-8",
                    )
                stored = json.loads(FIXTURE.read_text(encoding="utf-8"))
                stored.pop("recorded_from")
                cases = {
                    "a": lambda: case_before(head, server, before, same_rows=True),
                    "b": lambda: case_bound(head, server),
                    "c": lambda: case_never_on(head, base, server),
                }
                if stored != before:
                    failed = True
                    print("FAIL fixture: it is not what the version before writes")
                for name in args.cases:
                    found = cases[name]()
                    failed = failed or bool(found)
                    print(f"{'FAIL' if found else 'PASS'} case {name}")
                    for text in found:
                        print(f"  {text}")
    except NotJudgedError as exc:
        print(f"NOT JUDGED {exc}")
        return 2
    print(f"base={args.base} head_src={head} verdict={'FAIL' if failed else 'PASS'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
