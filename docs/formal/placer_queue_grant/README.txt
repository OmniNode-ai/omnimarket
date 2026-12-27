PlacerQueueGrant: the queue, as it can write, keeping the promises of the start grant
====================================================================================

MODEL ONLY. No code of placer, queue or runner changed.

Writers of a lease row
----------------------
The list closes inside this repository: every write of workqueue:lease:<line>
goes through HandlerFloorFillWorkQueue._write (handler_floor_fill_work_queue.py
493-496). The other writers of the same table (the fill orchestrator's state and
answer rows, the branch deploy row) use other keys. Closed means one class, not
guarded: several of its callers drop a mark without any guard (BUILD.txt, B5),
and an older deployed checkout writes the same rows with the old methods.

Callers (method: file:line, under src/omnimarket/nodes; LQ is
node_lab_fill_temporal_effect/handlers/lane_queue.py, RF is
node_lab_fill_temporal_effect/runtime_lane_queue_fill.py). The build makes each
go through the one class as it does now; the "build" column is what the method
must add for an assigned row.

  method            callers                                     build
  lease             LQ 535, 826, 878, 893, 910, 948, 972, 978;  refuse while a consumed grant
                    RF 1634; lease_next 511                     is undecided; keep the fields
  mark_started      LQ 1222                                     assignment and mark, one commit
  renew             LQ 1210                                     store the hold moment first
  clear_started     LQ 981                                      refuse an assigned row
  complete          LQ 538, 880, 948, 1213, 1239                settle by the receipt
  release           LQ 602, 894, 1147, 1187, 1191, 1196, 1217   refuse a marked assigned row
  refuse            LQ 539, 596, 915, 972, 1198, 1204; RF 1635  keep mark and grant
  retire            LQ 569 (from RF 2283)                       refuse a marked assigned row
  reopen            LQ 826, 871; RF 1632                        refuse an assigned row
  activate          RF 2251                                     refuse unless the slot is revoked
  _hold, _gate      queue class 256-281 (enqueue_documents:     keep the fields
                    RF 1877, backfills, host drift)
The keys workqueue:index and workqueue:document:<line> (enqueue, put_document,
import_file) are other keys and are not the assigned row.

Table of transitions
--------------------
"class" is handler_floor_fill_work_queue.py.

  Lease        class lease 306-325; gen, the Decided test and the hold moment:
               asked of the build
  Lapse        _lapses_at 472-477 and time; no write
  Renew        class renew 351-356, _mine 482-491 (no expiry test); moment:
               asked of the build
  Crash        process end (no line of code)
  Reassign     asked of the build (put_document 195-205 writes another key)
  Mark         class mark_started 341-349; assignment, send number: asked
  Send         LQ 1222-1230 (mark, then place); request from the mark: asked
  Duplicate    delivery (no line of code)
  Consume      asked of the build; a compare-and-set as class _write 493-496
               plus an expiry test in the statement
  Deny         asked of the build (the refused answer of Consume)
  Reply, ClaimRow, TakeSlot, Exec, Seen, EndRow, Receipt, RefuseStart
               the launcher and target, as ../placer_grant; TakeSlot and the
               start evidence are asked of the build
  Accept       adapter_ssh_transport.py 487-501; changes nothing
  Revoke, Age, Pass, UnreadPass      asked of the build
  HandBack     class release 379-404, unmarked line
  Release      asked of the build (class release, older mark, slot revoked)
  Reset        class activate 283-304; the slot test: asked
  Settle       class complete 367-377, refuse 406-410, release 379-404; the
               receipt match inside the write: asked
  ReadAbsent   class refuse 406-410 (mark kept: asked, _close keeps only
               _CARRIED)
  RoundWrite   fault only: clear_started 358-365, reopen 442-459, activate
  Assign       fault only

A failed compare-and-set changes nothing and is a stutter. A write that landed
while its answer was lost is Crash after that write.

The projection
--------------
Projection (checked on every step of every reachable state): each step is a step
of PlacerGrant or a stutter, OR one of four steps the grant model lacks:
  RenewAfterLapse  renew() makes a lapsed lease live again, same generation
  RevokeLive       a revocation by age while the lease is still live
  SettleBySuccessor  a later holder settles the older generation's mark
  LateSend         a placer paused between mark and send emits the older mark,
                   after a successor replaced it
So the strict statement "every step is a grant step or a stutter" is FALSE
(strict_projection, shortest: Lease, Lapse, Renew). The rules of the grant model
are therefore also checked directly on the mapped state, in the same run. The
strict case stops at the first such step; RevokeLive and LateSend were not each
shown with a strict case of their own, so their need is argued from the code.

Settlement by the identity of the mark
--------------------------------------
Before this rule, settlement compared the receipt with the CURRENT lease
generation, so after a placer ended mid-run no successor could settle and the
line stayed held beside its "ok" receipt. The rule now modelled:
  1. The row keeps the mark of the one start: launch, send number, grant. Only a
     new start replaces the mark; a lease does not.
  2. A receipt settles when it names exactly the grant of the CURRENT mark
     (launch, send number, grant id, line key, and the target's own consume
     record of that grant), whoever holds the lease and whatever its generation.
     The settling placer holds a LIVE lease; its write compares the whole row
     (mark, lease generation, state). The assignment revision must still equal
     the mark's, as before.
  3. A receipt that names an older mark settles nothing. (Writing it down with
     its grant id is asked of the build and is not modelled.)
  4. No receipt: the line stays held. Absence never settles.
  5. A settled or closed line is not settled again.

chk_no_settle_after_crash_mid_run is now VIOLATED, by: start, crash, takeover,
receipt, settled once. SettleEnabled is checked in every reachable state: an
open line, a live holder and a stored receipt of the current mark imply that
Settle is enabled for that holder. No liveness is claimed.

Old and new statement: NoStaleSettle is stated on the mark. The old statement,
which also required the lease generation, is kept as NoStaleSettleByGeneration
and is violated by the design (old_statement_by_generation): that is where the
two differ.

The grant model is not edited. Its Exact requires the mark's generation to equal
the line's, so it is NARROWER than the queue rule. The projection therefore has a
fourth added step, SettleBySuccessor, allowed only with the current mark, the
line key, the writer's live lease and an unchanged row. For an "ok" receipt it
changes only the line's state; for a "refused" or "failed" receipt it writes what
the grant model's settlement writes (mark and grant dropped, and the attempt
number for "failed").

The foreign receipt (same launch and send number, other line key) is taken as
always lying there, which covers every moment of its arrival and adds no state.

Still held beside a receipt (open, not fixed here)
--------------------------------------------------
- wit_held_reassigned_with_receipt: the assignment gets a new revision after the
  engine started; the old launch's "ok" receipt is not taken, and the slot is
  "exec", so the line is not excluded and not released. From the guards it stays
  held. The rule's words ("the current mark") would allow taking it; that would
  close a line whose newer assignment did not run. Second reader to decide.
- wit_held_with_receipt_after_crash (still VIOLATED): the bounded reads ran out
  and put the line in review BEFORE the receipt arrived. A line in review is not
  leased, so nothing settles it.

Bounds, and what was given up
-----------------------------
Model: 2 placers, 1 line, 2 launcher processes, 2 sends, 2 lease generations,
1 reassignment, 1 attempt, 2 lapse moments; duplicate delivery and target down
together, each at most once; lost confirmation as below.
Given up, because larger runs did not end in nine minutes: a third launcher
process (so no duplicate beside two sends), a third lease generation (so no
second takeover), a second attempt. Tried and not ended (launchers /
generations / attempts): 3/3/2, 2/3/2, and 2/2/1 before the reductions below.
Third generation, settle rules alone (3 generations, 3 lapses; edits, duplicate
and target-down off; crashes and deaths on): did NOT end in 9 minutes. At the
limit 755,207 distinct states, search depth 26, 43,698 queued, no violation
reported. NOT COVERED. mut_successor_without_lease runs at 3 generations and
stops at its first violation, so it has no exhaustive control at 3 generations;
its control is Model at 2.
Reductions that remove states, ARGUED and not checked by an equivalence run:
  - wrapper accepted and a lost confirmation change no state in the design, so
    they are stutters;
  - a killed launcher, a lost message and a stopped placer take no further step,
    which every behaviour already allows, so Model leaves Die and Crash out. The
    crash stories are reached with them on.

Run
---
  TLA2TOOLS_JAR=<jar> JAVA=<java> python3 -m tests.formal.placer_queue_grant_tlc
Select the test with -k "placer_start_once and launch_authority_is_revoked_not_lapsed".
One case per fault; the restored control of each is Model itself (same constants,
all rules), and of refuses_all it is wit_clean.

Not shown
---------
- No store, host or engine: A-FENCE and the expiry test in the statement are
  assumed. Nothing was compared with running code.
- Progress: no liveness property is checked here.
- A second attempt, a third launcher or generation (see Bounds).
- Older deployed writers of the same rows.
- Progress of the work itself, and the running code.


THE RULES OF THE TWELVE POINTS (added after one independent reading)
===================================================================
MODEL ONLY. LINE_LIFE.md says it in plain words; BUILD.txt (this folder) says
what the build must do, by file and line. BUILD.txt replaces the build note that
stood here before.

Scopes. No single run holds every feature together: it does not end in nine
minutes. Each scope is the design with one group switched on, and carries every
rule. "Model" (duplicate delivery and unreadable target both on) is split into
Model_outage and Model_duplicates. The cases after_01 to after_12 are the model
run after each point (duplicate delivery off). The step-by-step check against
the grant model (Projection) is left out of the audit, verdicts, repairs and
incoming scopes: the grant model has no such writes. Its own rules are still
checked there on the mapped state.

Three stories met while building (results of the runs that first showed them):
1. A held list of only "no live holder or in review" breaks EveryPassReports:
   consume, lapse, renew; the line has a live holder again and is unresolved.
   The list is the union of both duties.
2. Releasing the grant on a final "failed" receipt breaks AtMostOneStart: settle,
   reset, mark, send, a second start of the same attempt. The grant is kept, so
   such a line stays in review and listed, with no write that ends it. OPEN.
3. An audited exit that writes no closing record breaks UnresolvedStaysHeld
   (case p05_exit_is_no_record). The audit record counts as the run's receipt.

Readings of the plan that a second reader should check:
- A revision that arrives after the authority was given but before the program
  started is pending; the old text still starts.
- A claim never completes an assigned line, so "already met" and "pull request
  merged" no longer complete one either, marked or not.
- The pass that reads and reports in two steps calls itself incomplete when the
  line changed in between; only a lapse is judged at report time.

Not covered: every scope together; a second attempt with the new features;
liveness; two lines or two hosts; a clock; a successor that wants another host;
older deployed writers; running code.
