# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26316: the local-file-where-a-bus-read-exists scan holds a list that only shrinks.

RULING 2026-12-09T22:06:48Z moves work onto the bus. The scan lists every source file that still reads or writes a
local file (the work ledger file, the exception queue file, the lane receipts directory, the dispatch queue file) where
a bus read exists; a file not in the committed list is refused, a listed file that no longer reads one must leave the
list, and the list may not grow past the merge base's copy. Follows tests/ci/test_omn27463_config_ratchets.py.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.models.model_local_file_bus_read_scan import (
    ModelLocalFileBusReadScanRequest,
)
from omnimarket.nodes.node_local_file_bus_read_scan_effect.handlers.handler_local_file_bus_read_scan import (
    HandlerLocalFileBusReadScan,
    find_local_file_readers,
    read_entries,
)
from omnimarket.nodes.node_local_file_bus_read_scan_effect.runtime_local_file_bus_read_scan import (
    main,
)

pytestmark = [pytest.mark.unit]

REPO_ROOT = Path(__file__).resolve().parents[2]
SCAN = "node_local_file_bus_read_scan_effect"
BASELINE = REPO_ROOT / f"src/omnimarket/nodes/{SCAN}/baseline.txt"
COMPLETED = "onex.evt.omnimarket.local-file-bus-read-scan-completed.v1"
# The marker names are spelled in pieces so this file never matches the scan it tests.
LEDGER_NAME = "ROLLING_WORK_" + "LEDGER"


def _tree(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return tmp_path


def _request(
    found: tuple[str, ...],
    baseline: tuple[str, ...],
    base: tuple[str, ...] | None = None,
) -> ModelLocalFileBusReadScanRequest:
    return ModelLocalFileBusReadScanRequest(
        found=found, baseline=baseline, base_baseline=base
    )


def test_scan_names_each_category_and_skips_tests(tmp_path: Path) -> None:
    root = _tree(
        tmp_path,
        {
            "src/omnimarket/a.py": f"open('{LEDGER_NAME}.md')\n",
            "src/omnimarket/b.py": "Path('exception-queue.jsonl')\n",
            "src/omnimarket/c.py": "'.onex_state/dispatch_queue/x.yaml'\n",
            "src/omnimarket/d.py": "'lane_receipts'\n",
            "src/omnimarket/e.py": "x = 1\n",
            "src/omnimarket/tests/test_a.py": f"'{LEDGER_NAME}'\n",
            "src/omnimarket/nodes/node_x/test_y.py": "'lane_receipts'\n",
        },
    )
    assert find_local_file_readers(root) == (
        "exception_queue src/omnimarket/b.py",
        "lane_receipts src/omnimarket/d.py",
        "queue_file src/omnimarket/c.py",
        "work_ledger src/omnimarket/a.py",
    )


def test_a_new_reader_is_refused() -> None:
    verdict = HandlerLocalFileBusReadScan().handle(
        _request(
            ("work_ledger src/a.py", "work_ledger src/b.py"), ("work_ledger src/a.py",)
        )
    )
    assert not verdict.ok
    assert verdict.added == ("work_ledger src/b.py",)


def test_a_cleared_reader_must_leave_the_list() -> None:
    verdict = HandlerLocalFileBusReadScan().handle(
        _request(
            ("work_ledger src/a.py",), ("work_ledger src/a.py", "work_ledger src/b.py")
        )
    )
    assert not verdict.ok
    assert verdict.stale == ("work_ledger src/b.py",)


def test_a_list_that_grew_past_the_merge_base_is_refused() -> None:
    entries = ("work_ledger src/a.py", "work_ledger src/b.py")
    verdict = HandlerLocalFileBusReadScan().handle(
        _request(entries, entries, ("work_ledger src/a.py",))
    )
    assert not verdict.ok
    assert verdict.raised == ("work_ledger src/b.py",)


def test_an_equal_list_holds() -> None:
    entries = ("work_ledger src/a.py",)
    verdict = HandlerLocalFileBusReadScan().handle(_request(entries, entries, entries))
    assert verdict.ok


def test_committed_list_equals_the_tree() -> None:
    """The test from the current list: the tree today is exactly the committed baseline."""
    assert BASELINE.is_file()
    assert find_local_file_readers(REPO_ROOT) == read_entries(BASELINE)
    assert len(read_entries(BASELINE)) > 0


def test_entry_point_refuses_an_added_file(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"src/omnimarket/a.py": f"'{LEDGER_NAME}'\n"})
    baseline = tmp_path / "baseline.txt"
    baseline.write_text("", encoding="utf-8")
    assert main(["check", "--root", str(root), "--baseline", str(baseline)]) == 1
    assert (
        main(["write-baseline", "--root", str(root), "--baseline", str(baseline)]) == 0
    )
    assert main(["check", "--root", str(root), "--baseline", str(baseline)]) == 0


def test_contract_wires_the_terminal_topic_and_the_schedule() -> None:
    contract = yaml.safe_load(
        (REPO_ROOT / f"src/omnimarket/nodes/{SCAN}/contract.yaml").read_text(
            encoding="utf-8"
        )
    )
    assert contract["terminal_event"] == COMPLETED
    assert COMPLETED in contract["event_bus"]["publish_topics"]
    sched = yaml.safe_load(
        (
            REPO_ROOT
            / "src/omnimarket/nodes/node_local_file_bus_read_scan_scheduled_effect/contract.yaml"
        ).read_text(encoding="utf-8")
    )
    assert (
        "onex.intent.platform.runtime-tick.v1" in sched["event_bus"]["subscribe_topics"]
    )
