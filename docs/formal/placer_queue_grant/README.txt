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
of PlacerGrant or a stutter, OR one of three steps the grant model lacks:
  RenewAfterLapse  renew() makes a lapsed lease live again, same generation
  RevokeLive       a revocation by age while the lease is still live
  LateSend         a placer paused between mark and send emits the older mark,
                   after a successor replaced it
So the strict statement "every step is a grant step or a stutter" is FALSE
(strict_projection, shortest: Lease, Lapse, Renew). The rules of the grant model
are therefore also checked directly on the mapped state, in the same run. The
strict case stops at the first such step; RevokeLive and LateSend were not each
shown with a strict case of their own, so their need is argued from the code.

Finding: no settlement after a crash mid-run
--------------------------------------------
Settlement compares the receipt with the CURRENT lease generation (as PlacerGrant
Exact does). A placer that ends between the engine start and the settlement is
followed by a successor with a higher generation, so the line is never done
(chk_no_settle_after_crash_mid_run holds over the whole space) and ends held in
review with the matching "ok" receipt beside it
(wit_held_with_receipt_after_crash). It is safe, and it is not what a user wants.
The build needs a rule that settles by the mark's own identity. That rule is NOT
modelled here.

Bounds, and what was given up
-----------------------------
Model: 2 placers, 1 line, 2 launcher processes, 2 sends, 2 lease generations,
1 reassignment, 1 attempt, 2 lapse moments; duplicate delivery and target down
together, each at most once; lost confirmation as below.
Given up, because larger runs did not end in nine minutes: a third launcher
process (so no duplicate beside two sends), a third lease generation (so no
second takeover), a second attempt. Tried and not ended (launchers /
generations / attempts): 3/3/2, 2/3/2, and 2/2/1 before the reductions below.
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
