# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The same program as the tests, with more length.

``python -m tests.nodes.node_placer_row_reducer.queue_long_run --seed 2055``

It searches the handler as it is, with nothing left out, then every other scope,
walks at random from the printed seed, holds the world to the model and the
judge to the recorded cases, and tries every planted fault. It prints what each
part reached and exits 1 when the handler shows any fault.
"""

from __future__ import annotations

import argparse
import sys

from tests.nodes.node_placer_row_reducer import queue_judge as judge
from tests.nodes.node_placer_row_reducer import queue_model as qm
from tests.nodes.node_placer_row_reducer import queue_planted as planted
from tests.nodes.node_placer_row_reducer import queue_world as qw
from tests.nodes.node_placer_row_reducer.queue_conformance import walk
from tests.nodes.node_placer_row_reducer.queue_search import (
    Found,
    Report,
    replay,
    search,
    walks,
)

SCOPES: dict[str, qw.Bounds] = {
    "exit_reopen": qw.Bounds(audit=True, verdicts=True, deaths=True),
    "exit_reopen_left_out": qw.Bounds(
        audit=True, verdicts=True, deaths=True, no_reopen_after_exit=True
    ),
    "edits": qw.Bounds(max_gen=3, edits=True),
    "retry": qw.Bounds(max_att=2, max_mom=2, edits=True),
    "messages": qw.Bounds(dups=True, redeliver=True, lost=True, aging=True),
    "foreign_identity": qw.Bounds(foreign=True),
    "together_two_attempts": qw.Bounds(
        audit=True,
        verdicts=True,
        deaths=True,
        max_att=2,
        edits=True,
        no_reopen_after_exit=True,
    ),
}
# one more lease, send and launch: not finished within a run, so stopped by time
WIDER = qw.Bounds(
    max_gen=3,
    max_send=3,
    max_launch=3,
    max_att=2,
    max_mom=2,
    max_edit=2,
    audit=True,
    verdicts=True,
    deaths=True,
    edits=True,
    dups=True,
    redeliver=True,
    lost=True,
    aging=True,
    foreign=True,
    no_reopen_after_exit=True,
)
# a request read before and written after other steps
DELAYED = qw.Bounds(verdicts=True, max_mom=1)

WORDS = {
    "lease": "placer {p} takes the lease on the line",
    "lease_review": "placer {p} takes a lease to apply a stored receipt",
    "renew": "placer {p} renews its lapsed lease",
    "mark": "placer {p} assigns and marks the line",
    "send": "placer {p} sends the start message",
    "hand_back": "placer {p} hands the line back",
    "release": "placer {p} drops the older mark",
    "read_absent": "placer {p} reports the run as read and absent",
    "revoke": "placer {p} asks to revoke the slot",
    "pass": "a pass reports the lapse, or the age of the grant",
    "age": "the grant reaches its longest age",
    "reset": "the line in review is put back",
    "lapse": "the lease lapses",
    "reassign": "a newer text is accepted",
    "audit_read": "a person reads that no process of the run lives",
    "audit_exit": "the person records the audited exit",
    "verdict_read": "a person reads the line for a verdict",
    "consume": "launch {j} asks for the approval to start",
    "consume_lost": "launch {j} is approved and the answer is lost",
    "consume_foreign": "a request with a foreign identity asks for approval",
    "duplicate": "launch {j} is sent a second time",
    "redeliver": "the approved message of launch {j} is delivered again",
    "reply": "launch {j} gets the answer",
    "claim": "launch {j} claims the work",
    "take_slot": "launch {j} takes the slot at the target",
    "refuse_start": "the target refuses launch {j} and revokes its slot",
    "exec": "launch {j} EXECUTES",
    "wrapper": "the wrapper of launch {j} reports that it accepted",
    "seen": "the target shows launch {j} running",
    "report_seen": "the sighting of launch {j} is written to the line",
    "end": "the run of launch {j} ends",
    "receipt_ok": "launch {j} leaves the receipt: succeeded",
    "receipt_failed": "launch {j} leaves the receipt: failed",
    "die": "the process of launch {j} dies",
    "commit": "the request held back is now written",
}


def words(history: tuple[qw.Action, ...]) -> str:
    """A history, step by step, in plain words. Launches count from 1."""
    lines = []
    for n, (name, arg) in enumerate(history, 1):
        held = name.startswith("hold:")
        plain = name.removeprefix("hold:")
        if plain == "verdict":
            text = f"the person writes the verdict: {qw.VERDICTS[arg]}"
        elif plain in ("settle", "lease_review"):
            what = "settles from" if plain == "settle" else "takes a review lease for"
            text = f"placer {arg % 2 + 1} {what} the receipt of launch {arg // 2 + 1}"
        else:
            text = WORDS[plain].format(p=arg + 1, j=arg + 1)
        lines.append(f"{n:3}. {text}{' (read now, written later)' if held else ''}")
    return "\n".join(lines)


def _show(report: Report, name: str) -> list[Found]:
    print(report.line(name), flush=True)
    print(f"  steps by kind: {dict(report.kinds.most_common())}")
    for found in report.found.values():
        print(f"  {found.fault}: a shortest history of {len(found.history)} steps")
        print(words(found.history), flush=True)
    return list(report.found.values())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--walks", type=int, default=2000)
    parser.add_argument("--walk-length", type=int, default=80)
    parser.add_argument("--wider-seconds", type=float, required=True)
    parser.add_argument("--skip-proofs", action="store_true")
    args = parser.parse_args()
    handler_faults: list[Found] = []

    for name, bounds in SCOPES.items():
        handler_faults += _show(search(qw.Queue(bounds), liveness=True), name)
    handler_faults += _show(
        search(qw.Queue(WIDER), liveness=True, budget_seconds=args.wider_seconds),
        "wider",
    )
    handler_faults += _show(
        search(qw.Queue(DELAYED), split=True, budget_seconds=args.wider_seconds),
        "delayed_writes",
    )
    queue = qw.Queue(WIDER)
    found, steps = walks(
        queue, seed=args.seed, count=args.walks, length=args.walk_length
    )
    print(f"random walks: seed={args.seed} walks={args.walks} steps={steps}")
    for one in found.values():
        _, faults, _ = replay(queue, one.history)
        print(f"  {one.fault} ({len(faults)} faults), shortened:")
        print(words(one.history))
    handler_faults += found.values()

    if not args.skip_proofs:
        for case, (cfg, _, _) in qm.RECORDED.items():
            states, judged, faults = judge.judge_model(cfg)
            print(f"judge over {case}: states={states} steps={judged} {faults=}")
        for name in ("exit_reopen_left_out", "retry", "messages"):
            pairs, matched, unchanged, departure = walk(qw.Queue(SCOPES[name]))
            print(
                f"world against model, {name}: pairs={pairs} matched={matched} "
                f"unchanged={unchanged} departure={departure}",
                flush=True,
            )

    for fault in planted.FAULTS:
        report = search(
            qw.Queue(fault.bounds, planted.load(fault)),
            stop_at=fault.catches[0],
            liveness=True,
        )
        hit = report.found.get(fault.catches[0])
        caught = f"{len(hit.history)} steps" if hit else "NOT CAUGHT"
        print(f"planted {fault.name}: {fault.catches[0]}: {caught}", flush=True)

    worst = sorted({f.fault for f in handler_faults})
    print(f"faults of the handler: {worst or 'none'}")
    return 1 if worst else 0


if __name__ == "__main__":
    sys.exit(main())
