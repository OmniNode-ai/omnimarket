# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Strict line audit against neutral source baselines after the enumerated wiring edits.

The baselines contain synthetic values, not the deployment substitution map. Formatting,
assertion rewrites and any other differences are reported and fail --strict.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import sys
from pathlib import Path


def audit() -> list[dict[str, object]]:
    root = Path(__file__).parent
    baselines = sorted((root / "source_test_fixtures").glob("*.py.txt"))
    if len(baselines) != 6:
        raise ValueError("six source test baselines are required")
    provenance = json.loads(
        (root / "source_test_fixtures" / "provenance.json").read_text()
    )
    if len(provenance["baselines"]) != 6:
        raise ValueError("six pinned baseline digests are required")
    for baseline in baselines:
        if hashlib.sha256(baseline.read_bytes()).hexdigest() != provenance[
            "baselines"
        ].get(baseline.name):
            raise ValueError(f"baseline digest differs: {baseline.name}")
    records: list[dict[str, object]] = []
    for baseline in baselines:
        name = baseline.name.removesuffix(".txt")
        before = baseline.read_text().splitlines()
        after = (root / name).read_text().splitlines()
        changes = [
            {"kind": kind, "source_lines": [a + 1, b], "moved_lines": [c + 1, d]}
            for kind, a, b, c, d in difflib.SequenceMatcher(
                a=before, b=after, autojunk=False
            ).get_opcodes()
            if kind != "equal"
        ]
        records.append(
            {"file": name, "unallowed_changes": changes, "passed": not changes}
        )
    return records


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args()
    records = audit()
    sys.stdout.write(
        json.dumps(
            {"passed": all(row["passed"] for row in records), "files": records},
            indent=2,
        )
        + "\n"
    )
    return int(args.strict and not all(row["passed"] for row in records))


if __name__ == "__main__":
    raise SystemExit(main())
