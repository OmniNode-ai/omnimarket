---- MODULE LabStablePromote ----
\* OMN-27239 (task T2 of the lab rings plan, section 4.3): promotion and rollback of the lab stable
\* pin, with an interrupted promotion, an interrupted rollback, a stalled holder that resumes after
\* the lease expired, and the host watchdog.
\*
\* Modelled: one candidate build B beside the running build A. Actors: promoters (a set) and one
\* rollback actor RB. A bus-side store holds the rollout lock, the fencing token and the 24 hour
\* promotion count; the host agent holds the rollout record (idle, flipping, rolling), the token that
\* wrote it, the highest token it has accepted, which builds have their consumers on (writers) and
\* which build serves. Every effect a promoter or the rollback makes on the host (write the record,
\* quiesce, enable, commit, restore) is checked by the host agent against the token. The lock lease
\* may expire at any time, also for a live holder (a stall); the holder then resumes with a stale token.
\* The host watchdog may fire at any time while the record is flipping or rolling: it puts the
\* previous build A back as the one with consumers on and the record to idle (a revert for a flipping
\* record, a roll forward to the verified prior pin for a rolling record), as one host-local step.
\* A promoter whose health check fails after the flip restores A in the same one host-local step.
\* Rollback is exempt from the quota and needs serving = B (a verified prior pin A exists).
\*
\* Left out: the candidate's smoke operations before the flip (they only gate Start and add no state
\* to the lock protocol), migrations (T2 AC8), multi host rollout (T5), the git mirror, the ledger spool
\* row (a recovery writes it first and no step here waits on it), real time (the lease and the
\* watchdog timeout are nondeterministic), and the quota window (the count only grows).
\*
\* Knobs, one mutant each (see the configs): Fenced, Quiesce, WatchdogOn, WatchdogRollsForward.
EXTENDS Integers, FiniteSets

CONSTANTS Promoters, RB, QuotaMax, MaxTok, InitCount, InitServing,
          Fenced, Quiesce, WatchdogOn, WatchdogRollsForward

Actors == Promoters \cup {RB}

VARIABLES lock, tok, hostTok, rec, recTok, serving, writers, count, pc, myTok, wdUsed

vars == <<lock, tok, hostTok, rec, recTok, serving, writers, count, pc, myTok, wdUsed>>

Builds == {"A", "B"}
Live == {"locked", "started", "wrote", "quiet", "on"}

TypeOK ==
  /\ lock \in Actors \cup {"none"}
  /\ tok \in 0..MaxTok /\ hostTok \in 0..MaxTok /\ recTok \in 0..MaxTok
  /\ rec \in {"idle", "flipping", "rolling"}
  /\ serving \in Builds
  /\ writers \subseteq Builds
  /\ count \in 0..QuotaMax
  /\ pc \in [Actors -> Live \cup {"idle", "done", "restored", "refused", "crashed"}]
  /\ myTok \in [Actors -> 0..MaxTok]
  /\ wdUsed \in BOOLEAN

Init ==
  /\ lock = "none" /\ tok = 0 /\ hostTok = 0 /\ rec = "idle" /\ recTok = 0
  /\ serving = InitServing /\ writers = {InitServing}
  /\ count = InitCount /\ pc = [a \in Actors |-> "idle"] /\ myTok = [a \in Actors |-> 0]
  /\ wdUsed = FALSE

\* The host agent accepts an effect of actor a only for the record it wrote.
Ok(a, r) == rec = r /\ (~Fenced \/ (recTok = myTok[a] /\ myTok[a] >= hostTok))

Release(a) == IF lock = a THEN "none" ELSE lock

Acquire(a) ==
  /\ pc[a] = "idle" /\ lock = "none" /\ tok < MaxTok
  /\ IF a = RB THEN serving = "B" ELSE (serving = "A" /\ count < QuotaMax)
  /\ lock' = a /\ tok' = tok + 1 /\ myTok' = [myTok EXCEPT ![a] = tok + 1]
  /\ pc' = [pc EXCEPT ![a] = "locked"]
  /\ UNCHANGED <<hostTok, rec, recTok, serving, writers, count, wdUsed>>

Start(a) ==  \* the candidate (or the prior pin) is checked and up beside the running build, consumers off
  /\ pc[a] = "locked"
  /\ pc' = [pc EXCEPT ![a] = "started"]
  /\ UNCHANGED <<lock, tok, hostTok, rec, recTok, serving, writers, count, myTok, wdUsed>>

WriteRecord(a) ==  \* the flipping (promotion) or rolling (rollback) step
  /\ pc[a] = "started" /\ rec = "idle" /\ (~Fenced \/ myTok[a] >= hostTok)
  /\ rec' = IF a = RB THEN "rolling" ELSE "flipping"
  /\ recTok' = myTok[a] /\ hostTok' = myTok[a]
  /\ pc' = [pc EXCEPT ![a] = "wrote"]
  /\ UNCHANGED <<lock, tok, serving, writers, count, myTok, wdUsed>>

Quiet(a) ==  \* the running build's consumers stop
  /\ pc[a] = "wrote" /\ Ok(a, IF a = RB THEN "rolling" ELSE "flipping")
  /\ writers' = IF Quiesce THEN {} ELSE writers
  /\ hostTok' = myTok[a]
  /\ pc' = [pc EXCEPT ![a] = "quiet"]
  /\ UNCHANGED <<lock, tok, rec, recTok, serving, count, myTok, wdUsed>>

Enable(a) ==  \* the other build's consumers start and the consumer address moves to it
  /\ pc[a] = "quiet" /\ Ok(a, IF a = RB THEN "rolling" ELSE "flipping")
  /\ LET to == IF a = RB THEN "A" ELSE "B"
     IN /\ writers' = writers \cup {to} /\ serving' = to
  /\ hostTok' = myTok[a]
  /\ pc' = [pc EXCEPT ![a] = "on"]
  /\ UNCHANGED <<lock, tok, rec, recTok, count, myTok, wdUsed>>

Commit(a) ==  \* publish the pin, close the record, release the lock
  /\ pc[a] = "on" /\ Ok(a, IF a = RB THEN "rolling" ELSE "flipping")
  /\ rec' = "idle" /\ hostTok' = myTok[a]
  /\ count' = IF a = RB THEN count ELSE count + 1
  /\ lock' = Release(a)
  /\ pc' = [pc EXCEPT ![a] = "done"]
  /\ UNCHANGED <<tok, recTok, serving, writers, myTok, wdUsed>>

Restore(a) ==  \* health not 200 after the flip: the promoter puts A back
  /\ pc[a] = "on" /\ a # RB /\ Ok(a, "flipping")
  /\ writers' = {"A"} /\ serving' = "A" /\ rec' = "idle" /\ hostTok' = myTok[a]
  /\ lock' = Release(a)
  /\ pc' = [pc EXCEPT ![a] = "restored"]
  /\ UNCHANGED <<tok, recTok, count, myTok, wdUsed>>

Refuse(a) ==  \* the host agent refuses a stale actor's effect and the actor stops
  /\ pc[a] \in {"wrote", "quiet", "on"}
  /\ ~Ok(a, IF a = RB THEN "rolling" ELSE "flipping")
  /\ pc' = [pc EXCEPT ![a] = "refused"]
  /\ UNCHANGED <<lock, tok, hostTok, rec, recTok, serving, writers, count, myTok, wdUsed>>

Crash(a) ==
  /\ pc[a] \in Live
  /\ pc' = [pc EXCEPT ![a] = "crashed"]
  /\ UNCHANGED <<lock, tok, hostTok, rec, recTok, serving, writers, count, myTok, wdUsed>>

Expire ==  \* the lease runs out, for a crashed or a stalled holder alike
  /\ lock # "none" /\ lock' = "none"
  /\ UNCHANGED <<tok, hostTok, rec, recTok, serving, writers, count, pc, myTok, wdUsed>>

Watchdog ==
  /\ WatchdogOn
  /\ \/ rec = "flipping"
     \/ rec = "rolling" /\ WatchdogRollsForward
  /\ writers' = {"A"} /\ serving' = "A" /\ rec' = "idle" /\ wdUsed' = TRUE
  /\ UNCHANGED <<lock, tok, hostTok, recTok, count, pc, myTok>>

Next ==
  \/ Expire \/ Watchdog
  \/ \E a \in Actors : Acquire(a) \/ Start(a) \/ WriteRecord(a) \/ Quiet(a) \/ Enable(a)
                        \/ Commit(a) \/ Restore(a) \/ Refuse(a) \/ Crash(a)

Spec == Init /\ [][Next]_vars /\ WF_vars(Watchdog)

\* ---- properties ----
OneConsumer == Cardinality(writers) <= 1
SettledConsistent == rec = "idle" => writers = {serving}
QuotaRespected == count <= QuotaMax
TokenMonotone == [][tok' >= tok /\ hostTok' >= hostTok]_vars
Settles == [](rec \in {"flipping", "rolling"} => <>(rec = "idle"))

\* ---- witnesses: each is meant to be violated, proving the path is reachable ----
NotPromoted == ~(\E a \in Promoters : pc[a] = "done")
NotRestored == ~(\E a \in Promoters : pc[a] = "restored")
NotRolledBackAtQuota == ~(pc[RB] = "done" /\ count = QuotaMax)
NotStaleRefused == ~(\E a \in Actors : pc[a] = "refused")
NotWatchdogUsed == ~wdUsed
====
