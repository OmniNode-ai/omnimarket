# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every work contract that pins uv.lock carries the lockfile's current hash.

A change to uv.lock moves the hash; a contract left on the old one fails
``load_corpus`` with ``input_pin_mismatch: uv.lock`` and every test module that
loads the corpus fails at collection.
"""

from __future__ import annotations

import re
from pathlib import Path

from omnimarket.handlers.work_contracts.loader import pin_digest

REPO = Path(__file__).resolve().parents[2]
CONTRACTS = REPO / "src/omnimarket/configs/work_contracts/contracts"
PIN = re.compile(r"path: uv\.lock\s+sha256: ([0-9a-f]{64})")


def _stale_pins(contracts_dir: Path, lock: Path) -> list[str]:
    want = pin_digest(lock)
    stale = []
    for path in sorted(contracts_dir.glob("*.yaml")):
        for found in PIN.findall(path.read_text()):
            if found != want:
                stale.append(path.name)
    return stale


def test_contracts_pin_the_current_lock() -> None:
    pinned = [p for p in CONTRACTS.glob("*.yaml") if PIN.search(p.read_text())]
    assert pinned, "no contract pins uv.lock; the check would pass vacuously"
    assert _stale_pins(CONTRACTS, REPO / "uv.lock") == []


def test_stale_pin_check_fails_the_known_bad_lock(tmp_path: Path) -> None:
    (tmp_path / "c.yaml").write_text(f"path: uv.lock\n      sha256: {'0' * 64}\n")
    lock = tmp_path / "uv.lock"
    lock.write_text("changed lock")
    assert _stale_pins(tmp_path, lock) == ["c.yaml"]
