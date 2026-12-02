# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Print the pip requirement for the omnibase-core this change pins.

The Latest Core Smoke installs the core the change pins (its ``[tool.uv.sources]``
git source, a dev merge tag), not the newest published release: an internal
consumer reads a sibling by its dev merge tag and never waits for a release. The
result is passed as ``core_spec`` (the reusable twin's input name). With no git
source the pin is a published version and the smoke falls back to the newest
release, so this prints an empty line.

Stdlib-only; run by path before any venv exists.
"""

from __future__ import annotations

import sys
import tomllib
from pathlib import Path

PACKAGE = "omnibase-core"


def pinned_core_spec(pyproject: Path) -> str:
    data = tomllib.loads(pyproject.read_text())
    source = data.get("tool", {}).get("uv", {}).get("sources", {}).get(PACKAGE)
    if not isinstance(source, dict) or "git" not in source:
        return ""
    ref = source.get("tag") or source.get("rev") or source.get("branch") or ""
    url = str(source["git"])
    return f"{PACKAGE} @ git+{url}" + (f"@{ref}" if ref else "")


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    path = Path(args[0]) if args else Path("pyproject.toml")
    sys.stdout.write(pinned_core_spec(path) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
