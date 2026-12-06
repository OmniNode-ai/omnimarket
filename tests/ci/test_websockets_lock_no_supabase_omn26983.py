"""uv.lock resolves the patched websockets and holds no supabase chain (OMN-26983)."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_LOCK = Path(__file__).resolve().parents[2] / "uv.lock"
_FIXED = (17, 4)
_SUPABASE_CHAIN = {"supabase", "realtime", "postgrest", "storage3"}


def _version_tuple(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split(".")[:2])


def _lock_problems(text: str) -> list[str]:
    packages = tomllib.loads(text)["package"]
    problems = [
        f"{p['name']} {p['version']} is locked"
        for p in packages
        if p["name"] in _SUPABASE_CHAIN
    ]
    versions = [p["version"] for p in packages if p["name"] == "websockets"]
    if len(versions) != 1 or _version_tuple(versions[0]) < _FIXED:
        problems.append(f"websockets {versions} is below the fixed {_FIXED}")
    return problems


def test_uv_lock_has_patched_websockets_and_no_supabase_chain() -> None:
    assert _lock_problems(_LOCK.read_text(encoding="utf-8")) == []


def test_lock_check_refuses_the_pre_fix_lock() -> None:
    old = (
        '[[package]]\nname = "websockets"\nversion = "15.0.1"\n\n'
        '[[package]]\nname = "supabase"\nversion = "2.31.0"\n'
    )
    assert len(_lock_problems(old)) == 2
