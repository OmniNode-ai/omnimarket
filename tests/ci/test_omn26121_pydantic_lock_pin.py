"""OMN-26121: uv.lock pins the pydantic pair the work contracts were repinned against."""

from __future__ import annotations

import re
from pathlib import Path

LOCK = Path(__file__).resolve().parents[2] / "uv.lock"


def _locked_version(name: str) -> str:
    text = LOCK.read_text()
    match = re.search(rf'^name = "{re.escape(name)}"\nversion = "([^"]+)"', text, re.M)
    assert match, f"{name} not in uv.lock"
    return match.group(1)


def test_uv_lock_pins_pydantic_2_14_4() -> None:
    assert _locked_version("pydantic") == "2.14.4"


def test_uv_lock_pins_pydantic_core_2_50_5() -> None:
    assert _locked_version("pydantic-core") == "2.50.5"
