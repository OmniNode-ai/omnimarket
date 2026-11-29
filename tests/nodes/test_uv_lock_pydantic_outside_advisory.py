"""The lock holds pydantic outside the Dependency Security Scan advisory.

The scan reports pydantic >=2.0.0,<2.14.0 (SFTY-20261029-23230); the lock must
resolve a release at or above 2.14.0 so the scan passes without an ignore.
"""

import tomllib
from pathlib import Path

ROOT = Path(__file__).parents[2]


def test_uv_lock_pydantic_is_outside_the_advisory_range() -> None:
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    version = next(p["version"] for p in lock["package"] if p["name"] == "pydantic")
    major, minor = (int(x) for x in version.split(".")[:2])
    assert (major, minor) >= (2, 14), (
        f"uv.lock holds pydantic {version}, affected below 2.14.0"
    )
