PlacerStart: one assigned job from a queue line, started at most once
====================================================================

NAMED ASSUMPTION (A-CAS), NOT DISCHARGED HERE
---------------------------------------------
The mark and the settlement are each one atomic compare-and-set on line version, owner,
lease generation and assignment digest. The queue's own model has to discharge it. Until
then no placer code may be built from this model. The queue's proof must hold for the same
identities and the same lease boundary: a generation changes only when a lease is taken; a
lapsed lease that nobody took still holds; the generation never goes down or resets. A
changed text, and an equal text with a new revision, both count as a changed assignment.
The exclusion of an attempt (the mark) survives the end of the lease and a change of owner.

The queue as it is does not meet this: its mark, renew, complete, release and refuse compare
the holder's name and the state, on the version read just before the write. No lease
generation and no assignment digest is compared (handler_floor_fill_work_queue.py).

Other assumptions
-----------------
A-DELIVERY   a sent start request reaches a physical start at most once. The lane start
             workflow refuses a second CLAIM for one attempt (docs/formal/lane_start, R4);
             this model does not prove it.
A-RECONCILE  (progress only) a lease is taken again and reconciliation runs, fairly; a
             placer that lives and holds its own mark does send.
A-EVIDENCE   (progress only) authoritative evidence arrives in the end: no request is
             lost, no worker dies, and the assignment is not edited.
Every row of results/SUMMARY.txt names the assumptions it rests on.

Files
-----
PlacerStart.tla   the model; its header says what it models and what the placer may read
Model.cfg         the design: seven rules, and TypeOK
Model_answers.cfg the design with the send's answer arriving late or lost (edits off)
Model_wide.cfg    the design with four lease generations, three sends and three reads
live_review.cfg   progress with losses: a marked line ends done, unmarked or in review
live_evidence.cfg progress when the evidence arrives: the sent mark is resolved
mut_*.cfg         broken versions: each sets ONE knob FALSE and checks the one rule it breaks
wit_*.cfg         witnesses: each violates a "never" invariant, so the state is reachable
results/          one output per config (last line exit=<code>) and SUMMARY.txt
BUILD.txt         what each rule asks of the code that is not written yet
VERDICT.txt       the design review (none yet)

Run
---
  TLA2TOOLS_JAR=<tla2tools.jar> python3 tests/formal/placer_start_tlc.py

java -Xmx4g, one config at a time, at most 4 workers, states on disk, 9 minute limit per
config. Mutations and witnesses run on one worker, so each trace is a shortest one.
tests/formal/test_placer_start_model.py (select with -k placer_start_once) checks the
recorded results and each broken version's recorded counterexample. It does not run the
checker, so a change to the model or a config fails it until the command above has run.

What is modelled
----------------
Model.cfg: one line, two placers, two send slots, three lease generations, two text revisions, two
attempts, two reads of nothing before review. These are bounds of the model, not limits of
operation; the limits belong in the settings store. Steps: take the lease, read the
assignment, guarded mark, send, CLAIM, physical start, durable receipt, settle. The CLAIM
comes before the start, as in the lane start workflow. The assignment's repository, commit,
brief digest, ticket, arm, delivered criteria and host are one digest (content and revision);
attempt and lease generation are separate fields.

Receipts: ok (settles the line), failed (frees a new counted attempt), refused (the start was
refused before launch: frees the SAME attempt number, as the queue's uncounted release does).
That reuse of an attempt number is why the lease generation has to be part of the match.

Rules
-----
AtMostOneStart            at most one physical start per assignment and attempt
NoSendOverUnresolved      no send while an earlier send has no receipt
UnresolvedStaysHeld       a send without a receipt keeps the line marked and not done
NoStaleSettle             a receipt of an earlier generation changes nothing
OnlyReceiptSettles        an exit code zero settles nothing
MarkedWhatWasRead         the mark is for the assignment and generation that were read
ObservationTouchesNothing an observation never writes the live line
ReachesDoneOrReview, EvidenceResolves   progress, under A-RECONCILE and A-EVIDENCE

What the placer reads
---------------------
The line and durable receipts. It does not read the process or the answer, so the three
histories "never started", "still running" and "finished without a stored receipt" look the
same to it: after the bounded reads the line moves to review, the mark stays, no result is
made up and nothing is sent again. A test checks that no design action of the placer reads the
process state or the answer. The three wit_review_* configs reach review in each history.

Not shown
---------
- A-CAS and A-DELIVERY.
- NoStaleSettle and MarkedWhatWasRead hold in the design by construction of the guards; their
  value is that the matching broken version violates them.
- In the design no action reads the answer, so "a late or lost answer settles nothing" is by
  construction; the broken versions that do read it fail.
- ObservationTouchesNothing is trivial in the design: the observation writes only its copy.
- Review does not stop a first send that is still to come: another holder can read nothing
  and move a marked line to review before the marking placer's send goes out. It is still one
  start, but a person resolving a review must not release the mark unless the runner can no
  longer start that request.
- An edit after the mark does not stop the send of the marked assignment; its receipt never
  settles the edited line, which ends in review.
- A review is left only by a matching receipt. How a person releases it is not modelled.
- Clocks, more placers or lines, a placer that crashes twice, and larger bounds than above.
- The model has not been compared with running code: there is no placer code.
