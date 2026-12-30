# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The live GitHub read of the ruleset read-back tests.

These tests run in CI with the job's token and read GitHub with ``gh``. The
reader was the DoD evidence handler's own until that handler moved to the GitHub
gateway node (OMN-21146).
"""

from __future__ import annotations

import json
import subprocess


def gh_json(argv: list[str], timeout_s: int) -> tuple[object | None, str]:
    """``(value, "")`` of one ``gh`` call's JSON stdout, else ``(None, why)``."""
    try:
        result = subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout_s, check=False
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        return None, f"{argv[:2]} error: {exc}"
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        return None, detail[:200] or f"non-zero exit ({result.returncode})"
    try:
        return json.loads(result.stdout or "null"), ""
    except json.JSONDecodeError:
        detail = (result.stderr or result.stdout or "").strip()
        return None, detail[:200] or "unparseable JSON"
