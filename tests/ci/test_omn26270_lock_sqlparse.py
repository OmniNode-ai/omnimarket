"""uv.lock resolves sqlparse at 0.6.1 or later (the Dependency Security Scan advisory fix).

Fails at a tree whose lock still holds sqlparse 0.6.0, so the dod control at the
merge base sees it red.
"""

import tomllib
from pathlib import Path

ROOT = Path(__file__).parents[2]


def test_uv_lock_sqlparse_is_at_least_0_6_1() -> None:
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    version = next(p["version"] for p in lock["package"] if p["name"] == "sqlparse")
    assert tuple(int(x) for x in version.split(".")) >= (0, 6, 1), (
        f"uv.lock holds sqlparse {version}, which predates the advisory fix"
    )
