# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-23865: the relock names the new infra build and every work contract records its hash.

omnimarket moves its omnibase-infra dev merge tag from
dev-20261111211012-df3f14f5e6b9 to dev-20261112010628-aa87c2dd6abe
(omnibase_infra#5901, the runtime account's grants on the two host disk
tables; core stays at dev-20261111160725-6cbe67b216fe), relocks, and the 70
work contracts that pin the lock re-record its sha256. The lock must name the
new infra build and every work contract that pins the lock must record the
hash of the new lock; the lock assertion fails at the merge base, where the
lock still names the old build.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.handlers.work_contracts.loader import pin_digest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
LOCK_PATH = REPO_ROOT / "uv.lock"
INFRA_LOCK_URL = (
    "omnibase_infra.git?tag=dev-20261218033649-18a0111798ee"
    "#18a0111798eedfb4af18da558981f5efabade981"
)
CONTRACTS_GLOB = "src/omnimarket/configs/work_contracts/contracts/*.yaml"
LOCK_PIN_MARKER = "path: uv.lock"
SHA256_PREFIX = "sha256: "
MIN_CONTRACT_FILES = 70


def test_the_lock_names_the_pinned_infra_build() -> None:
    """The relocked uv.lock names the dev merge tag and commit of the pinned infra build (moved to a679b44e2cfe by OMN-25505, then to b6f27747506c by OMN-26115, then to e1c7b1f075d2 by OMN-26286, then to 0f7f2b730399 by OMN-25103, then to 0ecba67c8fee by OMN-26495, then to c2bc2ccf8f10 by OMN-26635, then to 277c1f2fe0b2 by OMN-26706, then to 306a044050b5 by OMN-26781, then to e216c16caf18 by OMN-26961, then to 0f9a35bea049 by OMN-23172, then to babd0f1c186e by OMN-27064, then to cb6212b42602 by OMN-26992, then to 18a0111798ee by OMN-27474)."""
    lock_text = LOCK_PATH.read_text(encoding="utf-8")
    assert INFRA_LOCK_URL in lock_text


def test_every_work_contract_records_the_hash_of_the_lock() -> None:
    """Every work contract that pins the lock records the pin digest of the relocked uv.lock."""
    digest = pin_digest(LOCK_PATH)
    expected = SHA256_PREFIX + digest
    contracts = sorted(REPO_ROOT.glob(CONTRACTS_GLOB))
    assert len(contracts) >= MIN_CONTRACT_FILES
    offending: list[str] = []
    for contract in contracts:
        text = contract.read_text(encoding="utf-8")
        if LOCK_PIN_MARKER in text and expected not in text:
            offending.append(contract.name)
    assert offending == []
