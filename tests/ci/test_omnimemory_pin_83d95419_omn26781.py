# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26781: omnimarket pins omninode-memory to the dev tag that locks the same core as omnimarket.

omnimemory#757 moved omnimemory's own core pin to dev-20261129034636-6b3bad5d9476,
the core tag omnimarket pins. The dev merge tag of that change is
dev-20261209104941-09830d9ac799. Until omnimarket named that tag, uv saw two
URLs for omnibase-core and the git-dependency resolves of the dev-tag lineage
tests failed. Both the pin and the lock must name the new tag.

OMN-25070: omnimemory#762 moved omnimemory's core pin to 0.47.91
(dev-20261208172827-e5ce777be567), the core tag omnimarket now pins, so the
pin moves on to that change's dev merge tag, dev-20261209104941-09830d9ac799.

OMN-26992: omnimemory OMN-27462 moved omnimemory's core pin to 0.47.93
(dev-20261213081718-8dc4baccc994), the core tag omnimarket now pins beside
omnibase_infra 0.38.105, so the pin moves on to dev-20261214164137-dcb24b4d17f6.

OMN-27474: omnimemory moves on to dev-20261220124953-e5760e8df0f5, which locks the core tag
dev-20261219161842-18a7f14ef3f6.

OMN-28020: omnimemory moves on to dev-20261222023742-59b18477be54, which locks the core tag
dev-20261221092308-c0b38edbe005.

OMN-28274: omnimemory moves on to dev-20261224163734-2226417de017, which locks the same core tag.
OMN-27474: omnimemory moves on to dev-20261226030449-f8d86809fb51 (omnimemory#777), which locks the core tag
dev-20261225082526-7225d4e68f40.

OMN-18925: omnimemory moves on to dev-20261230024311-be2fb1d4653a (omnimemory#781), which locks the core tag
dev-20261229235805-4deb63acedea.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
MEMORY_TAG = "dev-20261230024311-be2fb1d4653a"
MEMORY_COMMIT = "be2fb1d4653a1841c6746b52f6a31258118b219c"


def test_the_source_pin_names_the_omnimemory_dev_tag() -> None:
    """The uv source for omninode-memory is the omnimemory dev merge tag."""
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    source = data["tool"]["uv"]["sources"]["omninode-memory"]
    assert source["tag"] == MEMORY_TAG


def test_the_lock_names_the_omnimemory_dev_tag_and_commit() -> None:
    """The relocked uv.lock names that tag and its commit for omninode-memory."""
    lock_text = (REPO_ROOT / "uv.lock").read_text(encoding="utf-8")
    assert f"omnimemory.git?tag={MEMORY_TAG}#{MEMORY_COMMIT}" in lock_text
