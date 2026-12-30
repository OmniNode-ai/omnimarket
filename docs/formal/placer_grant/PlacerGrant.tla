----------------------------- MODULE PlacerGrant -----------------------------
(* A paused launcher can never start the same job a second time.

   Extends the finished model ../placer_start/PlacerStart.tla. Its rule
   AtMostOneStart is kept word for word; `sends` is now one record per LAUNCHER
   PROCESS (so a duplicated delivery or a fall back run is a second record and
   counts), and Started(s) means that process executed the engine.

   THE WAY CHOSEN against the paused launcher: a START GRANT owned by the queue,
   a fence at the target, and a rule on transitions.
   - The mark, the revision, the send number and the consumed grant live in ONE
     document. A grant is consumed by one compare-and-set on it.
   - The target holds one slot per grant. Taking the slot (the launcher) and
     revoking it (a successor) are the same atomic create: the first one wins.
   - While a consumed grant is undecided (slot free, or taken with no evidence of
     a start) no takeover, release, reset or new revision commits. A successor
     revokes first. If the target cannot be reached or the slot is taken with no
     evidence, the line is held and reported.

   NAMED ASSUMPTIONS, not discharged here (see README.txt):
   A-CAS      one atomic compare-and-set on the one document; generation and
              send number never go down by another writer; expiry is read inside
              that same critical section. The queue's own model must show it.
   A-FENCE    the target's slot create is atomic and durable, every engine start
              of an assigned job passes it, and the start evidence is written only
              after the engine process exists.
   A-DELIVERY a start request is not invented. It MAY be delayed, lost or
              delivered more than once. Nothing about "once" is assumed.
   A-PATIENCE (progress only) an undisturbed launch ends before the bounded
              reads run out.
   A-FAIR     (progress only) each enabled step of an undisturbed or held line is
              eventually taken.

   Bounds are model parameters, not operating limits. Each knob TRUE (SettleBy =
   "identity") is the design; each mutation config changes one. *)
EXTENDS Integers, FiniteSets

CONSTANTS IdentityBeforeSend, \* one identity per send; one consumed grant per mark
          GrantWritten,       \* a positive answer is written in the document
          ExpiryAfterLock,    \* expiry is read inside the compare-and-set
          RevisionGrows,      \* an equal text also grows the revision
          OneAnswer,          \* a consumed grant is never answered yes again
          TakeoverNeedsDecided, \* no takeover over an undecided consumed grant
          TakeoverKeepsMark,  \* a takeover keeps the unresolved mark
          SendNoGrows,        \* reset keeps the send number
          HoldOnLostConfirm,  \* no inline run after a lost confirmation
          NoLocalFallback,    \* no local run after a lost acknowledgment
          CloudNeedsGrant,    \* the cloud road is not given an assigned job
          Fence,              \* the slot is one atomic create, not a last read
          Grants,             \* FALSE: a version that refuses everything
          SettleBy,           \* "identity" | "lane" | "time" | "only"
          MaxGen, MaxSend, MaxLaunch, MaxEdit, MaxAtt,
          Lapses, Crashes, Deaths, Edits, Dups, Lost, Outage, Patient,
          Watch

Placers == {"p1", "p2"}
NoOwner == "none"
Launch == 1..MaxLaunch
Digests == [text : {"a", "b"}, rev : 1..(MaxEdit + 1)]
Dig0 == [text |-> "a", rev |-> 1]
NoMark == [on |-> FALSE, att |-> 0, gen |-> 0, dig |-> Dig0, num |-> 0]
NoSend == [by |-> NoOwner, road |-> "none", att |-> 0, gen |-> 0, dig |-> Dig0,
           ep |-> 0, num |-> 0, gid |-> 0, st |-> "none", yes |-> FALSE,
           claim |-> "no", ran |-> FALSE, evid |-> FALSE, rcpt |-> "none",
           lost |-> FALSE, old |-> FALSE]

VARIABLES line,    \* the queue's one document, plus ghost ep (true edit count)
          pl,      \* placer -> [pc, gen]; lost when it crashes
          sends,   \* launcher processes
          slot,    \* target: grant id -> "free" | "exec" | "revoked"
          down,    \* the target cannot be reached by the placers
          crashes,
          g        \* ghost: which forbidden or witnessed thing has happened

vars == <<line, pl, sends, slot, down, crashes, g>>

Init ==
  /\ line = [owner |-> NoOwner, lapsed |-> FALSE, gen |-> 0, dig |-> Dig0,
             ep |-> 0, mark |-> NoMark, sno |-> 0, att |-> 1,
             state |-> "open", grant |-> 0, reported |-> FALSE]
  /\ pl = [p \in Placers |-> [pc |-> "idle", gen |-> 0]]
  /\ sends = [s \in Launch |-> NoSend]
  /\ slot = [i \in Launch |-> "free"]
  /\ down = FALSE
  /\ crashes = 0
  /\ g = {}

Broken == {"noGrant", "staleExec", "lateGrant", "secondAnswer", "staleSettle",
           "numDown"}
Flags(S) == g' = g \cup {x \in S : x \in Broken \/ x = Watch}
Flag(x) == Flags({x})

Sent(s) == sends[s].road # "none"
Started(s) == sends[s].ran
NextFree(s) == ~Sent(s) /\ \A t \in Launch : t < s => Sent(t)
Marked == line.mark.on
Alive(s) == sends[s].st \notin {"none", "dead", "refused", "done"}
Old(S) == [s \in Launch |-> IF Sent(s) THEN [S[s] EXCEPT !.old = TRUE] ELSE S[s]]

\* ---- is the consumed grant decided? -----------------------------------------
Evidence(gid) == \E s \in Launch : Sent(s) /\ sends[s].gid = gid /\ sends[s].evid
\* Decided: nothing was consumed; or the slot is revoked (it can never start); or
\* it is taken AND the engine is seen (nothing of it can still start).
Decided ==
  IF line.grant = 0 THEN TRUE
  ELSE /\ ~down
       /\ \/ slot[line.grant] = "revoked"
          \/ slot[line.grant] = "exec" /\ Evidence(line.grant)
Excluded ==
  IF line.grant = 0 THEN TRUE ELSE ~down /\ slot[line.grant] = "revoked"

\* ---- the queue line and the placers ------------------------------------------
Lease(p) ==
  /\ line.state # "done" /\ line.gen < MaxGen
  /\ line.owner = NoOwner \/ line.lapsed
  /\ TakeoverNeedsDecided => Decided
  /\ line' = [line EXCEPT !.owner = p, !.lapsed = FALSE, !.gen = @ + 1,
               !.mark = IF TakeoverKeepsMark THEN @ ELSE NoMark,
               !.grant = IF TakeoverKeepsMark THEN @ ELSE 0]
  /\ pl' = [pl EXCEPT ![p] = [pc |-> "leased", gen |-> line.gen + 1]]
  /\ UNCHANGED <<sends, slot, down, crashes, g>>

Lapse ==
  /\ Lapses /\ line.owner # NoOwner /\ ~line.lapsed /\ line.gen < MaxGen
  /\ line' = [line EXCEPT !.lapsed = TRUE]
  /\ UNCHANGED <<pl, sends, slot, down, crashes, g>>

Crash(p) ==   \* the placer is restarted: it forgets; the document stays
  /\ Crashes /\ pl[p].pc # "idle" /\ crashes < 1 /\ line.gen < MaxGen
  /\ pl' = [pl EXCEPT ![p] = [pc |-> "idle", gen |-> 0]]
  /\ line' = IF line.owner = p THEN [line EXCEPT !.lapsed = TRUE] ELSE line
  /\ crashes' = crashes + 1
  /\ UNCHANGED <<sends, slot, down, g>>

Edit ==   \* a new text, or the same text standing there under a new version
  /\ Edits /\ line.state # "done" /\ line.ep < MaxEdit
  /\ Decided
  /\ \E t \in {"a", "b"} :
       line' = [line EXCEPT !.ep = @ + 1,
                 !.dig = [text |-> t,
                          rev |-> IF RevisionGrows \/ t # line.dig.text
                                    THEN line.dig.rev + 1 ELSE line.dig.rev]]
  /\ UNCHANGED <<pl, sends, slot, down, crashes, g>>

Mark(p) ==   \* one compare-and-set; a held mark is never overwritten
  /\ pl[p].pc \in {"leased", "sent"} /\ line.owner = p /\ pl[p].gen = line.gen
  /\ line.state = "open" /\ ~Marked /\ line.sno < MaxSend
  /\ \E s \in Launch : ~Sent(s)
  /\ line' = [line EXCEPT !.sno = @ + 1, !.grant = 0,
               !.mark = [on |-> TRUE, att |-> line.att, gen |-> line.gen,
                         dig |-> line.dig, num |-> line.sno + 1]]
  /\ pl' = [pl EXCEPT ![p].pc = "marked"]
  /\ UNCHANGED <<sends, slot, down, crashes, g>>

Request(s, p, road, st) ==   \* a new launcher process for the marked send
  [NoSend EXCEPT !.by = p, !.road = road, !.att = line.mark.att,
     !.gen = line.mark.gen, !.dig = line.mark.dig, !.ep = line.ep,
     !.num = line.mark.num,
     !.gid = IF IdentityBeforeSend THEN line.mark.num ELSE s, !.st = st]

Send(p) ==
  /\ pl[p].pc = "marked" /\ Marked
  /\ \E s \in Launch :
       /\ NextFree(s)
       /\ sends' = [sends EXCEPT ![s] = Request(s, p, "main", "sent")]
  /\ pl' = [pl EXCEPT ![p].pc = "sent"]
  /\ UNCHANGED <<line, slot, down, crashes, g>>

Duplicate(s) ==   \* the same request reaches a second launcher process
  /\ Dups /\ Sent(s) /\ sends[s].road = "main"
  /\ ~\E u, v \in Launch : u # v /\ Sent(u) /\ Sent(v) /\ sends[u].num = sends[v].num
  /\ \E t \in Launch :
       /\ NextFree(t)
       /\ sends' = [sends EXCEPT ![t] =
            [NoSend EXCEPT !.by = sends[s].by, !.road = "main",
               !.att = sends[s].att, !.gen = sends[s].gen,
               !.dig = sends[s].dig, !.ep = sends[s].ep, !.num = sends[s].num,
               !.gid = IF IdentityBeforeSend THEN sends[s].num ELSE t,
               !.st = "sent", !.old = sends[s].old]]
  /\ UNCHANGED <<line, pl, slot, down, crashes, g>>

\* ---- the grant ---------------------------------------------------------------
SameAssignment(s) ==
  /\ line.state = "open" /\ Marked
  /\ line.owner = sends[s].by /\ line.gen = sends[s].gen
  /\ line.mark.num = sends[s].num /\ line.att = sends[s].att
  /\ line.dig = sends[s].dig
Unconsumed(s) ==
  IF IdentityBeforeSend THEN line.grant = 0 ELSE line.grant # sends[s].gid

ReadExpiry(s) ==   \* BROKEN: the expiry is read before the lock is taken
  /\ ~ExpiryAfterLock /\ Sent(s) /\ sends[s].st = "sent" /\ ~line.lapsed
  /\ sends' = [sends EXCEPT ![s].st = "expread"]
  /\ UNCHANGED <<line, pl, slot, down, crashes, g>>

Asking(s) == sends[s].st = IF ExpiryAfterLock THEN "sent" ELSE "expread"

CanGrant(s) ==
  /\ Grants /\ SameAssignment(s) /\ Unconsumed(s)
  /\ ExpiryAfterLock => ~line.lapsed

Consume(s) ==   \* ask and consume: one compare-and-set on the one document
  /\ Sent(s) /\ Asking(s) /\ CanGrant(s)
  /\ line' = IF GrantWritten THEN [line EXCEPT !.grant = sends[s].gid] ELSE line
  /\ sends' = [sends EXCEPT ![s].st = "granted", ![s].yes = TRUE]
  /\ Flags((IF line.lapsed THEN {"lateGrant"} ELSE {}) \cup
           (IF \E t \in Launch : t # s /\ sends[t].yes /\ sends[t].gid = sends[s].gid
              THEN {"secondAnswer"} ELSE {}))
  /\ UNCHANGED <<pl, slot, down, crashes>>

AnswerAgain(s) ==   \* BROKEN: a repeat of a consumed grant is answered yes
  /\ ~OneAnswer /\ Sent(s) /\ Asking(s)
  /\ SameAssignment(s) /\ line.grant = sends[s].gid
  /\ sends' = [sends EXCEPT ![s].st = "granted", ![s].yes = TRUE]
  /\ Flag("secondAnswer")
  /\ UNCHANGED <<line, pl, slot, down, crashes>>

Deny(s) ==
  /\ Sent(s) /\ Asking(s) /\ ~CanGrant(s)
  /\ sends' = [sends EXCEPT ![s].st = "refused"]
  /\ IF sends[s].gen < line.gen THEN Flag("deniedAfterTakeover") ELSE UNCHANGED g
  /\ UNCHANGED <<line, pl, slot, down, crashes>>

\* ---- the launcher ------------------------------------------------------------
Step(s, from, to) ==
  /\ Sent(s) /\ sends[s].st = from
  /\ sends' = [sends EXCEPT ![s].st = to]
  /\ UNCHANGED <<line, pl, slot, down, crashes, g>>

Reply(s) == Step(s, "granted", "replied")   \* may come arbitrarily late

ClaimRow(s) ==   \* written before the first exec; evidence, never the winner
  /\ Sent(s) /\ sends[s].st = "replied"
  /\ sends' = [sends EXCEPT ![s].st = "claimed", ![s].claim = "written"]
  /\ UNCHANGED <<line, pl, slot, down, crashes, g>>

ClaimSeen(s) ==  \* observed later by a reader; nothing is decided on it
  /\ Lost /\ Sent(s) /\ sends[s].claim = "written"
  /\ sends' = [sends EXCEPT ![s].claim = "seen"]
  /\ UNCHANGED <<line, pl, slot, down, crashes, g>>

TakeSlot(s) ==   \* the fence: one atomic create at the target
  /\ Sent(s) /\ sends[s].st = "claimed" /\ Fence
  /\ IF slot[sends[s].gid] = "free"
       THEN /\ slot' = [slot EXCEPT ![sends[s].gid] = "exec"]
            /\ sends' = [sends EXCEPT ![s].st = "slotted"]
            /\ UNCHANGED g
       ELSE /\ sends' = [sends EXCEPT ![s].st = "refused"]
            /\ Flag("fenceRefused")
            /\ UNCHANGED slot
  /\ UNCHANGED <<line, pl, down, crashes>>

LastRead(s) ==   \* BROKEN: look, then start later
  /\ Sent(s) /\ sends[s].st = "claimed" /\ ~Fence
  /\ slot[sends[s].gid] = "free"
  /\ sends' = [sends EXCEPT ![s].st = "slotted"]
  /\ UNCHANGED <<line, pl, slot, down, crashes, g>>

Exec(s) ==   \* the physical start
  /\ Sent(s) /\ sends[s].st = "slotted"
  /\ sends' = [sends EXCEPT ![s].st = "running", ![s].ran = TRUE]
  /\ Flags(
       (IF ~(sends[s].yes /\ line.grant = sends[s].gid) THEN {"noGrant"} ELSE {})
       \cup (IF sends[s].old \/ sends[s].gen # line.gen \/ sends[s].ep # line.ep
               THEN {"staleExec"} ELSE {}))
  /\ UNCHANGED <<line, pl, slot, down, crashes>>

Seen(s) ==   \* evidence of the start, written after the engine exists
  /\ Sent(s) /\ sends[s].st = "running" /\ ~sends[s].evid
  /\ sends' = [sends EXCEPT ![s].evid = TRUE]
  /\ UNCHANGED <<line, pl, slot, down, crashes, g>>

EndRow(s) ==
  /\ Sent(s) /\ sends[s].evid /\ Step(s, "running", "ended")

Receipt(s, k) ==
  /\ Sent(s) /\ sends[s].st = "ended"
  /\ sends' = [sends EXCEPT ![s].st = "done", ![s].rcpt = k]
  /\ UNCHANGED <<line, pl, slot, down, crashes, g>>

RefuseStart(s) ==   \* a durable refusal is written only after closing the slot
  /\ Deaths /\ Sent(s) /\ sends[s].st = "claimed" /\ slot[sends[s].gid] = "free"
  /\ slot' = [slot EXCEPT ![sends[s].gid] = "revoked"]
  /\ sends' = [sends EXCEPT ![s].st = "refused", ![s].rcpt = "refused"]
  /\ UNCHANGED <<line, pl, down, crashes, g>>

Die(s) ==   \* a killed launcher or a lost request or reply: no receipt ever
  /\ Deaths /\ Sent(s) /\ Alive(s)
  /\ sends' = [sends EXCEPT ![s].st = "dead"]
  /\ UNCHANGED <<line, pl, slot, down, crashes, g>>

\* ---- the roads that go round the grant ---------------------------------------
LoseConfirm(s) ==   \* the trouble step: the start may or may not be running
  /\ Lost /\ Sent(s) /\ sends[s].road = "main" /\ ~sends[s].lost
  /\ sends[s].st \in {"sent", "claimed", "slotted", "running"}
  /\ sends' = [sends EXCEPT ![s].lost = TRUE]
  /\ UNCHANGED <<line, pl, slot, down, crashes, g>>

InlineRun(s) ==   \* BROKEN: same grant, started again beside the detached one
  /\ ~HoldOnLostConfirm /\ Sent(s) /\ sends[s].lost /\ sends[s].yes
  /\ ~\E u \in Launch : sends[u].road = "inline"
  /\ \E t \in Launch :
       /\ NextFree(t)
       /\ sends' = [sends EXCEPT ![t] =
            [sends[s] EXCEPT !.road = "inline", !.st = "slotted", !.ran = FALSE,
               !.evid = FALSE, !.lost = FALSE, !.claim = "no"]]
  /\ UNCHANGED <<line, pl, slot, down, crashes, g>>

LocalRun(s) ==   \* BROKEN: the host runner's acknowledgment was lost
  /\ ~NoLocalFallback /\ Sent(s) /\ sends[s].lost /\ sends[s].road = "main"
  /\ ~\E u \in Launch : sends[u].road = "local"
  /\ \E t \in Launch :
       /\ NextFree(t)
       /\ sends' = [sends EXCEPT ![t] =
            [sends[s] EXCEPT !.road = "local", !.st = "slotted", !.ran = FALSE,
               !.yes = FALSE, !.evid = FALSE, !.lost = FALSE, !.claim = "no"]]
  /\ UNCHANGED <<line, pl, slot, down, crashes, g>>

CloudRun(p) ==   \* BROKEN: overflow to a road that asks for no grant
  /\ ~CloudNeedsGrant /\ pl[p].pc \in {"marked", "sent"} /\ Marked
  /\ ~\E s \in Launch : sends[s].road = "cloud"
  /\ \E t \in Launch :
       /\ NextFree(t)
       /\ sends' = [sends EXCEPT ![t] = Request(t, p, "cloud", "slotted")]
  /\ UNCHANGED <<line, pl, slot, down, crashes, g>>

\* ---- revoke, release, reset, settle ------------------------------------------
Revoke(p) ==   \* the successor's side of the fence, before it takes over
  /\ line.lapsed /\ line.state # "done" /\ line.grant # 0 /\ ~down
  /\ slot[line.grant] = "free"
  /\ slot' = [slot EXCEPT ![line.grant] = "revoked"]
  /\ UNCHANGED <<line, pl, sends, down, crashes, g>>

Holder(p) == line.owner = p /\ pl[p].pc \notin {"idle", "marked"} /\ line.state # "done"

Release(p) ==   \* the earlier launch is excluded: the same attempt may go again
  /\ Holder(p) /\ Marked /\ line.state = "open" /\ Excluded
  /\ line.mark.gen < line.gen \/ line.mark.dig # line.dig
  /\ line' = [line EXCEPT !.mark = NoMark, !.grant = 0]
  /\ sends' = Old(sends)
  /\ UNCHANGED <<pl, slot, down, crashes, g>>

Reset ==   \* a reviewed line is reopened, only when its launch is excluded
  /\ line.state = "review" /\ Marked /\ Excluded
  /\ line' = [line EXCEPT !.state = "open", !.mark = NoMark, !.grant = 0,
                          !.sno = IF SendNoGrows THEN @ ELSE 0]
  /\ sends' = Old(sends)
  /\ IF SendNoGrows THEN UNCHANGED g ELSE Flag("numDown")
  /\ UNCHANGED <<pl, slot, down, crashes>>

Exact(p, s) ==
  /\ sends[s].gid = line.grant /\ sends[s].num = line.mark.num
  /\ sends[s].att = line.mark.att /\ sends[s].dig = line.mark.dig
  /\ line.dig = line.mark.dig
  /\ sends[s].gen = line.mark.gen /\ pl[p].gen = line.gen
  /\ line.mark.gen = line.gen

HasRcpt(s) == Sent(s) /\ sends[s].rcpt # "none"
Matches(p, s) ==
  /\ HasRcpt(s) /\ Marked
  /\ CASE SettleBy = "identity" -> Exact(p, s)
       [] SettleBy = "lane" -> TRUE
       [] SettleBy = "time" -> \A t \in Launch : HasRcpt(t) => t <= s
       [] SettleBy = "only" -> \A t \in Launch : HasRcpt(t) => t = s

Settle(p, s) ==
  /\ Holder(p) /\ Matches(p, s)
  /\ CASE sends[s].rcpt = "ok" ->
            /\ line' = [line EXCEPT !.state = "done"]
            /\ UNCHANGED sends
       [] sends[s].rcpt = "failed" /\ line.att < MaxAtt ->
            /\ line' = [line EXCEPT !.state = "open", !.mark = NoMark,
                                    !.grant = 0, !.att = @ + 1]
            /\ sends' = Old(sends)
       [] sends[s].rcpt = "failed" /\ line.att >= MaxAtt ->
            /\ line' = [line EXCEPT !.state = "review"]
            /\ UNCHANGED sends
       [] sends[s].rcpt = "refused" ->
            /\ line' = [line EXCEPT !.state = "open", !.mark = NoMark, !.grant = 0]
            /\ sends' = Old(sends)
  /\ line' # line
  /\ IF ~Exact(p, s) THEN Flag("staleSettle") ELSE UNCHANGED g
  /\ UNCHANGED <<pl, slot, down, crashes>>

ReadAbsent(p) ==   \* the bounded reads ran out: review, mark kept, nothing sent
  /\ ~Patient /\ Holder(p) /\ Marked /\ line.state = "open"
  /\ ~\E s \in Launch : Matches(p, s)
  /\ line' = [line EXCEPT !.state = "review", !.reported = TRUE]
  /\ UNCHANGED <<pl, sends, slot, down, crashes, g>>

Report ==   \* a reader that cannot decide says so
  /\ line.state # "done" /\ Marked /\ line.lapsed /\ ~Decided /\ ~line.reported
  /\ down \/ (line.grant # 0 /\ slot[line.grant] # "free")
  /\ line' = [line EXCEPT !.reported = TRUE]
  /\ UNCHANGED <<pl, sends, slot, down, crashes, g>>

TargetDown ==
  /\ Outage /\ ~down /\ down' = TRUE
  /\ UNCHANGED <<line, pl, sends, slot, crashes, g>>

Next ==
  \/ Lapse \/ Edit \/ Reset \/ Report \/ TargetDown
  \/ \E p \in Placers :
       \/ Lease(p) \/ Crash(p) \/ Mark(p) \/ Send(p) \/ CloudRun(p)
       \/ Revoke(p) \/ Release(p) \/ ReadAbsent(p)
       \/ \E s \in Launch : Settle(p, s)
  \/ \E s \in Launch :
       \/ Duplicate(s) \/ ReadExpiry(s) \/ Consume(s) \/ AnswerAgain(s) \/ Deny(s)
       \/ Reply(s) \/ ClaimRow(s) \/ ClaimSeen(s) \/ TakeSlot(s) \/ LastRead(s)
       \/ Exec(s) \/ Seen(s) \/ EndRow(s)
       \/ Receipt(s, "ok") \/ Receipt(s, "failed")
       \/ RefuseStart(s) \/ Die(s) \/ LoseConfirm(s) \/ InlineRun(s) \/ LocalRun(s)

Spec == Init /\ [][Next]_vars

\* A-FAIR
Progress ==
  /\ \A p \in Placers :
       /\ SF_vars(Lease(p)) /\ SF_vars(Mark(p)) /\ WF_vars(Send(p))
       /\ SF_vars(Revoke(p)) /\ SF_vars(Release(p)) /\ SF_vars(ReadAbsent(p))
       /\ \A s \in Launch : SF_vars(Settle(p, s))
  /\ WF_vars(Report)
  /\ \A s \in Launch :
       /\ WF_vars(Consume(s)) /\ WF_vars(Deny(s)) /\ WF_vars(Reply(s))
       /\ WF_vars(ClaimRow(s)) /\ WF_vars(TakeSlot(s)) /\ WF_vars(Exec(s))
       /\ WF_vars(Seen(s)) /\ WF_vars(EndRow(s)) /\ WF_vars(Receipt(s, "ok"))

LiveSpec == Spec /\ Progress

\* A-FAIR for a held line: only SOME placer must take each step, not each one.
HeldFair ==
  /\ WF_vars(\E p \in Placers : Send(p))
  /\ SF_vars(\E p \in Placers : Lease(p))
  /\ SF_vars(\E p \in Placers : Revoke(p))
  /\ SF_vars(\E p \in Placers : ReadAbsent(p))
  /\ SF_vars(\E p \in Placers : \E s \in Launch : Settle(p, s))
  /\ WF_vars(Report)

HeldSpec == Spec /\ HeldFair

\* ---- properties --------------------------------------------------------------
TypeOK ==
  /\ line.owner \in Placers \cup {NoOwner}
  /\ line.state \in {"open", "review", "done"}
  /\ line.gen \in 0..MaxGen /\ line.att \in 1..MaxAtt /\ line.sno \in 0..MaxSend
  /\ line.dig \in Digests /\ line.grant \in 0..MaxLaunch
  /\ \A p \in Placers : pl[p].pc \in {"idle", "leased", "marked", "sent"}
  /\ \A s \in Launch : Sent(s) => sends[s].rcpt \in {"none", "ok", "failed", "refused"}

AtMostOneStart ==   \* per assignment and attempt
  \A s, t \in Launch :
    (Sent(s) /\ Sent(t) /\ Started(s) /\ Started(t)
       /\ sends[s].dig = sends[t].dig /\ sends[s].att = sends[t].att) => s = t
AtMostOneStartPerGrant ==
  \A s, t \in Launch :
    (Sent(s) /\ Sent(t) /\ Started(s) /\ Started(t) /\ sends[s].gid = sends[t].gid)
      => s = t
NoExecWithoutItsGrant == "noGrant" \notin g
NoStaleExec == "staleExec" \notin g   \* takeover, restart, release, new revision
NoGrantAfterExpiry == "lateGrant" \notin g
OneAnswerPerGrant == "secondAnswer" \notin g
NoStaleSettle == "staleSettle" \notin g
SendNumberOnlyGrows == "numDown" \notin g
UnresolvedStaysHeld ==   \* a started run with no receipt keeps the line held
  (\E s \in Launch : Sent(s) /\ Started(s) /\ sends[s].rcpt = "none")
    => (Marked /\ line.state # "done")

\* the paused launcher, the same statement as in PausedBefore.tla
NoStartAfterTakeover ==
  [][\A s \in Launch :
       (~sends[s].ran /\ sends'[s].ran) => line.owner = sends[s].by]_vars

\* progress, under the fairness assumptions above
\* settled: the receipt is applied. A run that fails its last attempt ends in review.
Settled ==
  \/ line.state = "done"
  \/ /\ line.state = "review"
     /\ \E s \in Launch : Sent(s) /\ sends[s].rcpt = "failed" /\ sends[s].att = MaxAtt
UndisturbedSettles == <>Settled
HeldIsReported ==   \* review is a report
  Marked ~> (line.state \in {"done", "review"} \/ ~Marked \/ line.reported)

\* ---- witnesses: each is violated exactly when the state is reachable ---------
NeverDone == line.state # "done"
NeverDeniedAfterTakeover == "deniedAfterTakeover" \notin g
NeverFenceRefused == "fenceRefused" \notin g
NeverRevokedThenSettled ==   \* the way chosen does not block everything
  ~(line.state = "done" /\ \E i \in Launch : slot[i] = "revoked")
NeverHeldReported ==
  ~(line.reported /\ down /\ line.lapsed /\ line.grant # 0 /\ line.state # "done")
\* the delayed FIRST positive reply: a launcher that was answered yes is refused
NeverLateReplyAfterTakeover ==
  ~(\E s \in Launch : Sent(s) /\ sends[s].st = "refused" /\ sends[s].yes
      /\ sends[s].gen < line.gen)
NeverLateReplyAfterReplacement ==
  ~(\E s \in Launch : Sent(s) /\ sends[s].st = "refused" /\ sends[s].yes
      /\ sends[s].ep < line.ep)
NeverDeadWithSlot ==
  ~(line.reported /\ \E s \in Launch :
      Sent(s) /\ sends[s].st = "dead" /\ slot[sends[s].gid] = "exec" /\ ~sends[s].ran)
NeverLateReceipt ==   \* a late receipt only adds to the history
  ~(line.state = "review" /\ \E s \in Launch :
      Sent(s) /\ sends[s].rcpt = "ok" /\ sends[s].gen < line.gen)
=============================================================================
