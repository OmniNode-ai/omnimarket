# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``queue-retire`` closes one named stored line with the reason that names what replaced it (OMN-26962).

Two lines replaced by other work stayed in the lane queue, and no verb closed one line by name.
"""

from __future__ import annotations

import argparse
import io
import json
import sys
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    STATE_REFUSED,
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue

pytestmark = pytest.mark.unit

LANE = "q-replaced"
REASON = "replaced by q-newer"


class _Lab:
    """A queue of two stored lines and the ledger rows the verb reads."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.store = InMemoryFloorStateStore()
        self.queue = HandlerFloorFillWorkQueue(
            store=self.store, now=lambda: datetime.now(UTC), lease_ttl_seconds=600
        )
        self.queue.enqueue_documents(
            lane_queue.read_lines(
                "".join(
                    "\t".join(
                        (
                            lane,
                            "OMN-1",
                            "omnimarket",
                            "lab",
                            "-",
                            "go on\\nkind: analysis",
                            "sonnet",
                        )
                    )
                    + "\n"
                    for lane in (LANE, "q-other")
                )
            )
        )
        self.ledger: list[dict[str, str]] = []
        self.environ: dict[str, str] | None = None

    def says(self, kind: str, minutes_ago: int, lane: str = LANE) -> None:
        at = datetime.now(UTC) - timedelta(minutes=minutes_ago)
        self.ledger.append(
            {
                "row_type": kind,
                "row_lane": lane,
                "raw_row": f"{at:%Y-%m-%dT%H:%M:%SZ} | {kind} | lane={lane} | ticket=OMN-1",
            }
        )

    def retire(self, *extra: str, lane: str = LANE) -> tuple[int, str, str]:
        reader = self.tmp_path / "reader.py"
        answer = {"status": "ok", "truncated": False, "rows": self.ledger}
        reader.write_text(f"import json\nprint(json.dumps({answer!r}))\n")
        config = fill.load_queue_config(str(self.tmp_path))["lane_rows"]
        environ = self.environ
        if environ is None:
            environ = {config["command_env"]: f"{sys.executable} {reader}"}
        parser = argparse.ArgumentParser()
        parser.add_argument("verb")
        fill.add_arguments(parser, "queue-retire")
        args = parser.parse_args(
            [
                "queue-retire",
                "--registry-root",
                str(self.tmp_path),
                "--lane",
                lane,
                *(extra or ("--reason", REASON)),
            ]
        )
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = fill.run_verb(args, store=self.store, environ=environ)
        return code, out.getvalue(), err.getvalue()


def test_the_verb_is_registered() -> None:
    assert "queue-retire" in fill.VERBS


def test_a_waiting_line_is_closed_with_the_reason_and_the_others_stay(
    tmp_path: Path,
) -> None:
    lab = _Lab(tmp_path)
    code, out, _ = lab.retire()
    assert code == 0
    assert json.loads(out) == {
        "retired": LANE,
        "was": "queued",
        "reason": f"retired: {REASON}",
        "dry_run": False,
    }
    row = lab.queue.row(LANE) or {}
    assert (row["state"], row["reason"]) == (STATE_REFUSED, f"retired: {REASON}")
    assert lab.queue.pending() == ("q-other",)


def test_a_dry_run_answers_and_leaves_the_line(tmp_path: Path) -> None:
    lab = _Lab(tmp_path)
    code, out, _ = lab.retire("--reason", REASON, "--dry-run")
    assert code == 0
    assert json.loads(out)["dry_run"] is True
    assert lab.queue.row(LANE) is None
    assert lab.queue.pending() == (LANE, "q-other")


def test_a_held_line_is_retired_and_activate_all_does_not_bring_it_back(
    tmp_path: Path,
) -> None:
    lab = _Lab(tmp_path)
    lab.queue.enqueue_documents(
        {"q-held": lab.queue.document(LANE) or ""},
        held=True,
        hold_reason="not yet",
        held_until=datetime.now(UTC) + timedelta(days=1),
    )
    code, out, _ = lab.retire(lane="q-held")
    assert (code, json.loads(out)["was"]) == (0, "held")
    assert lab.queue.activate() == 0
    assert (lab.queue.row("q-held") or {})["state"] == STATE_REFUSED


def test_a_line_waiting_out_a_delay_is_retired(tmp_path: Path) -> None:
    lab = _Lab(tmp_path)
    assert lab.queue.lease(LANE, "run-1")
    assert lab.queue.release(LANE, "run-1", "no host", delay_seconds=3600)
    code, out, _ = lab.retire()
    assert (code, json.loads(out)["was"]) == (0, "released")
    assert (lab.queue.row(LANE) or {})["attempts"] == 1


def test_a_refused_line_takes_the_reason_that_names_its_replacement(
    tmp_path: Path,
) -> None:
    lab = _Lab(tmp_path)
    assert lab.queue.lease(LANE, "run-1")
    assert lab.queue.refuse(LANE, "run-1", "stale brief")
    code, out, _ = lab.retire()
    assert (code, json.loads(out)["was"]) == (0, "refused")
    assert (lab.queue.row(LANE) or {})["reason"] == f"retired: {REASON}"


@pytest.mark.parametrize("extra", [(), ("--dry-run",)])
def test_a_name_that_is_not_stored_is_refused(
    tmp_path: Path, extra: tuple[str, ...]
) -> None:
    lab = _Lab(tmp_path)
    code, out, err = lab.retire("--reason", REASON, *extra, lane="q-absent")
    assert (code, out) == (65, "")
    assert "lane-queue REFUSED q-absent: not a stored line" in err
    assert lab.queue.row("q-absent") is None


def test_a_line_a_placer_holds_is_refused(tmp_path: Path) -> None:
    lab = _Lab(tmp_path)
    assert lab.queue.lease(LANE, "run-1")
    before = lab.queue.row(LANE)
    code, _, err = lab.retire()
    assert code == 65
    assert f"{LANE}: run-1 holds it claimed" in err
    assert lab.queue.row(LANE) == before


def test_a_line_already_sent_to_a_lane_is_refused(tmp_path: Path) -> None:
    lab = _Lab(tmp_path)
    assert lab.queue.lease(LANE, "run-1")
    assert lab.queue.complete(LANE, "run-1")
    before = lab.queue.row(LANE)
    code, _, err = lab.retire()
    assert code == 65
    assert f"{LANE}: already done" in err
    assert lab.queue.row(LANE) == before


def test_a_line_whose_lane_holds_an_open_claim_is_refused(tmp_path: Path) -> None:
    lab = _Lab(tmp_path)
    lab.says("CLAIM", 20)
    code, _, err = lab.retire()
    assert code == 65
    assert f"{LANE}: a lane holds it claimed" in err
    assert lab.queue.row(LANE) is None


def test_a_claim_taken_again_after_a_terminal_is_open(tmp_path: Path) -> None:
    lab = _Lab(tmp_path)
    lab.says("CLAIM", 50)
    lab.says("TERMINAL", 40)
    lab.says("CLAIM", 30)
    assert lab.retire()[0] == 65


def test_a_line_whose_lane_ended_is_retired(tmp_path: Path) -> None:
    lab = _Lab(tmp_path)
    lab.says("CLAIM", 50)
    lab.says("TERMINAL", 40)
    lab.says("CLAIM", 10, lane="q-other")
    assert lab.retire()[0] == 0


def test_claims_that_cannot_be_read_change_nothing(tmp_path: Path) -> None:
    lab = _Lab(tmp_path)
    broken = tmp_path / "broken.py"
    broken.write_text("import sys\nsys.exit('read refused')\n")
    config = fill.load_queue_config(str(tmp_path))["lane_rows"]
    lab.environ = {config["command_env"]: f"{sys.executable} {broken}"}
    code, _, err = lab.retire()
    assert code == 69
    assert "read refused" in err
    assert lab.queue.row(LANE) is None


def test_a_run_by_hand_reads_claims_with_the_contract_s_command(
    tmp_path: Path,
) -> None:
    """With no step environment the declared command is run; here it does not exist, so nothing is retired."""
    lab = _Lab(tmp_path)
    lab.environ = {}
    code, _, err = lab.retire()
    assert code == 69
    assert "is not set" not in err
    assert lab.queue.row(LANE) is None


def test_a_blank_reason_is_refused_and_a_missing_one_is_a_usage_error(
    tmp_path: Path,
) -> None:
    lab = _Lab(tmp_path)
    code, _, err = lab.retire("--reason", "  ")
    assert code == 65
    assert "reason" in err
    with pytest.raises(SystemExit):
        lab.retire("--dry-run")
    assert lab.queue.row(LANE) is None
