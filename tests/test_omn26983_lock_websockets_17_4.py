"""uv.lock admits the patched websockets and locks no supabase stack."""

from __future__ import annotations

import tomllib
from pathlib import Path

LOCK = Path(__file__).resolve().parents[1] / "uv.lock"
POLICY = Path(__file__).resolve().parents[1] / "config" / "safety-policy.yml"
PATCHED = (17, 4)
SUPABASE_STACK = {
    "supabase",
    "supabase-auth",
    "supabase-functions",
    "realtime",
    "postgrest",
    "storage3",
}


def _packages() -> list[dict[str, object]]:
    return tomllib.loads(LOCK.read_text(encoding="utf-8"))["package"]


def test_lock_pins_websockets_at_or_above_patched_release() -> None:
    entries = [p for p in _packages() if p["name"] == "websockets"]
    assert entries, "websockets has no uv.lock entry"
    for entry in entries:
        version = tuple(int(x) for x in str(entry["version"]).split(".")[:2])
        assert version >= PATCHED, f"websockets {entry['version']} is below 17.4"


def test_lock_names_no_supabase_stack_package() -> None:
    present = {str(p["name"]) for p in _packages()} & SUPABASE_STACK
    assert not present, f"uv.lock still locks {sorted(present)}"


def test_safety_policy_carries_no_websockets_exception() -> None:
    assert "SFTY-20261030-22035" not in POLICY.read_text(encoding="utf-8")
