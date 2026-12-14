# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27462: the work ledger pr subject migration carries the name omnibase_infra vendors it under.

omnibase_infra#6690 vendors this migration as ``0015_work_ledger_latest_pr_subject.sql``
because its ``0014`` is the dashboard reader grant. The Sibling Release
Compatibility Gate (OMN-20381) compares the copy here with the pinned release
by file name and bytes, so a copy numbered ``0014`` is "not in the pinned
omnibase_infra revision" and refuses the head.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

MIGRATIONS = (
    Path(__file__).resolve().parents[2]
    / "src/omnimarket/nodes/node_projection_work_ledger/migrations"
)
INFRA_BLOB = "1310e2c927d6ad53900b40b6006dff9201c2c094"


def _git_blob_sha(path: Path) -> str:
    data = path.read_bytes()
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def test_pr_subject_migration_is_numbered_0015_byte_identical_to_infra() -> None:
    migration = MIGRATIONS / "0015_work_ledger_latest_pr_subject.sql"
    assert migration.is_file()
    assert _git_blob_sha(migration) == INFRA_BLOB


def test_no_0014_pr_subject_migration_remains() -> None:
    assert not (MIGRATIONS / "0014_work_ledger_latest_pr_subject.sql").exists()
