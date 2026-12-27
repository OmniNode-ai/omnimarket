---------------------------- MODULE PlacerStart ------------------------------
(* Starting one assigned job from a queue line, once.

   NAMED ASSUMPTION (A-CAS), not discharged here: the mark and the settlement
   are each ONE atomic compare-and-set on the line's version, owner, lease
   generation and assignment digest. The queue's own model has to discharge it
   for the same identities and the same lease boundary (a generation changes only
   when a lease is taken; a lapsed lease nobody took still holds). Until then no
   placer code may be built from this model.

   Steps, each separate: read assignment, guarded mark, send, CLAIM, physical
   start, durable receipt, settle. The CLAIM precedes the start, which is the
   order of the lane start workflow (docs/formal/lane_start); the claim proves
   no start, so the placer never reads it.

   An assignment binds repository, commit, brief digest, ticket, arm, delivered
   criteria and host (all in the digest: content plus text revision, so an equal
   text with a new revision is a changed one), attempt and lease generation.

   What the placer may read: the line, and durable receipts. It never reads the
   process (the send table's st/started fields), so "never started", "still
   running" and "finished without a stored receipt" look the same to it.

   Bounds (MaxGen, MaxSend, MaxRev, MaxAtt, MaxReads) are model parameters, not
   operating limits. A lease lapses and a placer crashes only while gen < MaxGen:
   in the end one lease holds long enough.

   Each knob TRUE is the design; each mutation config sets one FALSE. *)
EXTENDS Integers, FiniteSets

CONSTANTS GenerationChecked,   \* settle/release compare the evidence's and writer's generation
          ObserverIsolated,    \* an observation writes only its copy
          MarkComparesAll,     \* the mark compares version, owner, generation and digest
          OneSendPerMark,      \* a lost answer is never answered by a second send
          ReceiptOnly,         \* only a durable receipt settles (never an exit code)
          ExclusionHeld,       \* no new attempt number releases an unresolved mark
          AbsenceUnresolved,   \* no receipt is read as unknown, never as "not started"
          MaxGen, MaxSend, MaxRev, MaxAtt, MaxReads,
          WorkerLosses,        \* requests may be lost and workers may die
          Edits,               \* the assignment may be edited
          Answers,             \* the send's volatile answer may arrive late or be lost
          Watch                \* the witness flag this run records ("none" for the design)

Placers == {"p1", "p2"}
NoOwner == "none"
SendIds == 1..MaxSend
Digests == [text : {"a", "b"}, rev : 1..MaxRev]
NoMark == [att |-> 0, gen |-> 0, dig |-> [text |-> "a", rev |-> 1]]
NoRead == [same |-> FALSE, gen |-> 0, dig |-> [text |-> "a", rev |-> 1]]
NoSend == [by |-> NoOwner, att |-> 0, gen |-> 0, dig |-> NoMark.dig,
           st |-> "none", rcpt |-> "none", ans |-> "none"]

VARIABLES line,    \* owner, lapsed, gen, dig, mark, att, reads, state
          pl,      \* placer -> [pc, gen, read] (lost when it crashes); read.same
                   \* is the version compare: no write of the line since the read
          sends,   \* send id -> NoSend or the start request and what became of it
          copy,    \* the observer's copied line
          crashes,
          g        \* ghost: which forbidden or witnessed thing has happened

vars == <<line, pl, sends, copy, crashes, g>>

Init ==
  /\ line = [owner |-> NoOwner, lapsed |-> FALSE, gen |-> 0,
             dig |-> [text |-> "a", rev |-> 1], mark |-> NoMark, att |-> 1,
             reads |-> 0, state |-> "open"]
  /\ pl = [p \in Placers |-> [pc |-> "idle", gen |-> 0, read |-> NoRead]]
  /\ sends = [s \in SendIds |-> NoSend]
  /\ copy = "none"
  /\ crashes = 0
  /\ g = {}

Broken == {"overUnresolved", "staleSettle", "noReceipt", "staleMark", "observerWrote"}
Flag(x) == g' = IF x \in Broken \/ x = Watch THEN g \cup {x} ELSE g
Started(s) == sends[s].st \in {"running", "ended", "dead"}
\* every write of the line makes every earlier read stale (the version)
Moved(f) == [q \in Placers |-> [f[q] EXCEPT !.read.same = FALSE]]
Touch == pl' = Moved(pl)
Sent(s) == sends[s].by # NoOwner
Marked == line.mark # NoMark

\* ---- the queue line ---------------------------------------------------------
Lease(p) ==   \* take a free or lapsed line; the generation only goes up
  /\ line.state # "done" /\ line.gen < MaxGen
  /\ line.owner = NoOwner \/ line.lapsed
  /\ line' = [line EXCEPT !.owner = p, !.lapsed = FALSE, !.gen = @ + 1]
  /\ pl' = Moved([pl EXCEPT ![p] = [pc |-> "leased", gen |-> line.gen + 1, read |-> NoRead]])
  /\ IF line.owner \notin {NoOwner, p} /\ pl[line.owner].pc \in {"marked", "sent"}
       THEN Flag("secondTaker") ELSE UNCHANGED g
  /\ UNCHANGED <<sends, copy, crashes>>

Lapse ==
  /\ line.owner # NoOwner /\ ~line.lapsed /\ line.gen < MaxGen
  /\ line' = [line EXCEPT !.lapsed = TRUE]
  /\ UNCHANGED <<pl, sends, copy, crashes, g>>

Edit ==   \* a changed text, or an equal text with a new revision
  /\ Edits /\ line.state # "done" /\ line.dig.rev < MaxRev
  /\ \E t \in {"a", "b"} :
       line' = [line EXCEPT !.dig = [text |-> t, rev |-> line.dig.rev + 1]]
  /\ Touch
  /\ UNCHANGED <<sends, copy, crashes, g>>

\* ---- the placer -------------------------------------------------------------
Read(p) ==
  /\ pl[p].pc = "leased"
  /\ pl' = [pl EXCEPT ![p].pc = "read",
              ![p].read = [same |-> TRUE, gen |-> pl[p].gen, dig |-> line.dig]]
  /\ UNCHANGED <<line, sends, copy, crashes, g>>

Mark(p) ==   \* guarded: one compare-and-set; a held mark is never overwritten
  /\ pl[p].pc = "read" /\ line.state = "open" /\ ~Marked
  /\ \E s \in SendIds : sends[s].by = NoOwner   \* the bound: a mark needs a send left
  /\ line.owner = p
  /\ MarkComparesAll =>
       /\ pl[p].read.same /\ line.gen = pl[p].read.gen
       /\ line.dig = pl[p].read.dig
  /\ line' = [line EXCEPT !.mark = [att |-> line.att, gen |-> pl[p].read.gen,
                                    dig |-> pl[p].read.dig],
                          !.reads = 0]
  /\ pl' = Moved([pl EXCEPT ![p].pc = "marked"])
  /\ IF pl[p].read.dig # line.dig \/ pl[p].read.gen # line.gen
       THEN Flag("staleMark") ELSE UNCHANGED g
  /\ UNCHANGED <<sends, copy, crashes>>

MarkRefused(p) ==   \* the assignment changed between the read and the mark
  /\ pl[p].pc = "read" /\ MarkComparesAll
  /\ line.owner = p /\ line.gen = pl[p].read.gen
  /\ line.dig # pl[p].read.dig
  /\ pl' = [pl EXCEPT ![p].pc = "leased"]
  /\ Flag("changedRefused")
  /\ UNCHANGED <<line, sends, copy, crashes>>

Unresolved(s) == Sent(s) /\ sends[s].rcpt = "none"

Request(p, s) ==
  /\ ~Sent(s) /\ \A t \in SendIds : t < s => Sent(t)
  /\ sends' = [sends EXCEPT ![s] =
                 [by |-> p, att |-> line.mark.att, gen |-> line.mark.gen,
                  dig |-> line.mark.dig, st |-> "inflight",
                  rcpt |-> "none", ans |-> "none"]]
  /\ IF \E t \in SendIds : Unresolved(t) THEN Flag("overUnresolved") ELSE UNCHANGED g

Send(p, s) ==
  /\ pl[p].pc = "marked" /\ Marked
  /\ Request(p, s)
  /\ pl' = [pl EXCEPT ![p].pc = "sent"]
  /\ UNCHANGED <<line, copy, crashes>>

SendAgain(p, s) ==   \* BROKEN: the answer did not come, so the same start is sent again
  /\ ~OneSendPerMark
  /\ pl[p].pc = "sent" /\ Marked
  /\ \E t \in SendIds : Sent(t) /\ sends[t].by = p /\ sends[t].ans = "lost"
  /\ Request(p, s)
  /\ UNCHANGED <<line, pl, copy, crashes>>

\* ---- settlement and reconciliation (by the holder of the current lease) ------
\* A placer between its own mark and its send does not reconcile: it sends next.
Holder(p) ==
  line.owner = p /\ pl[p].pc \notin {"idle", "marked"} /\ line.state # "done"

\* The receipt of send s answers for the mark held on the line.
Matches(p, s) ==
  /\ Sent(s) /\ sends[s].rcpt # "none" /\ Marked
  /\ sends[s].att = line.mark.att
  /\ sends[s].dig = line.mark.dig /\ line.dig = line.mark.dig
  /\ GenerationChecked => (sends[s].gen = line.mark.gen /\ pl[p].gen = line.gen)

Unmatched(p) == ~\E s \in SendIds : Matches(p, s)

\* What a result does to the line: ok settles; a failed run frees a counted new
\* attempt; a refusal (never started) frees the same attempt number, as the
\* queue's uncounted release does.
Apply(kind) ==
  CASE kind = "ok" -> line' = [line EXCEPT !.state = "done"]
    [] kind = "failed" /\ line.att < MaxAtt ->
         line' = [line EXCEPT !.state = "open", !.mark = NoMark, !.att = @ + 1,
                              !.reads = 0]
    [] kind = "failed" /\ line.att >= MaxAtt ->
         line' = [line EXCEPT !.state = "review"]
    [] kind = "refused" ->
         line' = [line EXCEPT !.state = "open", !.mark = NoMark, !.reads = 0]

Settle(p, s) ==
  /\ Holder(p) /\ Matches(p, s)
  /\ Apply(sends[s].rcpt) /\ line' # line
  /\ Touch
  /\ IF sends[s].gen # line.mark.gen \/ pl[p].gen # line.gen
       THEN Flag("staleSettle") ELSE UNCHANGED g
  /\ UNCHANGED <<sends, copy, crashes>>

ReadAbsent(p) ==   \* bounded reads of nothing, then unresolved: manual review
  /\ Holder(p) /\ Marked /\ line.state = "open" /\ Unmatched(p) /\ AbsenceUnresolved
  /\ IF line.reads < MaxReads
       THEN line' = [line EXCEPT !.reads = @ + 1]
       ELSE line' = [line EXCEPT !.state = "review"]
  /\ Touch
  /\ UNCHANGED <<sends, copy, crashes, g>>

AbsentAsNotStarted(p) ==   \* BROKEN: no receipt is read as "not started"
  /\ ~AbsenceUnresolved
  /\ Holder(p) /\ Marked /\ line.state = "open" /\ Unmatched(p)
  /\ Apply("refused")
  /\ Touch
  /\ UNCHANGED <<sends, copy, crashes, g>>

FreshAttempt(p) ==   \* BROKEN: a new attempt number lets the exclusion go
  /\ ~ExclusionHeld
  /\ Holder(p) /\ Marked /\ Unmatched(p) /\ line.att < MaxAtt
  /\ line' = [line EXCEPT !.mark = NoMark, !.att = @ + 1, !.reads = 0,
                          !.state = "open"]
  /\ Touch
  /\ UNCHANGED <<sends, copy, crashes, g>>

SettleOnExit(p, s) ==   \* BROKEN: the answer's exit code zero settles the line
  /\ ~ReceiptOnly
  /\ Holder(p) /\ Marked /\ Sent(s) /\ sends[s].ans = "got"
  /\ line' = [line EXCEPT !.state = "done"]
  /\ Touch
  /\ IF sends[s].rcpt # "ok" THEN Flag("noReceipt") ELSE UNCHANGED g
  /\ UNCHANGED <<sends, copy, crashes>>

Reconcile(p) ==   \* the holder goes on: it may take up any line it holds
  \/ \E s \in SendIds : Settle(p, s)
  \/ ReadAbsent(p)

Crash(p) ==   \* the placer dies and forgets; the line and its mark stay
  /\ pl[p].pc # "idle" /\ crashes < 1 /\ line.gen < MaxGen
  /\ pl' = Moved([pl EXCEPT ![p] = [pc |-> "idle", gen |-> 0, read |-> NoRead]])
  /\ line' = IF line.owner = p THEN [line EXCEPT !.lapsed = TRUE] ELSE line
  /\ crashes' = crashes + 1
  /\ UNCHANGED <<sends, copy, g>>

\* ---- the runner -------------------------------------------------------------
Claim(s) ==
  /\ Sent(s) /\ sends[s].st = "inflight"
  /\ sends' = [sends EXCEPT ![s].st = "claimed"]
  /\ UNCHANGED <<line, pl, copy, crashes, g>>

Refuse(s) ==   \* the start is refused before launch and a durable refusal stored
  /\ Sent(s) /\ sends[s].st = "claimed"
  /\ sends' = [sends EXCEPT ![s].st = "refused", ![s].rcpt = "refused"]
  /\ UNCHANGED <<line, pl, copy, crashes, g>>

Start(s) ==   \* the physical start
  /\ Sent(s) /\ sends[s].st = "claimed"
  /\ sends' = [sends EXCEPT ![s].st = "running"]
  /\ UNCHANGED <<line, pl, copy, crashes, g>>

Finish(s, k) ==   \* the run ends and its receipt is stored
  /\ Sent(s) /\ sends[s].st = "running"
  /\ sends' = [sends EXCEPT ![s].st = "ended", ![s].rcpt = k]
  /\ UNCHANGED <<line, pl, copy, crashes, g>>

Die(s) ==   \* request lost, or the worker dies: no receipt will ever exist
  /\ WorkerLosses /\ Sent(s) /\ sends[s].st \in {"inflight", "claimed", "running"}
  /\ sends' = [sends EXCEPT ![s].st = IF Started(s) THEN "dead" ELSE "dropped"]
  /\ IF Started(s) THEN Flag("diedAfterStart") ELSE UNCHANGED g
  /\ UNCHANGED <<line, pl, copy, crashes>>

\* ---- the answer to the send (volatile: it may be late or lost) ---------------
Answer(s) ==   \* "the start command exited zero", not "the job succeeded"
  /\ Answers /\ Sent(s) /\ sends[s].ans = "none" /\ Started(s)
  /\ sends' = [sends EXCEPT ![s].ans = "got"]
  /\ IF sends[s].gen < line.gen THEN Flag("lateAnswer") ELSE UNCHANGED g
  /\ UNCHANGED <<line, pl, copy, crashes>>

LoseAnswer(s) ==
  /\ Answers /\ Sent(s) /\ sends[s].ans = "none"
  /\ sends' = [sends EXCEPT ![s].ans = "lost"]
  /\ Flag("lostAnswer")
  /\ UNCHANGED <<line, pl, copy, crashes>>

\* ---- the observation --------------------------------------------------------
Observe ==
  /\ copy = "none" /\ copy' = "copied"
  /\ UNCHANGED <<line, pl, sends, crashes, g>>

ObserveSettle ==   \* the observation runs the placement and "settles" its copy
  /\ copy = "copied" /\ copy' = "settled"
  /\ IF ObserverIsolated \/ line.state = "done"
       THEN UNCHANGED <<line, g>>
       ELSE /\ line' = [line EXCEPT !.state = "done"]
            /\ Flag("observerWrote")
  /\ UNCHANGED <<pl, sends, crashes>>

Next ==
  \/ Lapse \/ Edit \/ Observe \/ ObserveSettle
  \/ \E p \in Placers :
       \/ Lease(p) \/ Read(p) \/ Mark(p) \/ MarkRefused(p) \/ Crash(p)
       \/ ReadAbsent(p) \/ AbsentAsNotStarted(p) \/ FreshAttempt(p)
       \/ \E s \in SendIds : Send(p, s) \/ SendAgain(p, s) \/ Settle(p, s)
                              \/ SettleOnExit(p, s)
  \/ \E s \in SendIds :
       Claim(s) \/ Refuse(s) \/ Start(s) \/ Die(s) \/ Answer(s) \/ LoseAnswer(s)
         \/ Finish(s, "ok") \/ Finish(s, "failed")

Spec == Init /\ [][Next]_vars

\* Assumption A-RECONCILE (reconciliation is fair, and a placer that lives and
\* holds its own mark does send).
FairReconcile ==
  \A p \in Placers : /\ SF_vars(Lease(p)) /\ SF_vars(Reconcile(p))
                     /\ \A s \in SendIds : WF_vars(Send(p, s))

\* Assumption A-EVIDENCE (authoritative evidence arrives in the end).
FairEvidence ==
  \A s \in SendIds : /\ WF_vars(Claim(s))
                     /\ WF_vars(Start(s) \/ Refuse(s))
                     /\ WF_vars(Finish(s, "ok") \/ Finish(s, "failed"))

LiveSpec == Spec /\ FairReconcile
EvidenceSpec == Spec /\ FairReconcile /\ FairEvidence

\* ---- properties -------------------------------------------------------------
TypeOK ==
  /\ line.owner \in Placers \cup {NoOwner}
  /\ line.state \in {"open", "review", "done"}
  /\ line.gen \in 0..MaxGen /\ line.att \in 1..MaxAtt /\ line.reads \in 0..MaxReads
  /\ line.dig \in Digests
  /\ \A p \in Placers : pl[p].pc \in {"idle", "leased", "read", "marked", "sent"}
  /\ \A s \in SendIds : Sent(s) => sends[s].rcpt \in {"none", "ok", "failed", "refused"}

AtMostOneStart ==   \* per assignment and attempt
  \A s, t \in SendIds :
    (Sent(s) /\ Sent(t) /\ Started(s) /\ Started(t)
       /\ sends[s].dig = sends[t].dig /\ sends[s].att = sends[t].att) => s = t
NoSendOverUnresolved == "overUnresolved" \notin g
NoStaleSettle == "staleSettle" \notin g
OnlyReceiptSettles ==
  /\ "noReceipt" \notin g
MarkedWhatWasRead == "staleMark" \notin g
ObservationTouchesNothing == "observerWrote" \notin g
UnresolvedStaysHeld ==   \* a send with no receipt keeps the line marked and not done
  (\E s \in SendIds : Unresolved(s)) => (Marked /\ line.state # "done")

\* progress, under the fairness assumptions of the spec that checks it
ReachesDoneOrReview ==
  Marked ~> (line.state \in {"done", "review"} \/ ~Marked)
EvidenceResolves ==
  \A s \in SendIds :
    (Sent(s) /\ Marked /\ line.mark.att = sends[s].att /\ line.mark.gen = sends[s].gen)
      ~> (line.state = "done" \/ ~Marked
           \/ (line.state = "review" /\ sends[s].rcpt = "failed" /\ line.att = MaxAtt))

\* ---- witnesses: each is violated exactly when the state is reachable --------
NeverSecondTaker == "secondTaker" \notin g
NeverLateAnswer == "lateAnswer" \notin g
NeverLostAnswer == "lostAnswer" \notin g
NeverChangedBetweenReadAndMark == "changedRefused" \notin g
NeverDiedAfterStart == "diedAfterStart" \notin g
NeverSettled == line.state # "done"
NeverSecondStartAfterRefusal ==
  ~(\E s, t \in SendIds : s # t /\ Sent(s) /\ Sent(t) /\ sends[s].rcpt = "refused"
       /\ Started(t))
InReview(st) ==
  line.state = "review" /\ \E s \in SendIds : Sent(s) /\ sends[s].st = st
NeverReviewNeverStarted == ~InReview("dropped")
NeverReviewStillRunning == ~InReview("running")
NeverReviewEndedNoReceipt == ~InReview("dead")
=============================================================================
