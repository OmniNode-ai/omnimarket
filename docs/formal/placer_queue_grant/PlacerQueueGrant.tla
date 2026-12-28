-------------------------- MODULE PlacerQueueGrant --------------------------
(* The queue, as it can write, keeping the promises of ../placer_grant.

   One row per line, written only by one compare-and-set on its version. A write
   that finds another version changes nothing, so each write below is one atomic
   step (a failed write is a stutter). Time is the exception: a lease lapses
   without a write, so the lapse is its own step, and a write that depends on the
   expiry must test it inside the statement.

   The projection onto PlacerGrant is checked as the property Projection. The
   grant model has no renewal after a lapse and no revocation while the lease is
   live; the two steps are added by name below and ProjectionStrict shows that
   they are not steps of the grant model. Every rule of the grant model is also
   checked directly on the mapped state, so the added steps are not trusted.

   Knobs TRUE (SettleBy "identity") are the design; a fault changes one.

   A finally failed line is held until a person's recorded exit, or until a newer
   accepted text opens it: that text waits beside the grant and the write that
   applies the old run's receipt again drops mark and grant and makes it the
   line's own. From then on the old text never starts again.

   An audited exit proves that a start of the attempt is over. A reopen of that
   line asks for the same work again, so it is a new attempt with a new number. *)
EXTENDS Integers, FiniteSets

CONSTANTS AssignAndMarkOneWrite, \* assignment and mark are one commit
          NoRoundWriter,         \* every writer of the row goes through the class
          GrantWritten,          \* the consume is stored in the row
          IdentityBeforeSend,    \* one identity per send
          SettleBy,              \* "identity" | "lane" | "older"
          AgeAsksSlot,           \* a revocation by age is the slot's create
          AgeWaitsForSlot,       \* the line is freed only on the slot's answer
          WrapperIsNotEvidence,  \* only the engine's message is start evidence
          FirstReportMade,       \* the first due report is not left out
          MomentKept,            \* the first moment of a hold is never set anew
          UnreadSaysSo,          \* a pass that cannot read says so
          Grants,                \* FALSE: a model that refuses every start
          NeedsLiveLease,        \* the settling placer holds a live lease
          CasOnGeneration,       \* the settle write compares the lease generation
          LineKeyCompared,       \* the receipt names the line's own key
          TakeoverHoldsMark,     \* a takeover keeps mark and grant
          SettledOnceGuard,      \* a settled line takes no second settlement
          LateReceiptsOnly,      \* FAULT: a holder ignores receipts older than its lease
          HeldAll,               \* point 1: every held line is named, decided or not
          SeenCarried,           \* point 1: a seen start is carried with its moment
          PassSplit,             \* scope: a pass reads first and reports later
          LapseAtReport,         \* the lapse is tested when the pass reports
          ReviewSettles,         \* point 2: the mark's receipt settles a review line
          ReviewKeepsMark,       \* point 2: "read and absent" keeps the mark
          PendingRevision,       \* point 3: a revision after the start waits beside
          OldReceiptEndsNothing, \* point 3: the old receipt never ends the pending one
          TextThroughRow,        \* point 4: the text is written only with the row
          Audit,                 \* scope, point 5: a person's audited exit
          AuditNeedsReading,     \* point 5: the exit needs the no-process reading
          AuditIsRecord,         \* point 5: the reading is the run's closing record
          AgeNeverAsks,          \* point 6a FAULT
          DiesOnLapse,           \* point 6b FAULT
          Verdicts,              \* scope, points 9, 11: a verdict from an old reading
          SkipCompare,           \* point 11 FAULT: the kind that skips the comparison
          ClaimCompletes,        \* point 9 FAULT: "none" | "read" | "name"
          MarkRefusesVerdict,    \* point 8: a standing mark refuses every such write
          Repairs,               \* scope, point 10: a text derived from another
          SourceCompared,        \* point 10: the source revision is compared
          Incoming,              \* scope, point 12: a rejected incoming text
          RejectedTouches,       \* point 12 FAULT: "none" | "state" | "lease"
          FinalStamped,          \* the last failed attempt stores moment and reason
          PassMovesMoment,       \* FAULT: a pass writes a newer moment over it
          SkipOpen,              \* FAULT: "none" | "release" | "reset" | "exit" | "retry"
          ConsumeNeedsLease,     \* the consume tests the lease's end inside the write
          NewTextOpensReview,    \* FAULT: a newer text opens a review line at once
          ExitRecorded,          \* the audited exit is kept on the row
          ReopenNumber,          \* "new" | FAULT: "same" | "from_review_only"
          ReopenTakesLiveRun,    \* FAULT: a reopen of a marked line, newly numbered
          MaxGen, MaxSend, MaxLaunch, MaxEdit, MaxAtt, MaxMom,
          Lapses, Crashes, Deaths, Edits, Dups, Lost, Outage, Patient,
          Watch

Placers == {"p1", "p2"}
NoOwner == "none"
Launch == 1..MaxLaunch
Digests == [text : {"a", "b"}, rev : 1..(MaxEdit + 1)]
Dig0 == [text |-> "a", rev |-> 1]
NoOwn == [att |-> 0, gen |-> 0, dig |-> Dig0, num |-> 0]
NoMark == [on |-> FALSE, att |-> 0, gen |-> 0, dig |-> Dig0, num |-> 0]
NoSend == [by |-> NoOwner, road |-> "none", att |-> 0, gen |-> 0, dig |-> Dig0,
           ep |-> 0, num |-> 0, gid |-> 0, st |-> "none", yes |-> FALSE,
           claim |-> "no", ran |-> FALSE, evid |-> FALSE, rcpt |-> "none",
           lost |-> FALSE, old |-> FALSE]

VARIABLES row,     \* workqueue:lease:<line>, the one document
          pl, sends, slot, down, crashes,
          g,       \* ghost of the grant model: forbidden things that happened
          aged,    \* the consumed authority is older than the stored longest age
          mom,     \* counts lapses: the "moment" of a lapse
          fl,      \* ghost: the moment the consumed grant was first held
          h,       \* ghost: what a report got wrong
          w,       \* ghost: witness flags, only the one named by Watch
          dups, losts,
          sat,       \* the moment the start of the consumed grant was seen, 0 unseen
          x          \* the stored text, the readings in hand and the audit record

\* x.audited counts the audited exits, so that each one is seen as such
vars == <<row, pl, sends, slot, down, crashes, g, aged, mom, fl, h, w, dups, losts, sat, x>>
NoPend == [text |-> "a", rev |-> 0]
NoRead == [rev |-> 0, sno |-> 0]
NoView == [on |-> FALSE, st |-> "none", holder |-> NoOwner, grant |-> 0, lapsed |-> FALSE]

Init ==
  /\ row = [st |-> "released", holder |-> NoOwner, lapsedAt |-> 0, gen |-> 0,
            asg |-> Dig0, ep |-> 0, mark |-> NoMark, sno |-> 0, att |-> 1,
            grant |-> 0, reported |-> FALSE, since |-> 0, why |-> "none",
            pend |-> NoPend, over |-> FALSE]
  /\ sat = 0
  /\ x = [txt |-> Dig0, drv |-> 0, vr |-> NoRead, pv |-> NoView, rej |-> FALSE,
          audited |-> 0, rd |-> 0]
  /\ pl = [p \in Placers |-> [pc |-> "idle", gen |-> 0, asg |-> Dig0, own |-> NoOwn]]
  /\ sends = [s \in Launch |-> NoSend]
  /\ slot = [i \in Launch |-> "free"]
  /\ down = FALSE /\ crashes = 0 /\ g = {} /\ aged = FALSE /\ mom = 0
  /\ fl = 0 /\ h = {} /\ w = {} /\ dups = 0 /\ losts = 0

Noted(S) == w' = w \cup (S \cap {Watch})
Sent(s) == sends[s].road # "none"
NextFree(s) == ~Sent(s) /\ \A t \in Launch : t < s => Sent(t)
Marked == row.mark.on
Open == row.st \in {"released", "leased"}
Lapsed == row.lapsedAt # 0
Alive(s) == sends[s].st \notin {"none", "dead", "refused", "done"}
Old(S) == [s \in Launch |-> IF Sent(s) THEN [S[s] EXCEPT !.old = TRUE] ELSE S[s]]

Evidence(gid) == \E s \in Launch : Sent(s) /\ sends[s].gid = gid /\ sends[s].evid
Decided ==
  IF row.grant = 0 THEN TRUE
  ELSE ~down /\ \/ slot[row.grant] = "revoked"
                \/ slot[row.grant] = "exec" /\ Evidence(row.grant)
Excluded == IF row.grant = 0 THEN TRUE ELSE ~down /\ slot[row.grant] = "revoked"

\* The duty of a report: a consumed grant, lapsed once, still undecided.
Due == row.grant # 0 /\ fl # 0 /\ ~Decided /\ row.st # "done"
\* held: a consumed grant, not done, and no live holder or in review
Held == row.grant # 0 /\ row.st # "done"
          /\ (row.st = "refused" \/ row.holder = NoOwner \/ Lapsed)
Latest == IF row.pend.rev # 0 THEN row.pend ELSE row.asg
MaxRev == MaxEdit + 1
Other(t) == IF t = "a" THEN "b" ELSE "a"
\* every write that drops the mark makes the waiting revision the line's own
Promote(r) ==
  IF r.pend.rev # 0
    THEN [r EXCEPT !.asg = r.pend, !.pend = NoPend, !.att = 1, !.ep = @ + 1,
                   !.over = FALSE]
    ELSE r
Cleared(r) == [r EXCEPT !.mark = NoMark, !.grant = 0, !.since = 0, !.why = "none"]
DropMark(r) == Promote(Cleared(r))
\* the three writes besides the settlement that drop a mark; the fault leaves the
\* waiting text closed
DropBy(way, r) == IF SkipOpen = way THEN Cleared(r) ELSE DropMark(r)
\* the first moment of a hold that begins with the review, not with a lapse
ReviewMoment == IF row.lapsedAt # 0 THEN row.lapsedAt ELSE mom + 1

\* A write that overwrites a lapsed expiry keeps the moment of the hold.
Stamp(r) ==
  IF r.grant # 0 /\ r.lapsedAt # 0 /\ (r.since = 0 \/ ~MomentKept)
    THEN r.lapsedAt ELSE r.since
\* a new grant, or none: the hold record starts again
Fresh == aged' = FALSE /\ fl' = 0 /\ sat' = 0

LapseRow(r) == [r EXCEPT !.lapsedAt = mom + 1]
BeforeTag(s) == IF s = 1 THEN "before1" ELSE "before2"
NoteLapse == fl' = IF row.grant # 0 /\ fl = 0 THEN mom + 1 ELSE fl

Keep4 == UNCHANGED <<dups, losts>>

\* a stored receipt that names the row's current mark
HasRcpt(s) == Sent(s) /\ sends[s].rcpt # "none"
\* The identity of the row's CURRENT mark: launch, send number, grant. The mark's
\* own generation is part of that identity; the lease generation is not.
NamesMark(s) ==
  /\ Marked /\ row.grant # 0 /\ sends[s].gid = row.grant
  /\ sends[s].num = row.mark.num /\ sends[s].att = row.mark.att
  /\ sends[s].dig = row.mark.dig /\ sends[s].gen = row.mark.gen
  /\ row.asg = row.mark.dig
\* the target's own consume record of that grant, as the receipt's kind needs it
TargetRecord(s) ==
  slot[sends[s].gid] = IF sends[s].rcpt = "refused" THEN "revoked" ELSE "exec"
OnMark(s) == HasRcpt(s) /\ NamesMark(s) /\ TargetRecord(s)

\* ---- the queue ---------------------------------------------------------------
Lease(p) ==     \* lease()
  /\ row.st \in {"released", "leased"} /\ row.gen < MaxGen
  /\ row.holder = NoOwner \/ Lapsed
  /\ Decided
  /\ row' = [row EXCEPT !.holder = p, !.st = "leased", !.lapsedAt = 0,
                        !.gen = @ + 1, !.since = Stamp(row),
                        !.mark = IF TakeoverHoldsMark THEN @ ELSE NoMark,
                        !.grant = IF TakeoverHoldsMark THEN @ ELSE 0]
  /\ h' = IF LateReceiptsOnly
            THEN (h \ {"before1", "before2"}) \cup
                 {BeforeTag(s) : s \in {t \in Launch : sends[t].rcpt # "none"}}
            ELSE h
  /\ pl' = [pl EXCEPT ![p] = [pc |-> "leased", gen |-> row.gen + 1, asg |-> Dig0, own |-> NoOwn]]
  /\ Noted((IF row.mark.on /\ row.grant # 0 /\ \E s \in Launch : sends[s].rcpt = "ok"
              THEN {"receiptFirst"} ELSE {})
           \cup (IF row.mark.on /\ row.grant # 0 /\ ~\E s \in Launch : sends[s].rcpt # "none"
                   THEN {"takeoverFirst"} ELSE {})
           \cup (IF \E i \in Launch : slot[i] = "revoked" THEN {"revokedTakeover"} ELSE {})
           \cup (IF \E q \in Placers : q # p /\ pl[q].pc \in {"marked", "sent"}
                   THEN {"race"} ELSE {}))
  /\ UNCHANGED <<sends, slot, down, crashes, g, aged, mom, fl, sat, x>> /\ Keep4

\* A line in review is leased only to apply a receipt of its own mark: the lease
\* sends nothing, and the settlement still compares the mark.
LeaseReview(p) ==
  /\ ReviewSettles /\ row.st = "refused" /\ Marked /\ row.gen < MaxGen
  /\ row.holder = NoOwner \/ Lapsed
  /\ \E s \in Launch : OnMark(s)
  /\ row' = [row EXCEPT !.holder = p, !.lapsedAt = 0, !.gen = @ + 1, !.since = Stamp(row)]
  /\ pl' = [pl EXCEPT ![p] = [pc |-> "leased", gen |-> row.gen + 1, asg |-> Dig0, own |-> NoOwn]]
  /\ UNCHANGED <<sends, slot, down, crashes, g, aged, mom, fl, h, w, sat, x>> /\ Keep4

Lapse ==        \* time passes expires_at; no write
  /\ Lapses /\ row.holder # NoOwner /\ ~Lapsed /\ row.gen < MaxGen /\ mom < MaxMom
  /\ row' = LapseRow(row) /\ mom' = mom + 1 /\ NoteLapse
  /\ UNCHANGED <<pl, sends, slot, down, crashes, g, aged, h, w, sat, x>> /\ Keep4

Renew(p) ==     \* renew(): tests state and holder, never the expiry
  /\ row.st = "leased" /\ row.holder = p /\ pl[p].pc # "idle" /\ pl[p].gen = row.gen
  /\ Lapsed
  /\ row' = [row EXCEPT !.lapsedAt = 0, !.since = Stamp(row)]
  /\ UNCHANGED <<pl, sends, slot, down, crashes, g, aged, mom, fl, h, w, sat, x>> /\ Keep4

Crash(p) ==     \* the placer process ends and forgets
  /\ Crashes /\ pl[p].pc # "idle" /\ crashes < 1 /\ row.gen < MaxGen
  /\ pl' = [pl EXCEPT ![p] = [pc |-> "idle", gen |-> 0, asg |-> Dig0, own |-> NoOwn]]
  /\ IF row.holder = p /\ ~Lapsed
       THEN row' = LapseRow(row) /\ mom' = mom + 1 /\ NoteLapse
       ELSE UNCHANGED <<row, mom, fl>>
  /\ crashes' = crashes + 1
  /\ Noted((IF pl[p].pc = "leased" /\ ~Marked THEN {"cutBeforeCommit"} ELSE {})
           \cup (IF Marked /\ row.grant = 0 THEN {"cutAfterCommit"} ELSE {})
           \cup (IF row.grant # 0 /\ ~\E s \in Launch : sends[s].ran
                   THEN {"cutAfterConsume"} ELSE {})
           \cup (IF \E s \in Launch : sends[s].ran THEN {"cutAfterStart"} ELSE {}))
  /\ UNCHANGED <<sends, slot, down, g, aged, h, sat, x>> /\ Keep4

\* the accepted text d becomes the latest one; a revision after the start waits
Accept1(d) ==
  IF PendingRevision /\ row.grant # 0
    THEN [row EXCEPT !.pend = d]
    ELSE [row EXCEPT !.ep = @ + 1, !.asg = d, !.pend = NoPend]

Reassign ==     \* a person's or main lane's own new text, through the row
  /\ Edits /\ row.st # "done" /\ Latest.rev < MaxRev
  /\ PendingRevision \/ Decided
  /\ \E t \in {"a", "b"} :
       LET d == [text |-> t, rev |-> Latest.rev + 1] IN
       /\ IF NewTextOpensReview /\ row.st = "refused" /\ row.grant # 0
            THEN \* FAULT: opened without the old run's receipt or its exclusion
                 /\ row' = DropMark([row EXCEPT !.pend = d, !.st = "released",
                                               !.holder = NoOwner, !.lapsedAt = 0])
                 /\ sends' = Old(sends) /\ Fresh
            ELSE /\ row' = Accept1(d)
                 /\ UNCHANGED <<sends, aged, fl, sat>>
       /\ x' = [x EXCEPT !.txt = d]
  /\ Noted(IF row.pend.rev # 0 THEN {"pendingReplaced"} ELSE {})
  /\ UNCHANGED <<pl, slot, down, crashes, g, mom, h>> /\ Keep4

RowlessEdit ==  \* FAULT ONLY: the text changes at its own key, the row does not
  /\ ~TextThroughRow /\ x.txt.rev < MaxRev
  /\ x' = [x EXCEPT !.txt = [text |-> Other(@.text), rev |-> @.rev + 1]]
  /\ UNCHANGED <<row, pl, sends, slot, down, crashes, g, aged, mom, fl, h, w, sat>> /\ Keep4

MarkRow(a) ==
  [row EXCEPT !.sno = @ + 1, !.grant = 0, !.since = 0, !.why = "none",
     !.mark = [on |-> TRUE, att |-> row.att, gen |-> row.gen, dig |-> a,
               num |-> row.sno + 1]]
CanMark(p) ==
  /\ row.st = "leased" /\ row.holder = p /\ pl[p].gen = row.gen
  /\ ~Marked /\ row.sno < MaxSend /\ \E s \in Launch : ~Sent(s)

Assign(p) ==    \* FAULT ONLY: the assignment is committed before the mark
  /\ ~AssignAndMarkOneWrite /\ pl[p].pc = "leased" /\ CanMark(p)
  /\ pl' = [pl EXCEPT ![p].pc = "assigned", ![p].asg = row.asg]
  /\ UNCHANGED <<row, sends, slot, down, crashes, g, aged, mom, fl, h, w, sat, x>> /\ Keep4

Mark(p) ==      \* mark_started(), one write that assigns and marks
  /\ CanMark(p)
  /\ pl[p].pc \in IF AssignAndMarkOneWrite THEN {"leased", "sent"} ELSE {"assigned"}
  /\ row' = MarkRow(IF AssignAndMarkOneWrite THEN row.asg ELSE pl[p].asg)
  /\ pl' = [pl EXCEPT ![p].pc = "marked", ![p].asg = Dig0,
              ![p].own = [att |-> row'.mark.att, gen |-> row'.mark.gen,
                          dig |-> row'.mark.dig, num |-> row'.mark.num]]
  /\ Fresh
  /\ UNCHANGED <<sends, slot, down, crashes, g, mom, h, w, x>> /\ Keep4

\* The request carries what THIS placer's mark wrote, never what the row holds now.
Send(p) ==      \* only the winner of the mark sends
  /\ pl[p].pc = "marked"
  /\ \E s \in Launch :
       /\ NextFree(s)
       /\ sends' = [sends EXCEPT ![s] =
            [NoSend EXCEPT !.by = p, !.road = "main", !.att = pl[p].own.att,
               !.gen = pl[p].own.gen, !.dig = pl[p].own.dig, !.ep = row.ep,
               !.num = pl[p].own.num, !.st = "sent",
               !.gid = IF IdentityBeforeSend THEN pl[p].own.num ELSE s,
               !.old = ~(Marked /\ row.mark.num = pl[p].own.num)]]
  /\ pl' = [pl EXCEPT ![p].pc = "sent", ![p].own = NoOwn]
  /\ UNCHANGED <<row, slot, down, crashes, g, aged, mom, fl, h, w, sat, x>> /\ Keep4

Duplicate(s) ==
  /\ Dups /\ dups < 1 /\ Sent(s) /\ sends[s].road = "main"
  /\ \E t \in Launch :
       /\ NextFree(t)
       /\ sends' = [sends EXCEPT ![t] =
            [NoSend EXCEPT !.by = sends[s].by, !.road = "main",
               !.att = sends[s].att, !.gen = sends[s].gen,
               !.dig = sends[s].dig, !.ep = sends[s].ep, !.num = sends[s].num,
               !.gid = IF IdentityBeforeSend THEN sends[s].num ELSE t,
               !.st = "sent", !.old = sends[s].old]]
  /\ dups' = dups + 1
  /\ UNCHANGED <<row, pl, slot, down, crashes, g, aged, mom, fl, h, w, losts, sat, x>>

\* ---- the consume: the one new write of the launcher -------------------------
SameAssignment(s) ==
  /\ Open /\ Marked
  /\ row.holder = sends[s].by /\ row.gen = sends[s].gen
  /\ row.mark.num = sends[s].num /\ row.att = sends[s].att
  /\ row.asg = sends[s].dig
Unconsumed(s) ==
  IF IdentityBeforeSend THEN row.grant = 0 ELSE row.grant # sends[s].gid
CanGrant(s) ==
  Grants /\ row.st = "leased" /\ SameAssignment(s) /\ Unconsumed(s)
  /\ (~Lapsed \/ ~ConsumeNeedsLease)

Consume(s) ==
  /\ Sent(s) /\ sends[s].st = "sent" /\ CanGrant(s)
  /\ IF GrantWritten
       THEN row' = [row EXCEPT !.grant = sends[s].gid, !.since = 0] /\ Fresh
       ELSE UNCHANGED <<row, aged, fl, sat>>
  /\ sends' = [sends EXCEPT ![s].st = "granted", ![s].yes = TRUE]
  /\ g' = g \cup (IF \E t \in Launch : t # s /\ sends[t].yes /\ sends[t].gid = sends[s].gid
                    THEN {"secondAnswer"} ELSE {})
  /\ UNCHANGED <<pl, slot, down, crashes, mom, h, w, x>> /\ Keep4

Deny(s) ==
  /\ Sent(s) /\ sends[s].st = "sent" /\ ~CanGrant(s)
  /\ sends' = [sends EXCEPT ![s].st = "refused"]
  /\ Noted(IF sends[s].dig.rev < row.asg.rev /\ sends[s].dig.text = row.asg.text
             THEN {"staleEqualText"} ELSE {})
  /\ UNCHANGED <<row, pl, slot, down, crashes, g, aged, mom, fl, h, sat, x>> /\ Keep4

\* ---- the launcher and the target ---------------------------------------------
Step(s, from, to) ==
  /\ Sent(s) /\ sends[s].st = from
  /\ sends' = [sends EXCEPT ![s].st = to]
  /\ UNCHANGED <<row, pl, slot, down, crashes, g, aged, mom, fl, h, w, sat, x>> /\ Keep4

Reply(s) == Step(s, "granted", "replied")

ClaimRow(s) ==
  /\ Sent(s) /\ sends[s].st = "replied"
  /\ sends' = [sends EXCEPT ![s].st = "claimed", ![s].claim = "written"]
  /\ UNCHANGED <<row, pl, slot, down, crashes, g, aged, mom, fl, h, w, sat, x>> /\ Keep4

TakeSlot(s) ==  \* the atomic create at the target
  /\ Sent(s) /\ sends[s].st = "claimed"
  /\ IF slot[sends[s].gid] = "free" /\ (~DiesOnLapse \/ ~Lapsed)
       THEN /\ slot' = [slot EXCEPT ![sends[s].gid] = "exec"]
            /\ sends' = [sends EXCEPT ![s].st = "slotted"]
       ELSE /\ sends' = [sends EXCEPT ![s].st = "refused"]
            /\ UNCHANGED slot
  /\ UNCHANGED <<row, pl, down, crashes, g, aged, mom, fl, h, w, sat, x>> /\ Keep4

Accept(s) ==    \* "wrapper accepted": the wrapper's own process number
  \* In the design it is written down and changes nothing the model holds, so it
  \* is a stutter and has no step here. Crediting it as evidence is the fault.
  /\ ~WrapperIsNotEvidence
  /\ Sent(s) /\ sends[s].st = "slotted" /\ ~sends[s].evid
  /\ sends' = [sends EXCEPT ![s].evid = TRUE]
  /\ UNCHANGED <<row, pl, slot, down, crashes, g, aged, mom, fl, h, w, dups, losts, sat, x>>

Exec(s) ==      \* the physical start
  /\ Sent(s) /\ sends[s].st = "slotted"
  /\ sends' = [sends EXCEPT ![s].st = "running", ![s].ran = TRUE]
  /\ g' = g \cup
       (IF ~(sends[s].yes /\ row.grant = sends[s].gid) THEN {"noGrant"} ELSE {})
       \cup (IF sends[s].old \/ sends[s].gen # row.gen \/ sends[s].ep # row.ep
               THEN {"staleExec"} ELSE {})
  /\ Noted((IF Lapsed /\ ~aged THEN {"lateAfterLapse"} ELSE {})
           \cup (IF aged /\ Lapsed THEN {"lateAfterAge"} ELSE {}))
  /\ UNCHANGED <<row, pl, slot, down, crashes, aged, mom, fl, h, sat, x>> /\ Keep4

Seen(s) ==      \* "engine started": the only start evidence
  /\ Sent(s) /\ sends[s].st = "running" /\ ~sends[s].evid
  /\ sends' = [sends EXCEPT ![s].evid = TRUE]
  /\ sat' = IF sends[s].gid = row.grant THEN mom + 1 ELSE sat
  /\ UNCHANGED <<row, pl, slot, down, crashes, g, aged, mom, fl, h, w, x>> /\ Keep4

EndRow(s) == Sent(s) /\ sends[s].evid /\ Step(s, "running", "ended")

Receipt(s, k) ==
  /\ Sent(s) /\ sends[s].st = "ended"
  /\ sends' = [sends EXCEPT ![s].st = "done", ![s].rcpt = k]
  /\ UNCHANGED <<row, pl, slot, down, crashes, g, aged, mom, fl, h, w, sat, x>> /\ Keep4

RefuseStart(s) ==
  /\ Sent(s) /\ sends[s].st = "claimed" /\ slot[sends[s].gid] = "free"
  /\ slot' = [slot EXCEPT ![sends[s].gid] = "revoked"]
  /\ sends' = [sends EXCEPT ![s].st = "refused", ![s].rcpt = "refused"]
  /\ UNCHANGED <<row, pl, down, crashes, g, aged, mom, fl, h, w, sat, x>> /\ Keep4

\* Die and Crash add no behaviour to the safety rules: a killed launcher, a lost
\* message and a stopped placer are processes that take no further step, which
\* every behaviour already allows (a restarted placer is a stopped one that takes
\* the line again, its lapse is Lapse). The case Model leaves both out; the crash
\* stories are reached with them on.
Die(s) ==
  /\ Deaths /\ Sent(s) /\ Alive(s)
  /\ sends' = [sends EXCEPT ![s].st = "dead"]
  /\ UNCHANGED <<row, pl, slot, down, crashes, g, aged, mom, fl, h, w, sat, x>> /\ Keep4

\* A lost confirmation of a start is a stutter as well: no guard and no rule of the
\* design reads it (the roads that would are never given an assigned job). A
\* lost answer of a queue WRITE is Crash after that write.

TargetDown ==
  /\ Outage /\ ~down /\ down' = TRUE
  /\ UNCHANGED <<row, pl, sends, slot, crashes, g, aged, mom, fl, h, w, sat, x>> /\ Keep4

\* ---- revoke, pass, hand back, settle -----------------------------------------
Revoke(p) ==    \* a successor's side of the slot, before it takes over
  /\ Lapsed /\ row.st # "done" /\ row.grant # 0 /\ ~down
  /\ slot[row.grant] = "free"
  /\ slot' = [slot EXCEPT ![row.grant] = "revoked"]
  /\ UNCHANGED <<row, pl, sends, down, crashes, g, aged, mom, fl, h, w, sat, x>> /\ Keep4

Age ==          \* the stored longest age is reached
  /\ row.grant # 0 /\ ~aged /\ aged' = TRUE
  /\ UNCHANGED <<row, pl, sends, slot, down, crashes, g, mom, fl, h, w, sat, x>> /\ Keep4

TryNow == aged /\ row.grant # 0 /\ row.st # "done"
RepHeld ==
  /\ \/ HeldAll /\ Held
     \/ /\ row.grant # 0 /\ row.st # "done" /\ ~Decided  \* also a renewed line
        /\ row.since # 0 \/ Lapsed
  /\ FirstReportMade \/ row.since # 0
RepMoment == IF row.since # 0 THEN row.since ELSE row.lapsedAt
\* what a completed pass that names "named" got wrong
PassFlags(named) ==
  (IF Due /\ ~named THEN {"missed"} ELSE {})
  \cup (IF Held /\ ~named THEN {"unnamed"} ELSE {})
  \cup (IF (Due \/ (Held /\ fl # 0)) /\ named /\ RepMoment # fl
          THEN {"moment"} ELSE {})
  \cup (IF named /\ ~down /\ row.grant # 0 /\ Evidence(row.grant)
            /\ ~(SeenCarried /\ sat # 0) THEN {"seenLost"} ELSE {})
PassRow ==
  [row EXCEPT
     !.since = IF PassMovesMoment /\ row.why = "attempts" /\ row.since = fl
                  THEN fl + 1 ELSE Stamp(row),
     !.reported = @ \/ (row.st # "done" /\ Marked /\ Lapsed /\ ~Decided
                        /\ (down \/ (row.grant # 0 /\ slot[row.grant] # "free")))]

Report ==       \* a completed pass in one step
  /\ ~PassSplit
  /\ h' = h \cup PassFlags(RepHeld)
  /\ row' = PassRow
  /\ UNCHANGED <<pl, sends, slot, down, crashes, g, aged, mom, fl, w, sat, x>> /\ Keep4

PassRead ==     \* the pass reads the line; anything may happen before it reports
  /\ PassSplit /\ ~x.pv.on
  /\ x' = [x EXCEPT !.pv = [on |-> TRUE, st |-> row.st, holder |-> row.holder,
                            grant |-> row.grant, lapsed |-> Lapsed]]
  /\ UNCHANGED <<row, pl, sends, slot, down, crashes, g, aged, mom, fl, h, w, sat>> /\ Keep4

\* A changed row (another version) makes the pass incomplete and it says so. A
\* lapse changes no version, so the expiry is tested when the pass reports.
SameVersion == x.pv.st = row.st /\ x.pv.holder = row.holder /\ x.pv.grant = row.grant
PassDone ==
  /\ PassSplit /\ x.pv.on
  /\ x' = [x EXCEPT !.pv = NoView]
  /\ IF SameVersion
       THEN LET seen == IF LapseAtReport THEN Lapsed ELSE x.pv.lapsed
                named == \/ row.grant # 0 /\ row.st # "done"
                            /\ (row.st = "refused" \/ row.holder = NoOwner \/ seen)
                         \/ row.grant # 0 /\ row.st # "done" /\ ~Decided /\ row.since # 0
            IN /\ h' = h \cup PassFlags(named)
               /\ row' = PassRow
               /\ Noted(IF named /\ Lapsed /\ ~x.pv.lapsed THEN {"lapseWhileReading"} ELSE {})
       ELSE UNCHANGED <<row, h, w>>
  /\ UNCHANGED <<pl, sends, slot, down, crashes, g, aged, mom, fl, sat>> /\ Keep4

\* an aged authority with a free slot and a reachable target, left as it is
LeftAged ==
  IF TryNow /\ ~down /\ slot[row.grant] = "free" THEN {"leftAged"} ELSE {}
PassFlags1 == IF PassSplit THEN {} ELSE PassFlags(RepHeld)

Pass ==         \* one completed pass that read the queue
  IF TryNow /\ ~down /\ AgeAsksSlot /\ ~AgeNeverAsks /\ slot[row.grant] = "free"
    THEN /\ IF AgeWaitsForSlot
              THEN slot' = [slot EXCEPT ![row.grant] = "revoked"]
                   /\ h' = h \cup PassFlags1
                   /\ UNCHANGED <<row, sends, aged, fl, sat>>
              ELSE /\ row' = DropMark(row)
                   /\ sends' = Old(sends) /\ Fresh /\ UNCHANGED <<slot, h>>
         /\ UNCHANGED <<pl, down, crashes, g, mom, w, x>> /\ Keep4
  ELSE IF TryNow /\ ~AgeAsksSlot /\ Lapsed /\ ~down /\ slot[row.grant] = "free"
    THEN \* FAULT: the row is marked revoked, the slot is not asked
         /\ row' = DropMark(row)
         /\ sends' = Old(sends) /\ Fresh
         /\ UNCHANGED <<pl, slot, down, crashes, g, mom, h, w, x>> /\ Keep4
  ELSE IF TryNow /\ ~AgeWaitsForSlot /\ (down \/ slot[row.grant] # "free")
    THEN \* FAULT: the line is freed although the slot gave no answer
         /\ row' = DropMark(row)
         /\ sends' = Old(sends) /\ Fresh
         /\ UNCHANGED <<pl, slot, down, crashes, g, mom, h, w, x>> /\ Keep4
  ELSE /\ ~PassSplit
       /\ h' = h \cup PassFlags(RepHeld) \cup LeftAged
       /\ row' = PassRow
       /\ UNCHANGED <<pl, sends, slot, down, crashes, g, aged, mom, fl, w, sat, x>> /\ Keep4

UnreadPass ==   \* the queue could not be read; the design says exactly that
  /\ ~UnreadSaysSo /\ (Due \/ Held)
  /\ h' = h \cup {"unreadAsEmpty"}
  /\ UNCHANGED <<row, pl, sends, slot, down, crashes, g, aged, mom, fl, w, sat, x>> /\ Keep4

Holder(p) ==
  row.holder = p /\ row.st = "leased" /\ pl[p].pc \notin {"idle", "marked", "assigned"}

HandBack(p) ==  \* release() of a line with no mark
  /\ row.holder = p /\ row.st = "leased" /\ pl[p].pc # "idle" /\ pl[p].gen = row.gen
  /\ ~Marked /\ row.gen < MaxGen /\ (Lapsed \/ mom < MaxMom)
  /\ row' = IF Lapsed THEN [row EXCEPT !.st = "released"]
                      ELSE [LapseRow(row) EXCEPT !.st = "released"]
  /\ mom' = IF Lapsed THEN mom ELSE mom + 1
  /\ UNCHANGED <<pl, sends, slot, down, crashes, g, aged, fl, h, w, sat, x>> /\ Keep4

Release(p) ==   \* the successor drops the older mark; the same attempt may go again
  /\ Holder(p) /\ Marked /\ Excluded
  /\ row.mark.gen < row.gen \/ row.mark.dig # row.asg \/ row.pend.rev # 0
  /\ row' = DropBy("release", row)
  /\ sends' = Old(sends) /\ Fresh
  /\ UNCHANGED <<pl, slot, down, crashes, g, mom, h, w, x>> /\ Keep4

Reset ==        \* activate() of a reviewed line, only when its launch is excluded
  /\ row.st = "refused" /\ Marked /\ Excluded
  /\ row' = DropBy("reset", [row EXCEPT !.st = IF row.holder = NoOwner THEN "released" ELSE "leased"])
  /\ sends' = Old(sends) /\ Fresh
  /\ UNCHANGED <<pl, slot, down, crashes, g, mom, h, w, x>> /\ Keep4

RoundWrite ==   \* FAULT ONLY: reopen()/clear_started()/activate() as written today
  /\ ~NoRoundWriter /\ Open /\ Marked
  /\ row' = [row EXCEPT !.st = "released", !.holder = NoOwner, !.lapsedAt = 0,
                        !.mark = NoMark, !.grant = 0, !.since = 0, !.why = "none"]
  /\ Fresh
  /\ UNCHANGED <<pl, sends, slot, down, crashes, g, mom, h, w, x>> /\ Keep4

\* ---- the audited exit: a person, one line at a time -------------------------
Proc(s) == Sent(s) /\ Alive(s) /\ sends[s].st # "sent" /\ sends[s].gid = row.grant
AuditRead ==    \* "no process of that run lives", read while the target answers
  /\ Audit /\ row.grant # 0 /\ x.rd = 0 /\ ~down
  /\ \A s \in Launch : ~Proc(s)
  /\ x' = [x EXCEPT !.rd = row.grant]
  /\ UNCHANGED <<row, pl, sends, slot, down, crashes, g, aged, mom, fl, h, w, sat>> /\ Keep4

AuditExit ==    \* writes who, when and the reading; drops the mark; stays in review
  /\ Audit /\ row.grant # 0 /\ row.st # "done" /\ slot[row.grant] = "exec"
  /\ x.rd = row.grant \/ ~AuditNeedsReading
  /\ row' = DropBy("exit", [row EXCEPT !.st = "refused", !.holder = NoOwner, !.lapsedAt = 0,
                                     !.over = ExitRecorded])
  /\ sends' = Old([s \in Launch |->
                 IF AuditIsRecord /\ Sent(s) /\ sends[s].gid = row.grant /\ sends[s].rcpt = "none"
                    THEN [sends[s] EXCEPT !.rcpt = "audit"] ELSE sends[s]])
  /\ Fresh
  /\ x' = [x EXCEPT !.audited = @ + 1, !.rd = 0]
  /\ UNCHANGED <<pl, slot, down, crashes, g, mom, h, w>> /\ Keep4

\* ---- a verdict made from an old reading ------------------------------------
Kinds == {"complete", "refuse", "withdraw", "replace", "reopen"}
VerdictRead ==  \* the writer keeps the accepted revision and send number it read
  /\ Verdicts /\ x.vr = NoRead
  /\ x' = [x EXCEPT !.vr = [rev |-> Latest.rev, sno |-> row.sno]]
  /\ UNCHANGED <<row, pl, sends, slot, down, crashes, g, aged, mom, fl, h, w, sat>> /\ Keep4

Exactly == x.vr.rev = Latest.rev /\ x.vr.sno = row.sno
Fits(k) ==
  CASE k \in {"complete", "refuse"} -> row.st \in {"released", "leased"}
    [] k = "withdraw" -> row.st \in {"released", "leased", "refused"}
    [] k = "replace" -> row.st \in {"released", "leased", "refused"} /\ x.vr.rev < MaxRev
    [] k = "reopen" -> (row.st \in {"done", "withdrawn", "refused"}
                        \/ (ReopenTakesLiveRun /\ Marked /\ row.grant # 0))
HasClaim == \E s \in Launch : Sent(s) /\ sends[s].claim = "written"
\* The design: compared in the same step, refused while a mark stands, and an
\* assigned line is never completed by anything but its own receipt.
Accepted(k) ==
  /\ Fits(k)
  /\ (MarkRefusesVerdict /\ ~(ReopenTakesLiveRun /\ k = "reopen")) => ~Marked
  /\ IF k = "complete"
       THEN \/ SkipCompare = k /\ ~Exactly
            \/ ClaimCompletes = "read" /\ Exactly /\ HasClaim
       ELSE Exactly \/ SkipCompare = k
\* the number of the attempt a reopen opens
NewNumber ==
  \/ ReopenTakesLiveRun /\ Marked
  \/ /\ row.over
     /\ \/ ReopenNumber = "new"
        \/ ReopenNumber = "from_review_only" /\ row.st = "refused"
Reopened ==
  [row EXCEPT !.st = "released", !.holder = NoOwner, !.lapsedAt = 0,
              !.asg = [@ EXCEPT !.rev = x.vr.rev],
              !.att = IF NewNumber THEN @ + 1 ELSE @,
              !.over = IF NewNumber THEN FALSE ELSE @]
Applied(k) ==
  CASE k = "complete" -> [row EXCEPT !.st = "done", !.holder = NoOwner, !.lapsedAt = 0]
    [] k = "refuse" -> [row EXCEPT !.st = "refused"]
    [] k = "withdraw" -> [row EXCEPT !.st = "withdrawn", !.holder = NoOwner, !.lapsedAt = 0]
    [] k = "replace" ->
         [row EXCEPT !.asg = [text |-> Other(Latest.text), rev |-> x.vr.rev + 1],
                     !.pend = NoPend, !.ep = @ + 1]
    [] k = "reopen" -> DropMark(Reopened)
VerdictWrite(k) ==
  /\ Verdicts /\ x.vr # NoRead
  /\ IF Accepted(k)
       THEN /\ row' = Applied(k)
            /\ x' = [x EXCEPT !.vr = NoRead,
                             !.txt = IF k \in {"replace", "reopen"}
                                       THEN (IF row'.pend.rev # 0 THEN row'.pend ELSE row'.asg)
                                       ELSE @]
            /\ IF k = "reopen" /\ Marked THEN sends' = Old(sends) /\ Fresh
                                          ELSE UNCHANGED <<sends, aged, fl, sat>>
       ELSE /\ x' = [x EXCEPT !.vr = NoRead]
            /\ UNCHANGED <<row, sends, aged, fl, sat>>
  /\ Noted(IF Fits(k) /\ ~Exactly /\ ~Accepted(k) THEN {"staleRefused"} ELSE {})
  /\ UNCHANGED <<pl, slot, down, crashes, g, mom, h>> /\ Keep4

ClaimByName ==  \* FAULT ONLY: today's lookup, a claim found by the lane's name
  /\ ClaimCompletes = "name" /\ Fits("complete") /\ ~Marked /\ HasClaim
  /\ row' = [row EXCEPT !.st = "done", !.holder = NoOwner, !.lapsedAt = 0]
  /\ UNCHANGED <<pl, sends, slot, down, crashes, g, aged, mom, fl, h, w, sat, x>> /\ Keep4

\* ---- a text derived from another -------------------------------------------
RepairRead ==
  /\ Repairs /\ x.drv = 0
  /\ x' = [x EXCEPT !.drv = Latest.rev]
  /\ UNCHANGED <<row, pl, sends, slot, down, crashes, g, aged, mom, fl, h, w, sat>> /\ Keep4

RepairWrite ==
  /\ Repairs /\ x.drv # 0 /\ row.st # "done" /\ Latest.rev < MaxRev
  /\ IF x.drv = Latest.rev \/ ~SourceCompared
       THEN LET d == [text |-> Other(Latest.text), rev |-> Latest.rev + 1] IN
            /\ row' = Accept1(d)
            /\ x' = [x EXCEPT !.drv = 0, !.txt = d]
            /\ h' = h \cup (IF x.drv # Latest.rev THEN {"staleRepair"} ELSE {})
            /\ UNCHANGED w
       ELSE /\ x' = [x EXCEPT !.drv = 0]
            /\ Noted({"repairRefused"})
            /\ UNCHANGED <<row, h>>
  /\ UNCHANGED <<pl, sends, slot, down, crashes, g, aged, mom, fl, sat>> /\ Keep4

\* ---- an incoming text that is rejected -------------------------------------
RejectIncoming ==  \* recorded under its own digest
  /\ Incoming /\ ~x.rej
  /\ x' = [x EXCEPT !.rej = TRUE]
  /\ IF RejectedTouches = "state" /\ ~Marked /\ Fits("refuse")
       THEN row' = [row EXCEPT !.st = "refused"]
       ELSE IF RejectedTouches = "lease" /\ row.holder # NoOwner /\ ~Marked
              THEN row' = [row EXCEPT !.holder = NoOwner]
              ELSE UNCHANGED row
  /\ UNCHANGED <<pl, sends, slot, down, crashes, g, aged, mom, fl, h, w, sat>> /\ Keep4

\* The statement before this step, kept to show where the new one differs.
Exact(p, s) ==
  /\ sends[s].gid = row.grant /\ sends[s].num = row.mark.num
  /\ sends[s].att = row.mark.att /\ sends[s].dig = row.mark.dig
  /\ row.asg = row.mark.dig
  /\ sends[s].gen = row.mark.gen /\ pl[p].gen = row.gen /\ row.mark.gen = row.gen
Matches(p, s) ==
  CASE SettleBy = "identity" -> OnMark(s)
    [] SettleBy = "older" \* FAULT: a receipt that names an older mark is taken too
         -> OnMark(s) \/ (HasRcpt(s) /\ Marked /\ sends[s].num < row.mark.num)
    [] SettleBy = "lane" -> HasRcpt(s) /\ Marked

\* who may write: the whole row is compared, lease generation and state included
Writer(p) ==
  IF CasOnGeneration
    THEN /\ row.holder = p /\ pl[p].gen = row.gen
         /\ pl[p].pc \notin {"idle", "marked", "assigned"}
         /\ \/ row.st = "leased"
            \/ ReviewSettles /\ row.st = "refused"
            \/ ~SettledOnceGuard /\ row.st = "done"
         /\ NeedsLiveLease => ~Lapsed
    ELSE \* FAULT: only the mark is compared; an older holder's write lands
         /\ pl[p].gen > 0 /\ pl[p].pc \in {"leased", "sent"} /\ row.st = "leased"

SettleFlags(p, k) ==
  (IF Lapsed \/ row.holder # p THEN {"unleased"} ELSE {})
  \cup (IF pl[p].gen # row.gen THEN {"superseded"} ELSE {})
  \cup (IF row.st = "done" THEN {"secondSettle"} ELSE {})
  \cup (IF k = "foreign" THEN {"foreign"} ELSE {})

OpensWaiting(s) == \* any receipt of the mark opens a waiting text, a retry included
  /\ row.pend.rev # 0 /\ OldReceiptEndsNothing
  /\ ~(SkipOpen = "retry" /\ sends[s].rcpt = "failed" /\ row.att < MaxAtt)

Settle(p, s) == \* complete()/refuse()/release() with the receipt matched in the write
  /\ Writer(p) /\ Matches(p, s)
  /\ ~LateReceiptsOnly \/ BeforeTag(s) \notin h
  /\ sends[s].rcpt \in {"ok", "failed", "refused"}
  /\ CASE OpensWaiting(s) ->
            \* history of the old revision; the waiting one becomes open
            /\ row' = DropMark([row EXCEPT !.st = "released", !.holder = NoOwner,
                                          !.lapsedAt = 0])
            /\ sends' = Old(sends) /\ Fresh
       [] ~OpensWaiting(s) /\ sends[s].rcpt = "ok" ->
            /\ row' = [row EXCEPT !.st = "done"]
            /\ UNCHANGED <<sends, aged, fl, sat>>
       [] ~OpensWaiting(s) /\ sends[s].rcpt = "failed" /\ row.att < MaxAtt ->
            /\ row' = [Cleared(row) EXCEPT !.att = @ + 1]
            /\ sends' = Old(sends) /\ Fresh
       [] ~OpensWaiting(s) /\ sends[s].rcpt = "failed" /\ row.att >= MaxAtt ->
            \* the grant is kept: released, a reset could start the attempt again
            \* the same write stores the first moment of the hold and its reason
            /\ row' = IF FinalStamped
                        THEN [row EXCEPT !.st = "refused",
                                !.since = IF row.grant # 0 /\ @ = 0 THEN ReviewMoment ELSE @,
                                !.why = IF @ = "none" THEN "attempts" ELSE @]
                        ELSE [row EXCEPT !.st = "refused"]
            /\ fl' = IF FinalStamped /\ row.grant # 0 /\ fl = 0 THEN ReviewMoment ELSE fl
            /\ UNCHANGED <<sends, aged, sat>>
       [] ~OpensWaiting(s) /\ sends[s].rcpt = "refused" ->
            /\ row' = Cleared(row)
            /\ sends' = Old(sends) /\ Fresh
  /\ row' # row \/ ~SettledOnceGuard
  /\ g' = g \cup (IF ~NamesMark(s) THEN {"staleSettle"} ELSE {})
  /\ h' = h \cup SettleFlags(p, "own")
  /\ Noted((IF sends[s].rcpt = "ok" THEN {"clean"} ELSE {})
           \cup (IF ~Exact(p, s) THEN {"genSettle"} ELSE {})
           \cup (IF row.st = "refused" THEN {"reviewSettled"} ELSE {})
           \cup (IF row.pend.rev # 0 THEN {"pendingOpened"} ELSE {})
           \cup (IF row.pend.rev # 0 /\ row.why = "attempts" THEN {"failedOpened"} ELSE {}))
  /\ UNCHANGED <<pl, slot, down, crashes, mom, x>> /\ Keep4

\* ONE foreign receipt: the launch and send number of send s, another line's key.
\* It is taken as always lying there, which covers every moment of arrival.
ForeignSettle(p, s) ==
  /\ ~LineKeyCompared /\ Writer(p) /\ Sent(s) /\ NamesMark(s)
  /\ row' = [row EXCEPT !.st = "done"]
  /\ h' = h \cup SettleFlags(p, "foreign")
  /\ UNCHANGED <<pl, sends, slot, down, crashes, g, aged, mom, fl, w, sat, x>> /\ Keep4

ReadAbsent(p) ==  \* refuse() when the bounded reads ran out: mark kept
  /\ ~Patient /\ Holder(p) /\ Marked
  /\ ~\E s \in Launch : Matches(p, s)
  /\ row' = LET r == [row EXCEPT !.st = "refused", !.reported = TRUE,
                              !.why = IF row.grant # 0 /\ @ = "none" THEN "absent" ELSE @,
                              !.since = IF row.grant # 0 /\ @ = 0 THEN ReviewMoment ELSE @]
            IN IF ReviewKeepsMark THEN r ELSE [r EXCEPT !.mark = NoMark]
  /\ fl' = IF row.grant # 0 /\ fl = 0 THEN ReviewMoment ELSE fl
  /\ UNCHANGED <<pl, sends, slot, down, crashes, g, aged, mom, h, w, sat, x>> /\ Keep4

Next ==
  \/ Lapse \/ Reassign \/ Reset \/ Pass \/ UnreadPass \/ Age \/ TargetDown \/ RoundWrite
  \/ PassRead \/ PassDone \/ RowlessEdit \/ AuditRead \/ AuditExit \/ VerdictRead
  \/ ClaimByName \/ RepairRead \/ RepairWrite \/ RejectIncoming
  \/ \E k \in Kinds : VerdictWrite(k)
  \/ \E p \in Placers :
       \/ Lease(p) \/ LeaseReview(p) \/ Renew(p) \/ Crash(p) \/ Assign(p) \/ Mark(p) \/ Send(p)
       \/ Revoke(p) \/ HandBack(p) \/ Release(p) \/ ReadAbsent(p)
       \/ \E s \in Launch : Settle(p, s) \/ ForeignSettle(p, s)
  \/ \E s \in Launch :
       \/ Duplicate(s) \/ Consume(s) \/ Deny(s) \/ Reply(s) \/ ClaimRow(s)
       \/ TakeSlot(s) \/ Accept(s) \/ Exec(s) \/ Seen(s)
       \/ EndRow(s) \/ Receipt(s, "ok") \/ Receipt(s, "failed")
       \/ RefuseStart(s) \/ Die(s)

Spec == Init /\ [][Next]_vars

\* ---- the projection -----------------------------------------------------------
AbsLine ==
  [owner |-> row.holder, lapsed |-> row.lapsedAt # 0, gen |-> row.gen,
   dig |-> row.asg, ep |-> row.ep, mark |-> row.mark, sno |-> row.sno,
   att |-> row.att,
   state |-> IF row.st = "done" THEN "done"
             ELSE IF row.st \in {"refused", "withdrawn"} THEN "review" ELSE "open",
   grant |-> row.grant, reported |-> row.reported]
AbsSends ==
  [s \in Launch |->
     [f \in DOMAIN NoSend |-> sends[s][f]]]
AbsPl ==
  [p \in Placers |->
     [pc |-> IF pl[p].pc = "assigned" THEN "leased" ELSE pl[p].pc, gen |-> pl[p].gen]]

A == INSTANCE PlacerGrant WITH
       line <- AbsLine, pl <- AbsPl, sends <- AbsSends,
       IdentityBeforeSend <- TRUE, GrantWritten <- TRUE, ExpiryAfterLock <- TRUE,
       RevisionGrows <- TRUE, OneAnswer <- TRUE, TakeoverNeedsDecided <- TRUE,
       TakeoverKeepsMark <- TRUE, SendNoGrows <- TRUE, HoldOnLostConfirm <- TRUE,
       NoLocalFallback <- TRUE, CloudNeedsGrant <- TRUE, Fence <- TRUE,
       Grants <- TRUE, SettleBy <- "identity", Lapses <- TRUE, Crashes <- TRUE,
       Deaths <- TRUE, Edits <- TRUE, Dups <- TRUE, Lost <- TRUE,
       Outage <- TRUE, Patient <- FALSE, Watch <- "none"

\* added step 1: the code's renew() makes a lapsed lease live again
RenewAfterLapse ==
  /\ row.lapsedAt # 0 /\ row'.lapsedAt = 0 /\ row'.gen = row.gen
  /\ AbsLine' = [AbsLine EXCEPT !.lapsed = FALSE]
  /\ UNCHANGED <<AbsPl, AbsSends, slot, down, crashes, g>>
\* added step 3: a placer paused between its mark and its send emits the older mark
LateSend ==
  /\ \E p \in Placers, s \in Launch :
       /\ pl[p].pc = "marked" /\ pl'[p].pc = "sent" /\ sends[s].road = "none"
       /\ sends'[s].road = "main" /\ sends'[s].old
       /\ ~(row.mark.on /\ row.mark.num = sends'[s].num)
       /\ \A t \in Launch \ {s} : sends'[t] = sends[t]
  /\ UNCHANGED <<AbsLine, slot, down, crashes, g>>
\* added step 2: a revocation by age while the lease is still live
RevokeLive ==
  /\ aged /\ row.grant # 0 /\ row.lapsedAt = 0 /\ ~down /\ slot[row.grant] = "free"
  /\ slot' = [slot EXCEPT ![row.grant] = "revoked"]
  /\ UNCHANGED <<AbsLine, AbsPl, AbsSends, down, crashes, g>>

\* added step 4: a later holder, or any holder of a review line, settles the mark by
\* its identity. It needs a live lease, the current mark and an unchanged row, and
\* writes what the grant model's settlement writes for that kind of receipt.
SettleOnMark ==
  /\ row.mark.on /\ (row.mark.gen # row.gen \/ row.st = "refused")
  /\ row.st \in {"leased", "refused"} /\ row.holder # NoOwner /\ row.lapsedAt = 0
  /\ \E p \in Placers, s \in Launch :
       /\ row.holder = p /\ pl[p].gen = row.gen /\ OnMark(s)
       /\ CASE sends[s].rcpt = "ok" ->
                 AbsLine' = [AbsLine EXCEPT !.state = "done"] /\ UNCHANGED AbsSends
            [] sends[s].rcpt = "failed" /\ row.att < MaxAtt ->
                 AbsLine' = [AbsLine EXCEPT !.mark = NoMark, !.grant = 0, !.att = @ + 1]
            [] sends[s].rcpt = "failed" /\ row.att >= MaxAtt ->
                 AbsLine' = [AbsLine EXCEPT !.state = "review"] /\ UNCHANGED AbsSends
            [] sends[s].rcpt = "refused" ->
                 AbsLine' = [AbsLine EXCEPT !.mark = NoMark, !.grant = 0]
  /\ UNCHANGED <<AbsPl, slot, down, crashes, g>>
\* added step 5: the lease a review line gets to apply its receipt
ReviewLease ==
  /\ row.st = "refused" /\ Marked /\ (\E s \in Launch : OnMark(s))
  /\ row'.gen = row.gen + 1
  /\ AbsLine' = [AbsLine EXCEPT !.owner = row'.holder, !.lapsed = FALSE, !.gen = @ + 1]
  /\ UNCHANGED <<AbsSends, slot, down, crashes, g>>
\* added step 6: the mark of an ended or excluded run is dropped and the waiting
\* revision becomes the line's own, in one write
Promoted ==
  /\ row.pend.rev # 0 /\ row'.pend.rev = 0 /\ row'.asg = row.pend
  /\ ~row'.mark.on /\ row'.grant = 0 /\ row'.st \in {"released", "leased"}
  /\ (\E s \in Launch : OnMark(s)) \/ Excluded
  /\ UNCHANGED <<AbsPl, slot, down, crashes, g>>

Projection == A!Init /\ [][A!Next \/ RenewAfterLapse \/ RevokeLive \/ LateSend \/ SettleOnMark
                         \/ ReviewLease \/ Promoted]_<<AbsLine, AbsPl, AbsSends, slot, down, crashes, g>>
ProjectionStrict == A!Spec

\* ---- rules -------------------------------------------------------------------
TypeOK ==
  /\ row.st \in {"released", "leased", "done", "refused", "withdrawn"}
  \* every number past MaxAtt was given by a reopen, after a start that was sent
  /\ row.gen \in 0..MaxGen /\ row.att \in 1..(MaxAtt + MaxSend) /\ row.sno \in 0..MaxSend
  /\ row.asg \in Digests /\ row.grant \in 0..MaxLaunch
  /\ row.pend = NoPend \/ row.pend \in Digests
  /\ row.over \in BOOLEAN
AtMostOneStart == A!AtMostOneStart
AtMostOneStartPerGrant == A!AtMostOneStartPerGrant
NoExecWithoutItsGrant == A!NoExecWithoutItsGrant
NoStaleExec == A!NoStaleExec
OneAnswerPerGrant == A!OneAnswerPerGrant
NoStaleSettle == A!NoStaleSettle
UnresolvedStaysHeld == A!UnresolvedStaysHeld
EveryPassReports == "missed" \notin h
FirstMomentKept == "moment" \notin h
UnreadIsNotEmpty == "unreadAsEmpty" \notin h
SendNumberOnlyGrows == [][row'.sno >= row.sno]_vars
NoForeignSettle == "foreign" \notin h
NoUnleasedSettle == "unleased" \notin h
NoSupersededWrite == "superseded" \notin h
SettledOnce == "secondSettle" \notin h
\* every open state: a live holder and a stored receipt of the current mark
SettleEnabled ==
  (row.st = "leased" /\ row.holder # NoOwner /\ ~Lapsed /\ \E s \in Launch : OnMark(s))
    => \E s \in Launch : ENABLED Settle(row.holder, s)
MarkKeptByTakeover ==
  [][row'.gen # row.gen => row'.mark = row.mark /\ row'.grant = row.grant]_vars

\* ---- the rules of this step ----
EveryHeldNamed == "unnamed" \notin h
StartSeenCarried == "seenLost" \notin h
AgedPassRevokes == "leftAged" \notin h
StaleRepairRefused == "staleRepair" \notin h
TextMatchesRow == x.txt = Latest
ValidAuthorityStarts ==
  \A s \in Launch :
    (Sent(s) /\ sends[s].st = "claimed" /\ slot[sends[s].gid] = "free")
      => ENABLED (TakeSlot(s) /\ slot' # slot)
\* a receipt of the mark can always be applied to a line in review
\* A final "failed" receipt is where a review line already is; it changes nothing.
Applies(s) == OnMark(s) /\ (sends[s].rcpt # "failed" \/ row.att < MaxAtt
                           \/ (row.pend.rev # 0 /\ OldReceiptEndsNothing))
ReviewReceiptSettles ==
  (row.st = "refused" /\ \E s \in Launch : Applies(s)) =>
    IF row.holder # NoOwner /\ ~Lapsed
      THEN pl[row.holder].gen # row.gen \/ pl[row.holder].pc \in {"idle", "marked", "assigned"}
             \/ \E s \in Launch : ENABLED Settle(row.holder, s)
      ELSE row.gen >= MaxGen \/ \E p \in Placers : ENABLED LeaseReview(p)
ReadAbsentKeepsMark ==
  [][(row.mark.on /\ row.st = "leased" /\ row'.st = "refused" /\ x'.audited = x.audited)
       => row'.mark = row.mark /\ row'.grant = row.grant]_vars
RunningKeepsItsRevision ==
  [][(row.grant # 0 /\ row'.grant = row.grant) => row'.asg = row.asg]_vars
PendingNotEndedByOldReceipt ==
  [][row.pend.rev # 0 => row'.st # "done"]_vars
ExitOnlyOnDeadRun ==
  [][x'.audited # x.audited => \A s \in Launch : ~Proc(s)]_vars
MarkedLineKeptByVerdict ==
  [][(x.vr # NoRead /\ x'.vr = NoRead /\ row.mark.on) => row' = row]_vars
RejectedTextTouchesNothing == [][x'.rej # x.rej => row' = row]_vars
NewestNow == IF row'.pend.rev # 0 THEN row'.pend ELSE row'.asg
OwnReceipt ==
  \E s \in Launch : /\ Sent(s) /\ sends[s].rcpt \in {"ok", "failed"}
                    /\ sends[s].dig = Latest /\ sends[s].num = row.mark.num
\* an accepted revision leaves only by its own receipt, a newer accepted one, or a
\* verdict made from exactly this revision and send number (a review that keeps the
\* mark ends nothing; the audited exit is the run's own closing record)
AcceptedRevisionNeverLost ==
  [][(\/ NewestNow.rev < Latest.rev
      \/ NewestNow.rev = Latest.rev /\ NewestNow # Latest
      \/ row'.st # row.st /\ row'.st \in {"done", "withdrawn"}
      \/ row.st \in {"released", "leased"} /\ row'.st = "refused")
     => \/ NewestNow.rev > Latest.rev
        \/ OwnReceipt
        \/ row.mark.on /\ row'.mark = row.mark /\ row'.st = "refused"
        \/ x'.audited # x.audited
        \/ x.vr # NoRead /\ x'.vr = NoRead /\ Exactly]_vars
\* after a run is settled the revision that waited is open and can start: a line is
\* done only by the receipt of the revision it holds
NewRevisionStaysStartable ==
  [][(row'.st = "done" /\ row.st # "done") =>
       \E s \in Launch : /\ Sent(s) /\ sends[s].rcpt = "ok" /\ sends[s].dig = row.asg
                         /\ sends[s].num = row.mark.num]_vars
NoStaleSettleByGeneration == "genSettle" \notin w

\* ---- the next attempt of the same work ----
\* that launch of the attempt can no longer start anything
NoStartLeft(s) ==
  \/ sends[s].st \in {"sent", "dead", "refused", "done"}
  \/ sends[s].st \in {"granted", "replied", "claimed"} /\ slot[sends[s].gid] = "revoked"
\* a line gets the next number of the same text only when the earlier one is over
NewAttemptOnlyAfterTheRun ==
  [][(row'.att > row.att /\ row'.asg = row.asg) =>
       \A s \in Launch :
         (Sent(s) /\ sends[s].dig = row.asg /\ sends[s].att = row.att) => NoStartLeft(s)]_vars
\* violated exactly when a later attempt of the same text starts after an earlier one
NeverReopenedStarts ==
  ~(\E s, t \in Launch : /\ Sent(s) /\ Sent(t) /\ sends[s].ran /\ sends[t].ran
                          /\ sends[s].dig = sends[t].dig /\ sends[s].att > sends[t].att)

\* ---- the three rules of the last reading ----
\* a line held after its last failed attempt has the first moment and the reason
HeldHasMoment ==
  (row.st = "refused" /\ row.grant # 0 /\ row.att >= MaxAtt
     /\ \E s \in Launch : OnMark(s) /\ sends[s].rcpt = "failed")
    => row.since # 0 /\ row.why # "none"
\* a newer text waits only beside a consumed grant: the write that drops the grant
\* opens it
PendingOnlyBesideAGrant == row.pend.rev # 0 => row.grant # 0
\* once a newer text is the line's own, no start of an older one is still possible
OpenedTextLeavesNoOldStart ==
  \A s \in Launch :
    (Sent(s) /\ sends[s].dig.rev < row.asg.rev) =>
      /\ sends[s].st # "slotted"
      /\ sends[s].st \in {"granted", "replied", "claimed"} => slot[sends[s].gid] # "free"
      /\ ~(sends[s].st = "sent" /\ CanGrant(s))

NeverFailedOpened == "failedOpened" \notin w
NeverNewStartsAfterFailed ==
  ~("failedOpened" \in w /\ \E s \in Launch : sends[s].ran /\ sends[s].dig = row.asg)

\* ---- reached: each invariant is violated exactly when the story exists ---------
NeverClean == "clean" \notin w
NeverRace == "race" \notin w
NeverStaleEqualText == "staleEqualText" \notin w
NeverRevokedTakeover == "revokedTakeover" \notin w
NeverLateAfterLapse == "lateAfterLapse" \notin w
NeverLateAfterAge == "lateAfterAge" \notin w
NeverReviewSettled == "reviewSettled" \notin w
NeverPendingOpened == "pendingOpened" \notin w
NeverPendingStarts == ~(row.asg.rev > 1 /\ \E s \in Launch : sends[s].ran /\ sends[s].dig = row.asg
                          /\ \E t \in Launch : sends[t].ran /\ sends[t].dig.rev < row.asg.rev)
NeverPendingReplaced == "pendingReplaced" \notin w
NeverAuditedExit == x.audited = 0
NeverStaleRefused == "staleRefused" \notin w
NeverRepairRefused == "repairRefused" \notin w
NeverTwoEdits == Latest.rev < 3
NeverRejected == ~(x.rej /\ row.st = "done")
NeverLapseWhileReading == "lapseWhileReading" \notin w
NeverUnresolvedHold == ~(row.reported /\ row.since # 0 /\ row.st # "done" /\ row.grant # 0)
NeverLateReceipt ==
  ~(row.st = "refused" /\ \E s \in Launch :
      Sent(s) /\ sends[s].rcpt = "ok" /\ sends[s].gen < row.gen)
NeverDoneAfterCutBeforeCommit == ~("cutBeforeCommit" \in w /\ row.st = "done")
NeverDoneAfterCutAfterCommit ==
  ~("cutAfterCommit" \in w /\ (row.st = "done" \/ row.st = "refused"))
NeverHeldAfterCutAfterConsume == ~("cutAfterConsume" \in w /\ row.since # 0)
NeverDoneAfterCutAfterStart == ~("cutAfterStart" \in w /\ row.st = "done")
NeverSettledReceiptThenTakeover ==
  ~("receiptFirst" \in w /\ row.st = "done" /\ row.mark.gen < row.gen)
NeverSettledTakeoverThenReceipt ==
  ~("takeoverFirst" \in w /\ row.st = "done" /\ row.mark.gen < row.gen)
\* the assignment moved on after the start: the old launch's receipt is not taken
NeverHeldReassignedWithReceipt ==
  ~(row.st = "leased" /\ ~Lapsed /\ Marked /\ row.asg # row.mark.dig
      /\ \E s \in Launch : sends[s].rcpt = "ok" /\ sends[s].gid = row.grant)
=============================================================================
