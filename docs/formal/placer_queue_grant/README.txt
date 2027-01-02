docs/formal/placer_queue_grant: a model of one queue line's row
as the queue can write it.

Covers: assignment, a guarded mark, send, one consume of the
launch authority, the target's slot, physical start, claim,
receipt, settlement, revocation, the pass report, verdicts
from old readings and new texts.

Model only. No code of placer, queue or runner is changed.

Files:
- PlacerQueueGrant.tla (the model)
- Reach.tla (ordered witness stories)
- BUILD.txt (what the build of the queue must do; its file
  and line numbers were read before this folder was committed
  and may have moved)
- one .cfg per case
- results/ (one .out per case and SUMMARY.txt with the sha256
  of each module, config and output)

The property Projection checks steps against
../placer_grant/PlacerGrant.tla, the start-grant model.
Only that module is carried here; its own case matrix is not.

Run:
TLA2TOOLS_JAR=<jar> JAVA=<java> python3 -m tests.formal.placer_queue_grant_tlc [case ...]
One case at a time, at most 4 workers and 4 GB, each case
stopped after 9 minutes and recorded as DID-NOT-END.

tests/formal/test_placer_start_once_queue_model.py checks
that the recorded results are for the committed files.
CI has no model checker, so it does not rerun the model.

Cases:
- Model* cases are the design and pass every rule.
- p*, r* and mut_* cases are planted or faulty versions and
  are refused by the named rule (mut_refuses_all passes, its
  fault being that the clean story is gone).
- wit_* cases show that a story is reachable, by violating the
  invariant that says it never happens. wit_held_reassigned_with_receipt
  passes instead: that story is gone from the design.
- strict_projection, chk_no_settle_after_crash_mid_run and
  old_statement_by_generation are recorded as violated: they show where
  the design differs from a stricter or an older statement.

Model_exit_reopen has the audited exit, deaths and verdicts together: each
alone passed while the three together gave a second start, until a reopen took
a new attempt number.
It leaves out duplicate delivery, new texts and an unreadable target, has one
lapse and two sends, so at most two attempts of one text are explored.
wit_reopened_starts shows that the reopened work starts, and the p13_* cases
are refused: the exit keeps no record, the reopen keeps the number, the reopen
of a withdrawn line keeps it, the number is given while the earlier run lives.

Model has one attempt per line. Model_retry has two attempts
per line, so a failed run with an attempt left is explored;
r4_retry_leaves_text_waiting is its planted version.

r5_consume_after_lease_end plants a consume that does not
test the lease's end; the property Projection refuses it.

Model_repairs is run with one lapse. With two lapses it did
not end within the limit in earlier runs.

The audit, verdicts, repairs and incoming scopes leave
Projection out: the grant model has no such writes.

Not shown: no store, host or engine; no liveness; no two
lines or two hosts; no clock; nothing was compared with
running code.
