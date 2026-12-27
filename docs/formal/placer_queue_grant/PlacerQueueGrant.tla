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

   Knobs TRUE (SettleBy "identity") are the design; a fault changes one. *)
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
          dups, losts

vars == <<row, pl, sends, slot, down, crashes, g, aged, mom, fl, h, w, dups, losts>>

Init ==
  /\ row = [st |-> "released", holder |-> NoOwner, lapsedAt |-> 0, gen |-> 0,
            asg |-> Dig0, ep |-> 0, mark |-> NoMark, sno |-> 0, att |-> 1,
            grant |-> 0, reported |-> FALSE, since |-> 0]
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

\* A write that overwrites a lapsed expiry keeps the moment of the hold.
Stamp(r) ==
  IF r.grant # 0 /\ r.lapsedAt # 0 /\ (r.since = 0 \/ ~MomentKept)
    THEN r.lapsedAt ELSE r.since
\* a new grant, or none: the hold record starts again
Fresh == aged' = FALSE /\ fl' = 0

LapseRow(r) == [r EXCEPT !.lapsedAt = mom + 1]
BeforeTag(s) == IF s = 1 THEN "before1" ELSE "before2"
NoteLapse == fl' = IF row.grant # 0 /\ fl = 0 THEN mom + 1 ELSE fl

Keep4 == UNCHANGED <<dups, losts>>

\* ---- the queue ---------------------------------------------------------------
Lease(p) ==     \* lease()
  /\ row.st # "done" /\ row.st # "refused" /\ row.gen < MaxGen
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
  /\ UNCHANGED <<sends, slot, down, crashes, g, aged, mom, fl>> /\ Keep4

\* A lease of a line in review is taken by the code only after activate().

Lapse ==        \* time passes expires_at; no write
  /\ Lapses /\ row.holder # NoOwner /\ ~Lapsed /\ row.gen < MaxGen /\ mom < MaxMom
  /\ row' = LapseRow(row) /\ mom' = mom + 1 /\ NoteLapse
  /\ UNCHANGED <<pl, sends, slot, down, crashes, g, aged, h, w>> /\ Keep4

Renew(p) ==     \* renew(): tests state and holder, never the expiry
  /\ row.st = "leased" /\ row.holder = p /\ pl[p].pc # "idle" /\ pl[p].gen = row.gen
  /\ Lapsed
  /\ row' = [row EXCEPT !.lapsedAt = 0, !.since = Stamp(row)]
  /\ UNCHANGED <<pl, sends, slot, down, crashes, g, aged, mom, fl, h, w>> /\ Keep4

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
  /\ UNCHANGED <<sends, slot, down, g, aged, h>> /\ Keep4

Reassign ==     \* a new revision of the assignment, through the class
  /\ Edits /\ row.st # "done" /\ row.ep < MaxEdit /\ Decided
  /\ \E t \in {"a", "b"} :
       row' = [row EXCEPT !.ep = @ + 1, !.asg = [text |-> t, rev |-> @.rev + 1]]
  /\ UNCHANGED <<pl, sends, slot, down, crashes, g, aged, mom, fl, h, w>> /\ Keep4

MarkRow(a) ==
  [row EXCEPT !.sno = @ + 1, !.grant = 0, !.since = 0,
     !.mark = [on |-> TRUE, att |-> row.att, gen |-> row.gen, dig |-> a,
               num |-> row.sno + 1]]
CanMark(p) ==
  /\ row.st = "leased" /\ row.holder = p /\ pl[p].gen = row.gen
  /\ ~Marked /\ row.sno < MaxSend /\ \E s \in Launch : ~Sent(s)

Assign(p) ==    \* FAULT ONLY: the assignment is committed before the mark
  /\ ~AssignAndMarkOneWrite /\ pl[p].pc = "leased" /\ CanMark(p)
  /\ pl' = [pl EXCEPT ![p].pc = "assigned", ![p].asg = row.asg]
  /\ UNCHANGED <<row, sends, slot, down, crashes, g, aged, mom, fl, h, w>> /\ Keep4

Mark(p) ==      \* mark_started(), one write that assigns and marks
  /\ CanMark(p)
  /\ pl[p].pc \in IF AssignAndMarkOneWrite THEN {"leased", "sent"} ELSE {"assigned"}
  /\ row' = MarkRow(IF AssignAndMarkOneWrite THEN row.asg ELSE pl[p].asg)
  /\ pl' = [pl EXCEPT ![p].pc = "marked", ![p].asg = Dig0,
              ![p].own = [att |-> row'.mark.att, gen |-> row'.mark.gen,
                          dig |-> row'.mark.dig, num |-> row'.mark.num]]
  /\ Fresh
  /\ UNCHANGED <<sends, slot, down, crashes, g, mom, h, w>> /\ Keep4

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
  /\ UNCHANGED <<row, slot, down, crashes, g, aged, mom, fl, h, w>> /\ Keep4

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
  /\ UNCHANGED <<row, pl, slot, down, crashes, g, aged, mom, fl, h, w, losts>>

\* ---- the consume: the one new write of the launcher -------------------------
SameAssignment(s) ==
  /\ Open /\ Marked
  /\ row.holder = sends[s].by /\ row.gen = sends[s].gen
  /\ row.mark.num = sends[s].num /\ row.att = sends[s].att
  /\ row.asg = sends[s].dig
Unconsumed(s) ==
  IF IdentityBeforeSend THEN row.grant = 0 ELSE row.grant # sends[s].gid
CanGrant(s) ==
  Grants /\ row.st = "leased" /\ SameAssignment(s) /\ Unconsumed(s) /\ ~Lapsed

Consume(s) ==
  /\ Sent(s) /\ sends[s].st = "sent" /\ CanGrant(s)
  /\ IF GrantWritten
       THEN row' = [row EXCEPT !.grant = sends[s].gid, !.since = 0] /\ Fresh
       ELSE UNCHANGED <<row, aged, fl>>
  /\ sends' = [sends EXCEPT ![s].st = "granted", ![s].yes = TRUE]
  /\ g' = g \cup (IF \E t \in Launch : t # s /\ sends[t].yes /\ sends[t].gid = sends[s].gid
                    THEN {"secondAnswer"} ELSE {})
  /\ UNCHANGED <<pl, slot, down, crashes, mom, h, w>> /\ Keep4

Deny(s) ==
  /\ Sent(s) /\ sends[s].st = "sent" /\ ~CanGrant(s)
  /\ sends' = [sends EXCEPT ![s].st = "refused"]
  /\ Noted(IF sends[s].dig.rev < row.asg.rev /\ sends[s].dig.text = row.asg.text
             THEN {"staleEqualText"} ELSE {})
  /\ UNCHANGED <<row, pl, slot, down, crashes, g, aged, mom, fl, h>> /\ Keep4

\* ---- the launcher and the target ---------------------------------------------
Step(s, from, to) ==
  /\ Sent(s) /\ sends[s].st = from
  /\ sends' = [sends EXCEPT ![s].st = to]
  /\ UNCHANGED <<row, pl, slot, down, crashes, g, aged, mom, fl, h, w>> /\ Keep4

Reply(s) == Step(s, "granted", "replied")

ClaimRow(s) ==
  /\ Sent(s) /\ sends[s].st = "replied"
  /\ sends' = [sends EXCEPT ![s].st = "claimed", ![s].claim = "written"]
  /\ UNCHANGED <<row, pl, slot, down, crashes, g, aged, mom, fl, h, w>> /\ Keep4

TakeSlot(s) ==  \* the atomic create at the target
  /\ Sent(s) /\ sends[s].st = "claimed"
  /\ IF slot[sends[s].gid] = "free"
       THEN /\ slot' = [slot EXCEPT ![sends[s].gid] = "exec"]
            /\ sends' = [sends EXCEPT ![s].st = "slotted"]
       ELSE /\ sends' = [sends EXCEPT ![s].st = "refused"]
            /\ UNCHANGED slot
  /\ UNCHANGED <<row, pl, down, crashes, g, aged, mom, fl, h, w>> /\ Keep4

Accept(s) ==    \* "wrapper accepted": the wrapper's own process number
  \* In the design it is written down and changes nothing the model holds, so it
  \* is a stutter and has no step here. Crediting it as evidence is the fault.
  /\ ~WrapperIsNotEvidence
  /\ Sent(s) /\ sends[s].st = "slotted" /\ ~sends[s].evid
  /\ sends' = [sends EXCEPT ![s].evid = TRUE]
  /\ UNCHANGED <<row, pl, slot, down, crashes, g, aged, mom, fl, h, w, dups, losts>>

Exec(s) ==      \* the physical start
  /\ Sent(s) /\ sends[s].st = "slotted"
  /\ sends' = [sends EXCEPT ![s].st = "running", ![s].ran = TRUE]
  /\ g' = g \cup
       (IF ~(sends[s].yes /\ row.grant = sends[s].gid) THEN {"noGrant"} ELSE {})
       \cup (IF sends[s].old \/ sends[s].gen # row.gen \/ sends[s].ep # row.ep
               THEN {"staleExec"} ELSE {})
  /\ Noted((IF Lapsed /\ ~aged THEN {"lateAfterLapse"} ELSE {})
           \cup (IF aged /\ Lapsed THEN {"lateAfterAge"} ELSE {}))
  /\ UNCHANGED <<row, pl, slot, down, crashes, aged, mom, fl, h>> /\ Keep4

Seen(s) ==      \* "engine started": the only start evidence
  /\ Sent(s) /\ sends[s].st = "running" /\ ~sends[s].evid
  /\ sends' = [sends EXCEPT ![s].evid = TRUE]
  /\ UNCHANGED <<row, pl, slot, down, crashes, g, aged, mom, fl, h, w>> /\ Keep4

EndRow(s) == Sent(s) /\ sends[s].evid /\ Step(s, "running", "ended")

Receipt(s, k) ==
  /\ Sent(s) /\ sends[s].st = "ended"
  /\ sends' = [sends EXCEPT ![s].st = "done", ![s].rcpt = k]
  /\ UNCHANGED <<row, pl, slot, down, crashes, g, aged, mom, fl, h, w>> /\ Keep4

RefuseStart(s) ==
  /\ Sent(s) /\ sends[s].st = "claimed" /\ slot[sends[s].gid] = "free"
  /\ slot' = [slot EXCEPT ![sends[s].gid] = "revoked"]
  /\ sends' = [sends EXCEPT ![s].st = "refused", ![s].rcpt = "refused"]
  /\ UNCHANGED <<row, pl, down, crashes, g, aged, mom, fl, h, w>> /\ Keep4

\* Die and Crash add no behaviour to the safety rules: a killed launcher, a lost
\* message and a stopped placer are processes that take no further step, which
\* every behaviour already allows (a restarted placer is a stopped one that takes
\* the line again, its lapse is Lapse). The case Model leaves both out; the crash
\* stories are reached with them on.
Die(s) ==
  /\ Deaths /\ Sent(s) /\ Alive(s)
  /\ sends' = [sends EXCEPT ![s].st = "dead"]
  /\ UNCHANGED <<row, pl, slot, down, crashes, g, aged, mom, fl, h, w>> /\ Keep4

\* A lost confirmation of a start is a stutter as well: no guard and no rule of the
\* design reads it (the roads that would are never given an assigned job). A
\* lost answer of a queue WRITE is Crash after that write.

TargetDown ==
  /\ Outage /\ ~down /\ down' = TRUE
  /\ UNCHANGED <<row, pl, sends, slot, crashes, g, aged, mom, fl, h, w>> /\ Keep4

\* ---- revoke, pass, hand back, settle -----------------------------------------
Revoke(p) ==    \* a successor's side of the slot, before it takes over
  /\ Lapsed /\ row.st # "done" /\ row.grant # 0 /\ ~down
  /\ slot[row.grant] = "free"
  /\ slot' = [slot EXCEPT ![row.grant] = "revoked"]
  /\ UNCHANGED <<row, pl, sends, down, crashes, g, aged, mom, fl, h, w>> /\ Keep4

Age ==          \* the stored longest age is reached
  /\ row.grant # 0 /\ ~aged /\ aged' = TRUE
  /\ UNCHANGED <<row, pl, sends, slot, down, crashes, g, mom, fl, h, w>> /\ Keep4

TryNow == aged /\ row.grant # 0 /\ row.st # "done"
RepHeld ==
  /\ row.grant # 0 /\ row.st # "done" /\ ~Decided
  /\ row.since # 0 \/ Lapsed
  /\ FirstReportMade \/ row.since # 0
RepMoment == IF row.since # 0 THEN row.since ELSE row.lapsedAt

Report ==       \* a completed pass names the line; no other work may skip it
  /\ h' = h \cup (IF Due /\ ~RepHeld THEN {"missed"} ELSE {})
              \cup (IF Due /\ RepHeld /\ RepMoment # fl THEN {"moment"} ELSE {})
  /\ row' = [row EXCEPT
        !.since = Stamp(row),
        !.reported = @ \/ (row.st # "done" /\ Marked /\ Lapsed /\ ~Decided
                           /\ (down \/ (row.grant # 0 /\ slot[row.grant] # "free")))]
  /\ UNCHANGED <<pl, sends, slot, down, crashes, g, aged, mom, fl, w>> /\ Keep4

Pass ==         \* one completed pass that read the queue
  IF TryNow /\ ~down /\ AgeAsksSlot /\ slot[row.grant] = "free"
    THEN /\ IF AgeWaitsForSlot
              THEN slot' = [slot EXCEPT ![row.grant] = "revoked"]
                   /\ UNCHANGED <<row, sends, aged, fl>>
              ELSE /\ row' = [row EXCEPT !.mark = NoMark, !.grant = 0, !.since = 0]
                   /\ sends' = Old(sends) /\ Fresh /\ UNCHANGED slot
         /\ UNCHANGED <<pl, down, crashes, g, mom, h, w>> /\ Keep4
  ELSE IF TryNow /\ ~AgeAsksSlot /\ Lapsed /\ ~down /\ slot[row.grant] = "free"
    THEN \* FAULT: the row is marked revoked, the slot is not asked
         /\ row' = [row EXCEPT !.mark = NoMark, !.grant = 0, !.since = 0]
         /\ sends' = Old(sends) /\ Fresh
         /\ UNCHANGED <<pl, slot, down, crashes, g, mom, h, w>> /\ Keep4
  ELSE IF TryNow /\ ~AgeWaitsForSlot /\ (down \/ slot[row.grant] # "free")
    THEN \* FAULT: the line is freed although the slot gave no answer
         /\ row' = [row EXCEPT !.mark = NoMark, !.grant = 0, !.since = 0]
         /\ sends' = Old(sends) /\ Fresh
         /\ UNCHANGED <<pl, slot, down, crashes, g, mom, h, w>> /\ Keep4
  ELSE Report

UnreadPass ==   \* the queue could not be read; the design says exactly that
  /\ ~UnreadSaysSo /\ Due
  /\ h' = h \cup {"unreadAsEmpty"}
  /\ UNCHANGED <<row, pl, sends, slot, down, crashes, g, aged, mom, fl, w>> /\ Keep4

Holder(p) ==
  row.holder = p /\ row.st = "leased" /\ pl[p].pc \notin {"idle", "marked", "assigned"}

HandBack(p) ==  \* release() of a line with no mark
  /\ row.holder = p /\ row.st = "leased" /\ pl[p].pc # "idle" /\ pl[p].gen = row.gen
  /\ ~Marked /\ row.gen < MaxGen /\ (Lapsed \/ mom < MaxMom)
  /\ row' = IF Lapsed THEN [row EXCEPT !.st = "released"]
                      ELSE [LapseRow(row) EXCEPT !.st = "released"]
  /\ mom' = IF Lapsed THEN mom ELSE mom + 1
  /\ UNCHANGED <<pl, sends, slot, down, crashes, g, aged, fl, h, w>> /\ Keep4

Release(p) ==   \* the successor drops the older mark; the same attempt may go again
  /\ Holder(p) /\ Marked /\ Excluded
  /\ row.mark.gen < row.gen \/ row.mark.dig # row.asg
  /\ row' = [row EXCEPT !.mark = NoMark, !.grant = 0, !.since = 0]
  /\ sends' = Old(sends) /\ Fresh
  /\ UNCHANGED <<pl, slot, down, crashes, g, mom, h, w>> /\ Keep4

Reset ==        \* activate() of a reviewed line, only when its launch is excluded
  /\ row.st = "refused" /\ Marked /\ Excluded
  /\ row' = [row EXCEPT !.st = IF row.holder = NoOwner THEN "released" ELSE "leased",
                        !.mark = NoMark, !.grant = 0, !.since = 0]
  /\ sends' = Old(sends) /\ Fresh
  /\ UNCHANGED <<pl, slot, down, crashes, g, mom, h, w>> /\ Keep4

RoundWrite ==   \* FAULT ONLY: reopen()/clear_started()/activate() as written today
  /\ ~NoRoundWriter /\ Open /\ Marked
  /\ row' = [row EXCEPT !.st = "released", !.holder = NoOwner, !.lapsedAt = 0,
                        !.mark = NoMark, !.grant = 0, !.since = 0]
  /\ Fresh
  /\ UNCHANGED <<pl, sends, slot, down, crashes, g, mom, h, w>> /\ Keep4

\* The statement before this step, kept to show where the new one differs.
Exact(p, s) ==
  /\ sends[s].gid = row.grant /\ sends[s].num = row.mark.num
  /\ sends[s].att = row.mark.att /\ sends[s].dig = row.mark.dig
  /\ row.asg = row.mark.dig
  /\ sends[s].gen = row.mark.gen /\ pl[p].gen = row.gen /\ row.mark.gen = row.gen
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
         /\ row.st = "leased" \/ (~SettledOnceGuard /\ row.st = "done")
         /\ NeedsLiveLease => ~Lapsed
    ELSE \* FAULT: only the mark is compared; an older holder's write lands
         /\ pl[p].gen > 0 /\ pl[p].pc \in {"leased", "sent"} /\ row.st = "leased"

SettleFlags(p, k) ==
  (IF Lapsed \/ row.holder # p THEN {"unleased"} ELSE {})
  \cup (IF pl[p].gen # row.gen THEN {"superseded"} ELSE {})
  \cup (IF row.st # "leased" THEN {"secondSettle"} ELSE {})
  \cup (IF k = "foreign" THEN {"foreign"} ELSE {})

Settle(p, s) == \* complete()/refuse()/release() with the receipt matched in the write
  /\ Writer(p) /\ Matches(p, s)
  /\ ~LateReceiptsOnly \/ BeforeTag(s) \notin h
  /\ CASE sends[s].rcpt = "ok" ->
            /\ row' = [row EXCEPT !.st = "done"]
            /\ UNCHANGED <<sends, aged, fl>>
       [] sends[s].rcpt = "failed" /\ row.att < MaxAtt ->
            /\ row' = [row EXCEPT !.mark = NoMark, !.grant = 0, !.since = 0, !.att = @ + 1]
            /\ sends' = Old(sends) /\ Fresh
       [] sends[s].rcpt = "failed" /\ row.att >= MaxAtt ->
            /\ row' = [row EXCEPT !.st = "refused"]
            /\ UNCHANGED <<sends, aged, fl>>
       [] sends[s].rcpt = "refused" ->
            /\ row' = [row EXCEPT !.mark = NoMark, !.grant = 0, !.since = 0]
            /\ sends' = Old(sends) /\ Fresh
  /\ row' # row \/ ~SettledOnceGuard
  /\ g' = g \cup (IF ~NamesMark(s) THEN {"staleSettle"} ELSE {})
  /\ h' = h \cup SettleFlags(p, "own")
  /\ Noted((IF sends[s].rcpt = "ok" THEN {"clean"} ELSE {})
           \cup (IF ~Exact(p, s) THEN {"genSettle"} ELSE {}))
  /\ UNCHANGED <<pl, slot, down, crashes, mom>> /\ Keep4

\* ONE foreign receipt: the launch and send number of send s, another line's key.
\* It is taken as always lying there, which covers every moment of arrival.
ForeignSettle(p, s) ==
  /\ ~LineKeyCompared /\ Writer(p) /\ Sent(s) /\ NamesMark(s)
  /\ row' = [row EXCEPT !.st = "done"]
  /\ h' = h \cup SettleFlags(p, "foreign")
  /\ UNCHANGED <<pl, sends, slot, down, crashes, g, aged, mom, fl, w>> /\ Keep4

ReadAbsent(p) ==  \* refuse() when the bounded reads ran out: mark kept
  /\ ~Patient /\ Holder(p) /\ Marked
  /\ ~\E s \in Launch : Matches(p, s)
  /\ row' = [row EXCEPT !.st = "refused", !.reported = TRUE]
  /\ UNCHANGED <<pl, sends, slot, down, crashes, g, aged, mom, fl, h, w>> /\ Keep4

Next ==
  \/ Lapse \/ Reassign \/ Reset \/ Pass \/ UnreadPass \/ Age \/ TargetDown \/ RoundWrite
  \/ \E p \in Placers :
       \/ Lease(p) \/ Renew(p) \/ Crash(p) \/ Assign(p) \/ Mark(p) \/ Send(p)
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
             ELSE IF row.st = "refused" THEN "review" ELSE "open",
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

\* added step 4: a later holder settles the older generation's mark by its identity.
\* It needs the writer's live lease, the current mark and an unchanged row, and it
\* writes what the grant model's settlement writes for that kind of receipt.
SettleBySuccessor ==
  /\ row.mark.on /\ row.mark.gen # row.gen
  /\ row.st = "leased" /\ row.holder # NoOwner /\ row.lapsedAt = 0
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

Projection == A!Init /\ [][A!Next \/ RenewAfterLapse \/ RevokeLive \/ LateSend \/ SettleBySuccessor]_<<AbsLine, AbsPl, AbsSends, slot, down, crashes, g>>
ProjectionStrict == A!Spec

\* ---- rules -------------------------------------------------------------------
TypeOK ==
  /\ row.st \in {"released", "leased", "done", "refused"}
  /\ row.gen \in 0..MaxGen /\ row.att \in 1..MaxAtt /\ row.sno \in 0..MaxSend
  /\ row.asg \in Digests /\ row.grant \in 0..MaxLaunch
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
NoStaleSettleByGeneration == "genSettle" \notin w

\* ---- reached: each invariant is violated exactly when the story exists ---------
NeverClean == "clean" \notin w
NeverRace == "race" \notin w
NeverStaleEqualText == "staleEqualText" \notin w
NeverRevokedTakeover == "revokedTakeover" \notin w
NeverLateAfterLapse == "lateAfterLapse" \notin w
NeverLateAfterAge == "lateAfterAge" \notin w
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
