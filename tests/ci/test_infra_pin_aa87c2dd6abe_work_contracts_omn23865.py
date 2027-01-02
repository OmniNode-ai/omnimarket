# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-23865: the relock names the new infra build and the relock.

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

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
LOCK_PATH = REPO_ROOT / "uv.lock"
INFRA_LOCK_URL = (
    "omnibase_infra.git?tag=dev-20261231132355-c1a3fe20eeff"
    "#c1a3fe20eeff1a2bffc74fecced23639b4229652"
)


def test_the_lock_names_the_pinned_infra_build() -> None:
    """The relocked uv.lock names the dev merge tag and commit of the pinned infra build (moved to a679b44e2cfe by OMN-25505, then to b6f27747506c by OMN-26115, then to e1c7b1f075d2 by OMN-26286, then to 0f7f2b730399 by OMN-25103, then to 0ecba67c8fee by OMN-26495, then to c2bc2ccf8f10 by OMN-26635, then to 277c1f2fe0b2 by OMN-26706, then to 306a044050b5 by OMN-26781, then to e216c16caf18 by OMN-26961, then to 0f9a35bea049 by OMN-23172, then to babd0f1c186e by OMN-27064, then to cb6212b42602 by OMN-26992, then to 18a0111798ee by OMN-27474, then to 26a61e838e29 by OMN-27896, then to daeca78e01ac by OMN-27474, then to 6f6169c605df by OMN-28020, then to 18ad09860e08 by OMN-28271, then to f9ad345e92bd by OMN-26056, then to e46fce70489f by OMN-27474, then to 1f372ed47b46 by OMN-28293, then to 3fa514d844e8 by OMN-27099, then to dae0c131db9f by OMN-28369, then to c6ca0d719568 by OMN-28338, then to 01a30fb7009c by OMN-18925, then to 397549dacf4a by OMN-28737, then to c1a3fe20eeff by OMN-26688)."""
    lock_text = LOCK_PATH.read_text(encoding="utf-8")
    assert INFRA_LOCK_URL in lock_text
