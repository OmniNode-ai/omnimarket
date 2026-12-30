# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The shared work queue and the one-lease-per-item rule: any host may place, no item is sent twice.

The queue lives in the fill's own conditional store (the shared table on a live deployment), never a file on one
machine. Two placers on separate store connections race on one item: exactly one wins the lease.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.tests.support_sqlite_store import (
    SqliteFloorStateStore,
)

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 14, 18, 0, tzinfo=UTC)


def _queue(tmp_path: Path, now: datetime = T0) -> HandlerFloorFillWorkQueue:
    """One placer: its own connection to the one shared store file."""
    store = SqliteFloorStateStore(str(tmp_path / "shared.db"), busy_timeout_seconds=5)
    return HandlerFloorFillWorkQueue(
        store=store, now=lambda: now, lease_ttl_seconds=600
    )


def test_two_placers_racing_on_one_item_one_lease(tmp_path: Path) -> None:
    _queue(tmp_path).enqueue(["alpha:a1"])
    barrier = threading.Barrier(2, timeout=10)
    won: list[str] = []

    def place(placer: str) -> None:
        queue = _queue(tmp_path)
        barrier.wait()
        if queue.lease("alpha:a1", placer):
            won.append(placer)

    threads = [threading.Thread(target=place, args=(p,)) for p in ("host-a", "host-b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert len(won) == 1


def test_queue_is_read_from_the_shared_store_by_every_placer(tmp_path: Path) -> None:
    _queue(tmp_path).enqueue(["alpha:a1", "alpha:a2"])
    assert _queue(tmp_path).pending() == ("alpha:a1", "alpha:a2")
    # a re-import of the same items adds nothing
    assert _queue(tmp_path).enqueue(["alpha:a2", "beta:b1"]) == 1
    assert _queue(tmp_path).pending() == ("alpha:a1", "alpha:a2", "beta:b1")


def test_a_placed_item_is_never_leased_again(tmp_path: Path) -> None:
    first = _queue(tmp_path)
    first.enqueue(["alpha:a1"])
    assert first.lease("alpha:a1", "host-a")
    first.complete("alpha:a1", "host-a")
    later = _queue(tmp_path, T0 + timedelta(hours=5))
    assert not later.lease("alpha:a1", "host-b")
    assert later.pending() == ()


def test_a_live_lease_blocks_and_an_expired_one_is_taken_over(tmp_path: Path) -> None:
    _queue(tmp_path).enqueue(["alpha:a1"])
    assert _queue(tmp_path).lease("alpha:a1", "host-a")
    assert not _queue(tmp_path, T0 + timedelta(seconds=599)).lease("alpha:a1", "host-b")
    assert _queue(tmp_path, T0 + timedelta(seconds=601)).lease("alpha:a1", "host-b")
    # the old holder cannot complete what it no longer holds
    assert not _queue(tmp_path, T0 + timedelta(seconds=602)).complete(
        "alpha:a1", "host-a"
    )


def test_import_file_reads_one_key_per_line(tmp_path: Path) -> None:
    source = tmp_path / "queue.txt"
    source.write_text("# comment\nalpha:a1\n\nbeta:b1\nalpha:a1\n", encoding="utf-8")
    queue = _queue(tmp_path)
    assert queue.import_file(str(source)) == 2
    assert queue.pending() == ("alpha:a1", "beta:b1")


def test_import_command_moves_a_queue_file_into_the_shared_store(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from omnimarket.nodes.node_floor_fill_orchestrator.runtime_floor_fill_work_queue import (
        main,
    )

    source = tmp_path / "queue.txt"
    source.write_text("alpha:a1\nbeta:b1\n", encoding="utf-8")
    store = SqliteFloorStateStore(str(tmp_path / "shared.db"), busy_timeout_seconds=5)
    assert main(["import", "--file", str(source)], store=store) == 0
    assert (
        main(["import", "--file", str(source)], store=store) == 0
    )  # repeat: adds none
    assert main(["pending"], store=store) == 0
    out = capsys.readouterr().out.strip().splitlines()
    assert [line for line in out if line.startswith("{")] == [
        '{"command": "import", "added": 2}',
        '{"command": "import", "added": 0}',
        '{"command": "pending", "items": ["alpha:a1", "beta:b1"]}',
    ]
    # a placer on another connection reads the same queue
    assert _queue(tmp_path).pending() == ("alpha:a1", "beta:b1")
    assert main(["import", "--file", str(tmp_path / "missing.txt")], store=store) == 2


def test_contract_binds_the_work_queue_handler() -> None:
    """The canonical-file-shape ratchet reads a handler as bound only when the node contract names its module."""
    contract = Path(__file__).resolve().parents[1] / "contract.yaml"
    document = yaml.safe_load(contract.read_text(encoding="utf-8"))
    bound = {document["handler_routing"]["default_handler"].split(":", 1)[0]}
    assert (
        "omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue"
        in bound
    )


def _refused_at_four(tmp_path: Path) -> None:
    """Line ``alpha:a1`` with ``doc-v1``: reopened once, tried four times, then refused."""
    queue = _queue(tmp_path)
    queue.enqueue_documents({"alpha:a1": "doc-v1"})
    assert queue.lease("alpha:a1", "host-a")
    assert queue.complete("alpha:a1", "host-a")
    assert queue.reopen("alpha:a1", "lane never started")
    for hour in range(1, 5):
        later = _queue(tmp_path, T0 + timedelta(hours=hour))
        assert later.lease("alpha:a1", "host-a")
        assert later.release("alpha:a1", "host-a", "NOT-PLACED")
    last = _queue(tmp_path, T0 + timedelta(hours=5))
    assert last.lease("alpha:a1", "host-a")
    assert last.refuse("alpha:a1", "host-a", "attempts=4: NOT-PLACED")
    row = last.row("alpha:a1") or {}
    assert (row["state"], row["attempts"], row["restarts"]) == ("refused", 4, 1)


def test_fill_uses_controller_admission_resend_keeps_budget(tmp_path: Path) -> None:
    _refused_at_four(tmp_path)
    resend = _queue(tmp_path, T0 + timedelta(hours=6))
    resend.enqueue_documents({"alpha:a1": "doc-v1"})
    assert resend.activate(["alpha:a1"]) == 1
    row = resend.row("alpha:a1") or {}
    assert row["state"] == "released"
    assert (row["attempts"], row["restarts"]) == (4, 1)
    # the next failed placement is the fifth: it is over the cap of four and refuses at once
    assert resend.lease("alpha:a1", "host-b")
    assert resend.release("alpha:a1", "host-b", "NOT-PLACED")
    assert (resend.row("alpha:a1") or {})["attempts"] == 5


def test_fill_uses_controller_admission_edited_resend_starts_fresh(
    tmp_path: Path,
) -> None:
    _refused_at_four(tmp_path)
    resend = _queue(tmp_path, T0 + timedelta(hours=6))
    resend.enqueue_documents({"alpha:a1": "doc-v2"})
    assert resend.activate(["alpha:a1"]) == 1
    row = resend.row("alpha:a1") or {}
    assert row["state"] == "released"
    assert row.get("attempts", 0) == 0
    assert row.get("restarts", 0) == 0
