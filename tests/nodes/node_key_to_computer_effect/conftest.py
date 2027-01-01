# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One fresh database for each test."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from tests.nodes.node_key_to_computer_effect.support import TABLES, Database, Host
from tests.nodes.scratch_identity_postgres import scratch_empty_database


@pytest.fixture
async def host() -> AsyncIterator[Host]:
    async with scratch_empty_database() as dsn:
        Database(dsn).execute(TABLES)
        yield Host(dsn)
