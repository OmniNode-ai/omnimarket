# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-24302: the hook ledger dead-letter replay against real Postgres.

Reuses the OMN-17201 harness (the owning node's migrations, row security
included) so the replay's reads and the writer's insert meet the real column
types, the real unique key and the tenant policy.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.nodes.node_projection_dlq_redrive_effect.handlers.handler_projection_dlq_redrive import (
    HandlerProjectionDlqRedrive,
)
from omnimarket.nodes.node_projection_dlq_redrive_effect.models import (
    ModelProjectionDlqRedriveRequest,
)
from omnimarket.nodes.node_projection_hook_ledger import HandlerHookLedgerProjection
from tests.test_omn17201_hook_ledger_real_postgres_write_path import (
    _ENVELOPE_ID_MIGRATION,
    _MIGRATION,
    _RLS_MIGRATION,
    _connect_or_skip,
    _RealConnAdapter,
)
from tests.test_omn24302_hook_ledger_dlq_replay import _letter, _Reader


@pytest.mark.integration
async def test_replay_writes_once_and_reads_back_in_real_postgres(
    tmp_path: Path,
) -> None:
    # INTEGRATION_POSTGRES_* selects the database; skipped without one.
    conn = await _connect_or_skip()
    try:
        for migration in (_MIGRATION, _ENVELOPE_ID_MIGRATION, _RLS_MIGRATION):
            await conn.execute(migration.read_text())
        tenant = f"replay-{uuid4().hex[:12]}"
        wire_topic = f"tenant-{tenant}.onex.evt.omniclaude.tool-executed.v1"

        class _Writer(HandlerHookLedgerProjection):
            async def open_for_replay(self, db_tables: Any) -> None:
                vars(self)["_db"] = _RealConnAdapter(conn)

            async def close_after_replay(self) -> None:
                return None

        async def publish(topic: str, value: bytes) -> None:
            return None

        writer = _Writer.__new__(_Writer)
        writer._load_contract()
        writer._publish_fn = publish
        reader = _Reader([_letter(n, topic=wire_topic) for n in (2, 0, 1)])
        handler = HandlerProjectionDlqRedrive(
            quarantine_reader=lambda: reader, hook_writer=lambda: writer
        )
        request = ModelProjectionDlqRedriveRequest(
            hook_ledger=True,
            write=True,
            rate_per_second=100,
            stop_file=str(tmp_path / "STOP"),
        )

        first = (await handler.handle(request)).hook_replay
        second = (await handler.handle(request)).hook_replay

        assert first is not None
        assert second is not None
        assert first.count_error == ""
        assert (first.inserted, first.present_after) == (3, 3)
        assert (second.inserted, second.already_there) == (0, 3)
        assert second.same_event_id_other_body == 0
    finally:
        await conn.close()
