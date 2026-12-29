---------------------------- MODULE CiOverflow ----------------------------
(* The stored state of the test overflow: the records of the questions of   *)
(* CI jobs, the day count and the facts a reservation is checked against,   *)
(* with everything the environment may do between two folds.                *)
(*                                                                          *)
(* One action is one committed fold (or one step of the world).  R1 to R13  *)
(* name the reducer rules, O3 and O6 the orchestrator rules, M1 to M7 the   *)
(* points of the agreed amendment.  The host readings (R1, R2) are in       *)
(* CiOverflowLoad.tla.  README.txt says what is left out.                   *)
(*                                                                          *)
(* Time is not a clock here.  "late", "expd" and "fin" say that the limit   *)
(* of a question (to reserve, to start, to finish) has passed.  A day has   *)
(* two values.  A question's number is the order of its asked_at.           *)
(*                                                                          *)
(* Every knob is TRUE in the design; a broken version sets exactly one to   *)
(* FALSE.                                                                   *)
EXTENDS Naturals, FiniteSets

CONSTANTS
    N,              \* number of questions, 2 or 3
    Limit,          \* the day limit
    Budget,         \* how many disturbances one behaviour may hold
    Disturb,        \* the kinds of disturbance switched on
    CheckLimit,     \* R5 checks the day limit at the commit
    UnknownKeeps,   \* R6: an unknown start keeps its place
    ForeignUnknown, \* O3: a second delivery never proves "refused"
    OffUnknown,     \* M4: O6 switched off says UNKNOWN, not REFUSED
    DurableClaim,   \* the writer claims a key before it sends
    Floor,          \* M7: asked_floor keeps a pruned question out
    IdBindsTime,    \* M7: the id carries asked_at
    GiveUpFinal,    \* R7: a run seen late does not revive a given-up one
    EndedOnly,      \* R8: only an ENDED record is accepted
    OwnAttempt,     \* R8: only the report name of attempt 1
    FirstRunStays,  \* M5: a second run changes nothing
    MatchPath,      \* M5: a title alone never makes a run ours
    OnlyAsked,      \* R5: only ASKED changes
    TimeRule,       \* M3: no reservation after the start limit
    ModeAtCommit,   \* M4: R5 reads the routed mode
    SinceSame,      \* R5: overtaxed_since unchanged and still enough
    TermsEqual,     \* M4: decision, routed and stored terms are equal
    BacklogOnce,    \* M2: the backlog is set once
    NeedBacklog,    \* M2: a decision without a stored backlog is ignored
    JobBound,       \* M1: a decision for another job never reserves
    Rereads,        \* M4: O6 reads the settings again before the command
    SendDeadline,   \* M3: no request after the expiry
    TimeCloses,     \* R9: time closes an open record
    OwnLimit,       \* M5: every outside run ends by its own limit
    Core            \* TRUE: only the steps that can move the day count

Q == 1..N
Job(q) == IF q = 3 THEN 2 ELSE 1     \* 1 and 2 are the same job, 2 newer
OpenPh == {"ASKED", "RESERVED", "STARTED", "RUNNING", "ENDED"}
ClosedPh == {"STAYED", "ACCEPTED", "GAVE_UP"}
Phases == OpenPh \cup ClosedPh \cup {"none"}
Readings == {"held", "quiet", "failed"}
Days == {1, 2}

NoRec == [ph |-> "none", bl |-> "none", res |-> 0, own |-> 0, oe |-> FALSE]
NoDec == [k |-> "none", since |-> "none", terms |-> 0, job |-> TRUE, bl |-> "none"]

VARIABLES
    rec,     \* stored: the record of each question
    floor,   \* stored: asked_floor
    today,   \* stored: the day of the count
    count,   \* stored: reservations counted today
    load,    \* stored: overtaxed_since as an episode name, "none" if not
    stTerms, \* stored: the terms of the load
    rtTerms, \* setting: the terms routed with a decision
    mode,    \* setting: TRUE = on
    fresh,   \* world: enough hosts were seen recently enough
    dec,     \* message: the decision of each question
    ans,     \* message: start answers that may be delivered
    claim,   \* writer: the claim of a key was taken
    runSt,   \* world: the run the writer started
    stray,   \* world: another run or attempt with the question's title
    late, expd, fin, gone,
    budget,
    \* ghosts, read by the properties only
    starts, gdays, proven, refunded, nruns, firstBl, firstRun, told, closed, viol

stored == <<rec, floor, today, count, load, stTerms>>
world == <<rtTerms, mode, fresh, dec, ans, claim, runSt, stray>>
limits == <<late, expd, fin, gone>>
ghosts == <<starts, gdays, proven, refunded, nruns, firstBl, firstRun, told,
            closed, viol>>
vars == <<stored, world, limits, budget, ghosts>>

Init ==
    /\ rec = [q \in Q |-> NoRec]
    /\ floor = 0 /\ today = 1 /\ count = 0
    /\ load \in {"A", "none"}
    /\ stTerms = 0 /\ rtTerms = 0 /\ mode = TRUE /\ fresh = TRUE
    /\ dec = [q \in Q |-> NoDec]
    /\ ans = [q \in Q |-> {}]
    /\ claim = [q \in Q |-> FALSE]
    /\ runSt = [q \in Q |-> "no"]
    /\ stray = [q \in Q |-> "no"]
    /\ late = [q \in Q |-> FALSE] /\ expd = late /\ fin = late /\ gone = late
    /\ budget = Budget
    /\ starts = [q \in Q |-> 0]
    /\ gdays = [d \in Days |-> 0]
    /\ proven = late /\ refunded = late /\ told = late /\ closed = late
    /\ nruns = starts
    /\ firstBl = [q \in Q |-> "none"]
    /\ firstRun = starts
    /\ viol = {}

--------------------------------------------------------------------------
(* Pure folds *)

\* R4: a new question is taken into the records
Higher(rs, q) == \E p \in Q : p > q /\ Job(p) = Job(q) /\ rs[p].ph # "none"

Superseded(r) ==
    IF r.ph = "ASKED" THEN [r EXCEPT !.ph = "STAYED"]
    ELSE IF r.ph \in OpenPh THEN [r EXCEPT !.ph = "GAVE_UP"] ELSE r

FoldAsk(rs, q, isLate) ==
    [p \in Q |->
        IF p = q
        THEN [NoRec EXCEPT !.ph =
                IF isLate \/ Higher(rs, q) THEN "STAYED" ELSE "ASKED"]
        ELSE IF ~isLate /\ ~Higher(rs, q) /\ p < q /\ Job(p) = Job(q)
             THEN Superseded(rs[p]) ELSE rs[p]]

\* R7 with M5: the sighting of run x (1 the writer's, 2 another) in status s
Matches(q, x) == x = 1 \/ stray[q] = "twin" \/ ~MatchPath

FoldSeen(q, r, x, s) ==
    IF ~Matches(q, x) THEN r
    ELSE IF FirstRunStays /\ r.own # 0 /\ r.own # x THEN r
    ELSE IF r.ph = "GAVE_UP" THEN
        IF ~GiveUpFinal /\ s = "success"
        THEN [r EXCEPT !.ph = "ENDED", !.own = x, !.oe = TRUE]
        ELSE IF r.oe THEN r
        ELSE [r EXCEPT !.own = x, !.oe = (s \in {"success", "noresult"})]
    ELSE IF r.ph \notin {"RESERVED", "STARTED", "RUNNING"} THEN r
    ELSE CASE s = "queued" ->
                [r EXCEPT !.ph = IF @ = "RUNNING" THEN @ ELSE "STARTED", !.own = x]
           [] s = "inprog" -> [r EXCEPT !.ph = "RUNNING", !.own = x]
           [] s = "success" -> [r EXCEPT !.ph = "ENDED", !.own = x, !.oe = TRUE]
           [] s = "noresult" -> [r EXCEPT !.ph = "GAVE_UP", !.own = x, !.oe = TRUE]

\* R9 with M3 and M7: what time does to an open record
TimeFold(q, r) ==
    IF r.ph \notin OpenPh \/ ~TimeCloses THEN r
    ELSE IF r.ph = "ASKED"
         THEN IF gone[q] \/ late[q] THEN [r EXCEPT !.ph = "STAYED"] ELSE r
    ELSE IF gone[q] \/ (r.ph \in {"RESERVED", "STARTED"} /\ expd[q])
                    \/ (r.ph \in {"RUNNING", "ENDED"} /\ fin[q])
         THEN [r EXCEPT !.ph = "GAVE_UP"] ELSE r

\* every commit of a record also notes what closed
Commit(rs) ==
    /\ rec' = rs
    /\ closed' = [q \in Q |-> closed[q] \/ rs[q].ph \in ClosedPh]

Spend(kind) == kind \in Disturb /\ budget > 0 /\ budget' = budget - 1

--------------------------------------------------------------------------
(* A job asks; the answer is read from the record the fold left (O4) *)

Answer(q, ph) ==
    /\ told' = [told EXCEPT ![q] = @ \/ ph \in {"STAYED", "GAVE_UP", "none"}]

\* a question that is already stored: only last_asked_at moves
AskKnown(q) ==
    /\ rec[q].ph # "none"
    /\ ~gone[q]
    /\ Answer(q, rec[q].ph)
    /\ UNCHANGED <<stored, world, limits, budget,
                   starts, gdays, proven, refunded, nruns, firstBl, firstRun, closed, viol>>

\* a question that is not among the records: new, or pruned and asked again.
\* isLate is free: an old message keeps its old "at", a raised limit is wider.
AskUnknown(q, freshTime, isLate) ==
    /\ rec[q].ph = "none"
    /\ freshTime => closed[q] /\ ~isLate /\ "reask" \in Disturb
    /\ LET refused == \/ freshTime /\ IdBindsTime
                      \/ ~freshTime /\ Floor /\ q <= floor
       IN IF refused
          THEN /\ Answer(q, "none")
               /\ UNCHANGED <<stored, closed, late, gone>>
          ELSE LET rs == FoldAsk(rec, q, isLate) IN
               /\ Commit(rs)
               /\ Answer(q, rs[q].ph)
               /\ gone' = [gone EXCEPT ![q] = FALSE]
               /\ late' = [late EXCEPT ![q] = isLate]
               /\ UNCHANGED <<floor, today, count, load, stTerms>>
    /\ UNCHANGED <<world, expd, fin, budget,
                   starts, gdays, proven, refunded, nruns, firstBl, firstRun, viol>>

--------------------------------------------------------------------------
(* R13 backlog_read, M2 *)

Backlog(q, v) ==
    /\ rec[q].ph = "ASKED"
    /\ rec[q].bl # v
    /\ BacklogOnce => rec[q].bl = "none"
    /\ Commit([rec EXCEPT ![q].bl = v])
    /\ firstBl' = [firstBl EXCEPT ![q] = IF @ = "none" THEN v ELSE @]
    /\ dec' = [dec EXCEPT ![q] = NoDec]
    /\ UNCHANGED <<floor, today, count, load, stTerms, rtTerms, mode, fresh,
                   ans, claim, runSt, stray, limits, budget,
                   starts, gdays, proven, refunded, nruns, firstRun, told, viol>>

(* The compute: it reads mode, load and terms at its own time *)
Compute(q, jobOk) ==
    /\ rec[q].ph = "ASKED"
    /\ dec[q] = NoDec
    /\ ~jobOk => "foreign" \in Disturb
    /\ LET d == [k |-> IF ~mode THEN "stay"
                       ELSE IF rec[q].bl = "held" THEN "held"
                       ELSE IF load # "none" /\ fresh THEN "over" ELSE "stay",
                 since |-> load, terms |-> stTerms, job |-> jobOk, bl |-> rec[q].bl]
       IN dec' = [dec EXCEPT ![q] =
                    IF d.k = "over" THEN d
                    ELSE [d EXCEPT !.since = "none", !.terms = 0]]
    /\ UNCHANGED <<stored, rtTerms, mode, fresh, ans, claim, runSt, stray,
                   limits, budget, ghosts>>

(* R5 with M1 to M4, then R12.  The message stays: delivery may repeat. *)
Decided(q) ==
    LET r == rec[q]
        d == dec[q]
        stays == [r EXCEPT !.ph = "STAYED"]
        stale == \/ ModeAtCommit /\ ~mode
                 \/ d.k = "over" /\ SinceSame /\ (load # d.since \/ load = "none" \/ ~fresh)
                 \/ d.k = "over" /\ TermsEqual /\ ~(d.terms = rtTerms /\ rtTerms = stTerms)
        goes == /\ d.k # "stay"
                /\ ~(JobBound /\ ~d.job)
                /\ ~(TimeRule /\ late[q])
                /\ ~stale
                /\ ~gone[q]
                /\ (CheckLimit => count < Limit)
        flags == (IF ~d.job THEN {"job"} ELSE {})
                 \cup (IF late[q] THEN {"late"} ELSE {})
                 \cup (IF ~mode THEN {"mode"} ELSE {})
                 \cup (IF d.k = "over" /\ (load # d.since \/ load = "none" \/ ~fresh)
                       THEN {"recovered"} ELSE {})
                 \cup (IF d.k = "over" /\ ~(d.terms = rtTerms /\ rtTerms = stTerms)
                       THEN {"terms"} ELSE {})
                 \cup (IF firstBl[q] = "none" THEN {"nobacklog"} ELSE {})
                 \cup (IF d.bl # firstBl[q] THEN {"otherreading"} ELSE {})
    IN
    /\ d # NoDec
    /\ r.ph = "ASKED" \/ (~OnlyAsked /\ r.ph = "STAYED")
    /\ NeedBacklog => r.bl # "none"
    /\ IF goes
       THEN /\ Commit([rec EXCEPT ![q].ph = "RESERVED", ![q].res = today])
            /\ count' = count + 1
            /\ starts' = [starts EXCEPT ![q] = @ + 1]
            /\ gdays' = [gdays EXCEPT ![today] = @ + 1]
            /\ viol' = viol \cup flags \cup (IF closed[q] THEN {"reopen"} ELSE {})
       ELSE /\ Commit([rec EXCEPT ![q] = stays])
            /\ UNCHANGED <<count, starts, gdays, viol>>
    /\ UNCHANGED <<floor, today, load, stTerms, world, limits, budget,
                   proven, refunded, nruns, firstBl, firstRun, told>>

--------------------------------------------------------------------------
(* The dispatch command: the RESERVED event, delivered once, again or      *)
(* never.  O6, then the writer, then GitHub.                               *)

Reserved(q) == starts[q] > 0

\* O6 finds the overflow switched off: no command, start_answered UNKNOWN
DispatchOff(q) ==
    /\ Reserved(q) /\ Rereads /\ ~mode
    /\ LET a == IF OffUnknown THEN "unk" ELSE "ref" IN
       /\ a \notin ans[q]
       /\ ans' = [ans EXCEPT ![q] = @ \cup {a}]
    /\ UNCHANGED <<stored, rtTerms, mode, fresh, dec, claim, runSt, stray,
                   limits, budget, ghosts>>

\* the writer.  outcome: "sent" GitHub takes it, "4xx" GitHub refuses it,
\* "expired" the holder sees the deadline, "crash" no request and no answer
Writer(q, outcome, answered) ==
    /\ Reserved(q)
    /\ Rereads => mode
    /\ IF DurableClaim /\ claim[q]
       THEN /\ outcome = "sent" /\ answered
            /\ LET a == IF ForeignUnknown THEN "unk" ELSE "ref" IN
               /\ a \notin ans[q]
               /\ ans' = [ans EXCEPT ![q] = @ \cup {a}]
            /\ UNCHANGED <<claim, runSt, nruns, proven, gdays, viol>>
       ELSE /\ claim' = [claim EXCEPT ![q] = TRUE]
            /\ CASE outcome = "sent" ->
                     /\ SendDeadline => ~expd[q]
                     /\ nruns[q] < 2
                     /\ runSt' = [runSt EXCEPT ![q] =
                                    IF @ = "no" THEN "queued" ELSE @]
                     /\ nruns' = [nruns EXCEPT ![q] = @ + 1]
                     /\ ans' = [ans EXCEPT ![q] =
                                    @ \cup {IF answered THEN "ok" ELSE "unk"}]
                     /\ viol' = viol \cup (IF expd[q] THEN {"latestart"} ELSE {})
                                     \cup (IF ~mode THEN {"startoff"} ELSE {})
                     /\ UNCHANGED <<proven, gdays>>
                 [] outcome \in {"4xx", "expired"} ->
                     /\ rec[q].res # 0 /\ nruns[q] = 0 /\ ~proven[q]
                     /\ outcome = "expired" => expd[q]
                     /\ proven' = [proven EXCEPT ![q] = TRUE]
                     /\ gdays' = [gdays EXCEPT ![rec[q].res] = @ - 1]
                     /\ ans' = [ans EXCEPT ![q] =
                                    IF answered THEN @ \cup {"ref"} ELSE @]
                     /\ UNCHANGED <<runSt, nruns, viol>>
                 [] outcome = "crash" ->
                     /\ ~answered /\ ~claim[q]
                     /\ UNCHANGED <<ans, runSt, nruns, proven, gdays, viol>>
    /\ UNCHANGED <<stored, rtTerms, mode, fresh, dec, stray, limits, budget,
                   starts, refunded, firstBl, firstRun, told, closed>>

\* R6: only RESERVED changes
FoldStart(r, a) ==
    IF r.ph # "RESERVED" THEN r
    ELSE [r EXCEPT !.ph = IF a = "ref" \/ (a = "unk" /\ ~UnknownKeeps)
                          THEN "GAVE_UP" ELSE "STARTED"]

(* R6 then R12 *)
StartAnswered(q) ==
    \E a \in ans[q] :
       LET r == rec[q]
           refuse == a = "ref" \/ (a = "unk" /\ ~UnknownKeeps)
           giveBack == refuse /\ r.res = today
       IN
       /\ r.ph = "RESERVED"
       /\ Commit([rec EXCEPT ![q] = FoldStart(r, a)])
       /\ count' = IF giveBack /\ count > 0 THEN count - 1 ELSE count
       /\ refunded' = [refunded EXCEPT ![q] = @ \/ giveBack]
       /\ viol' = viol \cup (IF giveBack /\ ~proven[q] THEN {"unprovenrefund"} ELSE {})
                       \cup (IF giveBack /\ refunded[q] THEN {"doublerefund"} ELSE {})
       /\ UNCHANGED <<floor, today, load, stTerms, world, limits, budget,
                      starts, gdays, proven, nruns, firstBl, firstRun, told>>

--------------------------------------------------------------------------
(* runs_seen (R7) and report_read (R8).  A look may bring an old status. *)

Rank(s) == CASE s = "no" -> 0 [] s = "queued" -> 1 [] s = "inprog" -> 2 [] OTHER -> 3

Sightable(q) ==
    {<<1, s>> : s \in {t \in {"queued", "inprog", "success", "noresult"} :
                          Rank(t) < Rank(runSt[q]) \/ t = runSt[q]}}
    \cup (IF stray[q] = "no" THEN {} ELSE {<<2, "inprog">>, <<2, "success">>})

Seen(q) ==
    \E m \in Sightable(q) :
       /\ rec[q].ph # "none"
       /\ FoldSeen(q, rec[q], m[1], m[2]) # rec[q]
       /\ Commit([rec EXCEPT ![q] = FoldSeen(q, rec[q], m[1], m[2])])
       /\ firstRun' = [firstRun EXCEPT ![q] =
                         IF @ = 0 THEN FoldSeen(q, rec[q], m[1], m[2]).own ELSE @]
       /\ viol' = viol \cup
             (IF closed[q] /\ FoldSeen(q, rec[q], m[1], m[2]).ph \in OpenPh
              THEN {"reopen"} ELSE {})
       /\ UNCHANGED <<floor, today, count, load, stTerms, world, limits, budget,
                      starts, gdays, proven, refunded, nruns, firstBl, told>>

\* report names that exist: <<run, attempt>>
Names(q) ==
    (IF runSt[q] \in {"inprog", "success"} THEN {<<1, 1>>} ELSE {})
    \cup (IF stray[q] = "no" THEN {}
          ELSE IF stray[q] = "attempt2" THEN {<<1, 2>>} ELSE {<<2, 1>>})

ReportFound(q) ==
    \E m \in Names(q) :
       LET r == rec[q] IN
       /\ r.ph = "ENDED" \/ (~EndedOnly /\ r.ph = "RUNNING")
       /\ m[1] = r.own
       /\ OwnAttempt => m[2] = 1
       /\ Commit([rec EXCEPT ![q].ph = "ACCEPTED"])
       /\ viol' = viol
             \cup (IF m[2] # 1 THEN {"attempt"} ELSE {})
             \cup (IF firstRun[q] # m[1] THEN {"secondrun"} ELSE {})
             \cup (IF m[1] = 2 /\ stray[q] # "twin" THEN {"foreignrun"} ELSE {})
             \cup (IF m[1] = 1 /\ runSt[q] # "success" THEN {"notended"} ELSE {})
       /\ UNCHANGED <<floor, today, count, load, stTerms, world, limits, budget,
                      starts, gdays, proven, refunded, nruns, firstBl, firstRun, told>>

ReportMissing(q) ==
    /\ rec[q].ph = "ENDED"
    /\ Commit([rec EXCEPT ![q].ph = "GAVE_UP"])
    /\ UNCHANGED <<floor, today, count, load, stTerms, world, limits, budget,
                   starts, gdays, proven, refunded, nruns, firstBl, firstRun, told, viol>>

--------------------------------------------------------------------------
(* time_passed: R9 per record, then R11 *)

TimeClose(q) ==
    /\ TimeFold(q, rec[q]) # rec[q]
    /\ Commit([rec EXCEPT ![q] = TimeFold(q, rec[q])])
    /\ UNCHANGED <<floor, today, count, load, stTerms, world, limits, budget,
                   starts, gdays, proven, refunded, nruns, firstBl, firstRun, told, viol>>

\* a closed record whose keep time and, if due, lifetime are over
Prune(q) ==
    /\ rec[q].ph \in ClosedPh
    /\ Spend("prune")
    /\ rec' = [rec EXCEPT ![q] = NoRec]
    /\ floor' = IF q > floor THEN q ELSE floor
    \* the ghosts of the record go with it; those of the question stay
    /\ firstBl' = [firstBl EXCEPT ![q] = "none"]
    /\ firstRun' = [firstRun EXCEPT ![q] = 0]
    /\ UNCHANGED <<today, count, load, stTerms, rtTerms, mode, fresh, dec, ans,
                   claim, runSt, stray, limits,
                   starts, gdays, proven, refunded, nruns, told, closed, viol>>

(* R3: the next day *)
NewDay ==
    /\ today = 1 /\ Spend("day")
    /\ today' = 2 /\ count' = 0
    /\ UNCHANGED <<rec, floor, load, stTerms, world, limits, ghosts>>

--------------------------------------------------------------------------
(* the passing of the limits and the life of the outside run *)

Late(q) ==
    /\ rec[q].ph = "ASKED" /\ ~late[q]
    /\ late' = [late EXCEPT ![q] = TRUE]
    /\ UNCHANGED <<stored, world, expd, fin, gone, budget, ghosts>>

Expire(q) ==
    /\ Reserved(q) /\ ~expd[q]
    /\ expd' = [expd EXCEPT ![q] = TRUE]
    /\ UNCHANGED <<stored, world, late, fin, gone, budget, ghosts>>

Overrun(q) ==
    /\ rec[q].ph \in {"RUNNING", "ENDED"} /\ ~fin[q]
    /\ fin' = [fin EXCEPT ![q] = TRUE]
    /\ UNCHANGED <<stored, world, late, expd, gone, budget, ghosts>>

CallerLeaves(q) ==
    /\ rec[q].ph \in OpenPh /\ ~gone[q] /\ Spend("leave")
    /\ gone' = [gone EXCEPT ![q] = TRUE]
    /\ UNCHANGED <<stored, world, late, expd, fin, ghosts>>

RunMoves(q, to) ==
    /\ \/ runSt[q] = "queued" /\ to \in {"inprog", "noresult"}
       \/ runSt[q] = "inprog" /\ to \in {"success", "noresult"}
    /\ runSt' = [runSt EXCEPT ![q] = to]
    /\ UNCHANGED <<stored, rtTerms, mode, fresh, dec, ans, claim, stray,
                   limits, budget, ghosts>>

RunLimit(q) ==
    /\ runSt[q] \in {"queued", "inprog"}
    /\ runSt' = [runSt EXCEPT ![q] = "noresult"]
    /\ UNCHANGED <<stored, rtTerms, mode, fresh, dec, ans, claim, stray,
                   limits, budget, ghosts>>

\* "twin": a second matching first attempt; "other": another workflow path;
\* "attempt2": a second attempt of the writer's run
Stray(q, kind) ==
    /\ stray[q] = "no" /\ Reserved(q) /\ Spend(kind)
    /\ stray' = [stray EXCEPT ![q] = kind]
    /\ UNCHANGED <<stored, rtTerms, mode, fresh, dec, ans, claim, runSt,
                   limits, ghosts>>

--------------------------------------------------------------------------
(* settings and load changing between two folds *)

SwitchOff ==
    /\ mode /\ Spend("mode") /\ mode' = FALSE
    /\ UNCHANGED <<stored, rtTerms, fresh, dec, ans, claim, runSt, stray,
                   limits, ghosts>>

LoadMoves ==
    /\ Spend("load")
    /\ \/ load = "A" /\ load' = "none" /\ UNCHANGED fresh
       \/ load = "none" /\ load' = "B" /\ UNCHANGED fresh
       \/ fresh /\ fresh' = FALSE /\ UNCHANGED load
    /\ UNCHANGED <<rec, floor, today, count, stTerms, rtTerms, mode, dec, ans,
                   claim, runSt, stray, limits, ghosts>>

TermsSet ==
    /\ rtTerms = 0 /\ Spend("terms") /\ rtTerms' = 1
    /\ UNCHANGED <<stored, mode, fresh, dec, ans, claim, runSt, stray,
                   limits, ghosts>>

\* the first host report under the new terms empties the load (M4)
TermsFold ==
    /\ stTerms # rtTerms /\ stTerms' = rtTerms /\ load' = "none"
    /\ UNCHANGED <<rec, floor, today, count, world, limits, budget, ghosts>>

--------------------------------------------------------------------------
\* the steps the day count reads or depends on
CountStep(q) ==
    \/ AskKnown(q)
    \/ AskUnknown(q, FALSE, FALSE)
    \/ Backlog(q, "held")
    \/ Compute(q, TRUE)
    \/ Decided(q)
    \/ \E o \in {"sent", "4xx"}, a \in BOOLEAN : Writer(q, o, a)
    \/ StartAnswered(q)
    \/ TimeClose(q)
    \/ Late(q) \/ Expire(q)

OtherStep(q) ==
    \/ \E f, l \in BOOLEAN : AskUnknown(q, f, l)
    \/ \E v \in Readings : Backlog(q, v)
    \/ \E j \in BOOLEAN : Compute(q, j)
    \/ DispatchOff(q)
    \/ \E o \in {"expired", "crash"}, a \in BOOLEAN : Writer(q, o, a)
    \/ Seen(q)
    \/ ReportFound(q)
    \/ ReportMissing(q)
    \/ Prune(q)
    \/ Overrun(q) \/ CallerLeaves(q)
    \/ \E to \in {"inprog", "success", "noresult"} : RunMoves(q, to)
    \/ OwnLimit /\ RunLimit(q)
    \/ \E k \in {"twin", "other", "attempt2"} : Stray(q, k)

Step(q) == CountStep(q) \/ (~Core /\ OtherStep(q))

Next ==
    \/ \E q \in Q : Step(q)
    \/ NewDay \/ SwitchOff \/ LoadMoves \/ TermsSet \/ TermsFold

Spec == Init /\ [][Next]_vars

\* time passes, the tick closes what is over a limit, a run ends by its limit
Fairness ==
    \A q \in Q :
        /\ WF_vars(Late(q))
        /\ WF_vars(Expire(q))
        /\ WF_vars(Overrun(q))
        /\ WF_vars(TimeClose(q))
        /\ WF_vars(OwnLimit /\ RunLimit(q))

LiveSpec == Spec /\ Fairness

--------------------------------------------------------------------------
TypeOK ==
    /\ \A q \in Q : rec[q].ph \in Phases
    /\ count \in 0..(2 * N) /\ floor \in 0..N

\* never more reservations of a day than its limit
DayLimit == count <= Limit /\ \A d \in Days : gdays[d] <= Limit
\* the count never holds fewer places than starts that may have happened
CountCovers == count >= gdays[today]
\* at most one counted start for one question over its whole life
OneCountedStart == \A q \in Q : starts[q] <= 1
OneRun == \A q \in Q : nruns[q] <= 1
\* a refused start gives its place back once, an unknown one never
RefundOnlyProven == viol \cap {"unprovenrefund", "doublerefund"} = {}
RunHereNeverAccept == \A q \in Q : ~(told[q] /\ rec[q].ph = "ACCEPTED")
AcceptedIsOwn == viol \cap {"attempt", "foreignrun", "secondrun"} = {}
AcceptedOnlyEnded == "notended" \notin viol
NoOldReading == "recovered" \notin viol
NoOtherTerms == "terms" \notin viol
NoReserveWithoutBacklog == "nobacklog" \notin viol
ReservedOnStoredReading == "otherreading" \notin viol
NoReserveLate == "late" \notin viol
NoReserveSwitchedOff == "mode" \notin viol
NoReserveOtherJob == "job" \notin viol
NoStartSwitchedOff == "startoff" \notin viol
NoStartAfterExpiry == "latestart" \notin viol
ClosedStaysClosed ==
    /\ "reopen" \notin viol
    /\ \A q \in Q : closed[q] => rec[q].ph \notin OpenPh

(* The same deliveries in another order, where the rules call them equal.  *)
\* two looks at one run, in either order, leave the same record
SeenCommutes ==
    \A q \in Q : \A m, n \in Sightable(q) :
        (rec[q].ph # "none" /\ m[1] = n[1] /\ {m[2], n[2]} # {"success", "noresult"})
        => FoldSeen(q, FoldSeen(q, rec[q], m[1], m[2]), n[1], n[2])
           = FoldSeen(q, FoldSeen(q, rec[q], n[1], n[2]), m[1], m[2])
\* a look or a tick delivered twice is the same as once
RedeliveryChangesNothing ==
    \A q \in Q :
        /\ \A m \in Sightable(q) :
              FoldSeen(q, FoldSeen(q, rec[q], m[1], m[2]), m[1], m[2])
              = FoldSeen(q, rec[q], m[1], m[2])
        /\ TimeFold(q, TimeFold(q, rec[q])) = TimeFold(q, rec[q])
\* an answer that does not refuse and a look at the writer's run, either order
StartAndSeenCommute ==
    \A q \in Q : \A a \in ans[q] \ {"ref"} : \A m \in Sightable(q) :
        (rec[q].ph # "none" /\ m[1] = 1)
        => FoldSeen(q, FoldStart(rec[q], a), m[1], m[2])
           = FoldStart(FoldSeen(q, rec[q], m[1], m[2]), a)
\* two new questions of one job, in either order, leave the same records
AsksCommute ==
    (rec[1].ph = "none" /\ rec[2].ph = "none")
    => FoldAsk(FoldAsk(rec, 1, FALSE), 2, FALSE)
       = FoldAsk(FoldAsk(rec, 2, FALSE), 1, FALSE)

(* progress *)
EveryQuestionEnds ==
    \A q \in Q : (rec[q].ph \in OpenPh) ~> (rec[q].ph \notin OpenPh)
EveryRunEnds ==
    \A q \in Q : (runSt[q] \in {"queued", "inprog"}) ~> (runSt[q] \in {"success", "noresult"})

(* witnesses: each says a state is unreachable and must be violated *)
\* R6: a refusal that finds the record no longer RESERVED gives nothing back
NeverRefusedKeepsPlace ==
    \A q \in Q : ~(proven[q] /\ "ref" \in ans[q] /\ rec[q].ph = "GAVE_UP"
                   /\ ~refunded[q] /\ count = 1 /\ today = 1 /\ rec[q].res = 1)
\* M6: a superseded question's command still starts before its expiry
NeverSupersededStarts ==
    ~(rec[2].ph # "none" /\ rec[1].ph = "GAVE_UP" /\ ~gone[1] /\ ~expd[1]
      /\ runSt[1] = "queued")
NeverAccepted == \A q \in Q : rec[q].ph # "ACCEPTED"
NeverRefusedByLimit ==
    \A q \in Q : ~(rec[q].ph = "STAYED" /\ count = Limit /\ dec[q].k \in {"held", "over"}
                   /\ rec[q].bl # "none" /\ starts[q] = 0)
NeverLostAnswerStillEnds ==
    \A q \in Q : ~(rec[q].ph = "ACCEPTED" /\ "ok" \notin ans[q] /\ "unk" \in ans[q])
NeverPrunedAskedAgain ==
    \A q \in Q : ~(starts[q] = 1 /\ rec[q].ph = "none" /\ told[q] /\ floor >= q
                   /\ closed[q] /\ budget < Budget)
NeverDayTurnsOpen ==
    \A q \in Q : ~(today = 2 /\ rec[q].ph = "RESERVED" /\ rec[q].res = 1 /\ count = 0)
=============================================================================
