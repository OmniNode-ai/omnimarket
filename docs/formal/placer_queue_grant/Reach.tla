------------------------------- MODULE Reach -------------------------------
(* Two stories that need an order of steps. PlacerQueueGrant is unchanged. *)
EXTENDS PlacerQueueGrant

\* violated: a pass found the slot taken after the age, the line stayed held, and
\* only then did the engine start
NeverStartAfterSlotWasTaken ==
  [][\A s \in Launch :
       (~sends[s].ran /\ sends'[s].ran) =>
         ~(aged /\ row.reported /\ row.st # "refused" /\ ~down /\ Lapsed)]_vars

\* HOLDS, and that is a finding: after the placer ends between the engine start
\* and the settlement no successor can settle, because settlement also compares
\* the lease generation (Watch = "cutAfterStart")
NeverSettledAfterCrashMidRun ==
  [][~("cutAfterStart" \in w /\ row.st # "done" /\ row'.st = "done")]_vars

\* violated: that line, in review, with a matching run's "ok" receipt lying there
NeverHeldWithReceiptAfterCrashMidRun ==
  ~("cutAfterStart" \in w /\ row.st = "refused" /\ Marked
      /\ \E s \in Launch : sends[s].rcpt = "ok" /\ sends[s].gid = row.grant)
=============================================================================
