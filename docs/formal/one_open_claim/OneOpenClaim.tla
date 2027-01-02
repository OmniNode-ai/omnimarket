------------------------------ MODULE OneOpenClaim ------------------------------
(* One lane name, two launchers, one lock: a new CLAIM of the lane runner is
   admitted only while no other runner CLAIM of the name lacks a closing row.

   Actors. A launcher takes a fresh run id, sends a CLAIM request (run, request
   number), waits for the answer, starts an engine only on the accepted answer to
   its own request, and writes the closing row of its run after the engine exits.
   A later attempt of the same launcher is a failover. The append boundary takes
   one request at a time under the lock: it looks the request up, reads the rows,
   decides, writes. --replace reads that the old launcher is gone, then that the
   old engine is gone, and only then writes the old run's closing row.

   Rows. A CLAIM row holds its run, its stamp and whether it is a child CLAIM.
   A closing row holds the stamp it names (0 names none) and the run it names.
   The resolver is the existing one: the newest CLAIM with the named stamp, or
   the newest CLAIM when none is named. A closing row frees at most the CLAIM it
   resolves to. With RunGuard it frees nothing when both name a run and they
   differ.

   What is promised: no start is ADMITTED while another runner CLAIM of the name
   is open. Outside the claim: a lane's own closing row written while its engine
   still runs, a closing row written wrongly by a person, a cloud session, two
   names for one task.

   Paused and lost. A paused launcher is one that takes no step: every
   interleaving holds it. An answer may never be read (Give up), a request may be
   appended after its sender gave up (queued), and a delivered answer may be
   delivered again. A queued closing row is one that is not stored.
*)
EXTENDS Naturals, Sequences, FiniteSets, TLC

CONSTANTS
  Launchers,       \* two launchers
  Runs,            \* fresh run ids, each used once
  MaxTries,        \* new requests one run may send (a second is a new request)
  MaxRows,         \* rows the ledger may hold
  Stamps,          \* writer clock values of CLAIM rows; two may share one
  CloseStamps,     \* writer clock values of closing rows (the rule never reads them)
  MaxChild,        \* child CLAIMs
  RunGuard,        \* a closing row that names another run frees nothing
  Legacy,          \* the ledger may start with rows written before the rule
  Mutation         \* "none" or one planted wrong version

VARIABLES
  led,       \* stored rows, in store order
  pc,        \* launcher state
  cur,       \* the launcher's run, or NoRun
  stamp,     \* the stamp the run's CLAIM carries
  tries,     \* requests sent by the current run
  used,      \* runs already taken
  pending,   \* requests in flight or queued
  answer,    \* the first answer of each request
  holder,    \* the request holding the lock, or NoReq
  seen,      \* what the boundary read for the holder
  engine,    \* run -> "none" | "live" | "ended"
  target,    \* launcher -> the run it is replacing, or NoRun
  owner,     \* run -> launcher
  badClose,  \* a --replace closing row written while the old run was not gone
  badRefusal,\* a refusal while no runner CLAIM of the name was open
  children

vars == <<led, pc, cur, stamp, tries, used, pending, answer, holder, seen,
          engine, target, owner, badClose, badRefusal, children>>

NoRun == "norun"
NoReq == <<"noreq", 0>>
Reqs == Runs \X (1..MaxTries)
Unread == "unread"
Perms == Permutations(Launchers) \union Permutations(Runs)

IsClaim(r) == r.kind = "claim"

(* The existing resolver over the rows before position p. *)
Candidates(rows, p, named, dropChild) ==
  {i \in 1..(p - 1) :
      /\ IsClaim(rows[i])
      /\ (dropChild => ~rows[i].child)
      /\ (named = 0 \/ rows[i].stamp = named)}

Resolve(rows, p, dropChild) ==
  LET c == Candidates(rows, p, rows[p].named, dropChild)
  IN IF c = {} THEN 0 ELSE CHOOSE i \in c : \A j \in c : j <= i

Frees(rows, p, i, guard, dropChild) ==
  /\ ~IsClaim(rows[p])
  /\ Resolve(rows, p, dropChild) = i
  /\ (guard => (rows[p].run = NoRun \/ rows[p].run = rows[i].run))

RunnerClaims(rows) == {i \in 1..Len(rows) : IsClaim(rows[i]) /\ ~rows[i].child}

(* The truth the invariants are stated in. *)
TrueOpen(rows) ==
  {i \in RunnerClaims(rows) :
      ~\E p \in (i + 1)..Len(rows) : Frees(rows, p, i, RunGuard, FALSE)}

(* What the decision believes is outstanding, with each planted wrong version. *)
Believed(rows, asked) ==
  LET drop == Mutation = "child_dropped_before_resolve"
      open == {i \in RunnerClaims(rows) :
                 CASE Mutation = "any_close_closes_all" ->
                        ~\E p \in (i + 1)..Len(rows) : ~IsClaim(rows[p])
                   [] Mutation = "order_by_stamp" ->
                        ~\E p \in 1..Len(rows) :
                              /\ ~IsClaim(rows[p])
                              /\ rows[p].stamp >= rows[i].stamp
                              /\ rows[p].named \in {0, rows[i].stamp}
                              /\ rows[p].run \in {NoRun, rows[i].run}
                   [] OTHER ->
                        ~\E p \in (i + 1)..Len(rows) : Frees(rows, p, i, RunGuard, drop)}
      newest == IF RunnerClaims(rows) = {} THEN 0
                ELSE CHOOSE i \in RunnerClaims(rows) : \A j \in RunnerClaims(rows) : j <= i
  IN CASE Mutation = "only_newest" -> open \cap {newest}
       [] Mutation = "same_run_accepted" -> {i \in open : rows[i].run # asked}
       [] OTHER -> open

\* Written before the rule: an older CLAIM still open beneath a newer closed one.
LegacyRows ==
  <<[kind |-> "claim", run |-> "old1", stamp |-> 1, named |-> 0, child |-> FALSE],
    [kind |-> "claim", run |-> "old2", stamp |-> 2, named |-> 0, child |-> FALSE],
    [kind |-> "close", run |-> "old2", stamp |-> 2, named |-> 2, child |-> FALSE]>>

Init ==
  /\ led \in IF Legacy THEN {<<>>, LegacyRows} ELSE {<<>>}
  /\ pc = [l \in Launchers |-> "idle"]
  /\ cur = [l \in Launchers |-> NoRun]
  /\ stamp = [r \in Runs |-> 0]
  /\ tries = [r \in Runs |-> 0]
  /\ used = {}
  /\ pending = {}
  /\ answer = [q \in Reqs |-> "none"]
  /\ holder = NoReq
  /\ seen = <<>>
  /\ engine = [r \in Runs |-> "none"]
  /\ target = [l \in Launchers |-> NoRun]
  /\ owner = [r \in Runs |-> "nobody"]
  /\ badClose = FALSE
  /\ badRefusal = FALSE
  /\ children = 0

Room == Len(led) < MaxRows

(* --- the launcher ------------------------------------------------------- *)

Claim(l, r, s) ==
  /\ pc[l] = "idle" /\ r \notin used
  /\ used' = used \cup {r}
  /\ cur' = [cur EXCEPT ![l] = r]
  /\ owner' = [owner EXCEPT ![r] = l]
  /\ stamp' = [stamp EXCEPT ![r] = s]
  /\ tries' = [tries EXCEPT ![r] = 1]
  /\ pending' = pending \cup {<<r, 1>>}
  /\ pc' = [pc EXCEPT ![l] = "wait"]
  /\ UNCHANGED <<led, answer, holder, seen, engine, target, badClose, badRefusal, children>>

\* A new request of the same run, not a retransmission of the first.
AskAgain(l) ==
  LET r == cur[l] IN
  /\ pc[l] = "wait" /\ tries[r] < MaxTries
  /\ tries' = [tries EXCEPT ![r] = @ + 1]
  /\ pending' = pending \cup {<<r, tries[r] + 1>>}
  /\ UNCHANGED <<led, pc, cur, stamp, used, answer, holder, seen, engine, target,
                 owner, badClose, badRefusal, children>>

\* The accepted answer to this launcher's own request.
OwnAccepted(l) == \E n \in 1..MaxTries : answer[<<cur[l], n>>] = "accept"

Proof(l) ==
  CASE Mutation = "queued_counts_as_stored" -> TRUE
    [] Mutation = "misleading_replay" -> \E q \in Reqs : answer[q] = "accept"
    [] OTHER -> OwnAccepted(l)

Start(l) ==
  /\ pc[l] = "wait" /\ Proof(l)
  /\ engine' = [engine EXCEPT ![cur[l]] = "live"]
  /\ pc' = [pc EXCEPT ![l] = "running"]
  /\ UNCHANGED <<led, cur, stamp, tries, used, pending, answer, holder, seen,
                 target, owner, badClose, badRefusal, children>>

\* Refused, or no answer in time (queued): no engine, no closing row.
GiveUp(l) ==
  /\ pc[l] = "wait"
  /\ pc' = [pc EXCEPT ![l] = "idle"]
  /\ UNCHANGED <<led, cur, stamp, tries, used, pending, answer, holder, seen,
                 engine, target, owner, badClose, badRefusal, children>>

EngineExit(r) ==
  /\ engine[r] = "live"
  /\ engine' = [engine EXCEPT ![r] = "ended"]
  /\ UNCHANGED <<led, pc, cur, stamp, tries, used, pending, answer, holder, seen,
                 target, owner, badClose, badRefusal, children>>

CloseRow(r, named, s) == [kind |-> "close", run |-> r, stamp |-> s, named |-> named, child |-> FALSE]

\* Accepted: stored. Queued and refused: not stored, and the launcher goes on to a
\* failover attempt, which the boundary must refuse.
CloseOwn(l, stored) ==
  LET r == cur[l] IN
  /\ pc[l] = "running" /\ engine[r] = "ended" /\ holder = NoReq
  /\ IF stored THEN /\ Room
                    /\ \E s \in CloseStamps : led' = Append(led, CloseRow(r, stamp[r], s))
               ELSE led' = led
  /\ pc' = [pc EXCEPT ![l] = "idle"]
  /\ UNCHANGED <<cur, stamp, tries, used, pending, answer, holder, seen, engine,
                 target, owner, badClose, badRefusal, children>>

Die(l) ==
  /\ pc[l] \in {"wait", "running"}
  /\ pc' = [pc EXCEPT ![l] = "dead"]
  /\ UNCHANGED <<led, cur, stamp, tries, used, pending, answer, holder, seen,
                 engine, target, owner, badClose, badRefusal, children>>

(* --- child CLAIMs of a running lane ------------------------------------- *)

Child(l, s) ==
  /\ pc[l] = "running" /\ children < MaxChild /\ Room /\ holder = NoReq
  /\ led' = Append(led, [kind |-> "claim", run |-> NoRun, stamp |-> s, named |-> 0, child |-> TRUE])
  /\ children' = children + 1
  /\ UNCHANGED <<pc, cur, stamp, tries, used, pending, answer, holder, seen, engine,
                 target, owner, badClose, badRefusal>>

\* The child's own closing row names no stamp; written while the child is newest.
ChildClose ==
  /\ Room /\ holder = NoReq /\ Len(led) > 0
  /\ IsClaim(led[Len(led)]) /\ led[Len(led)].child
  /\ \E s \in CloseStamps : led' = Append(led, CloseRow(NoRun, 0, s))
  /\ UNCHANGED <<pc, cur, stamp, tries, used, pending, answer, holder, seen, engine,
                 target, owner, badClose, badRefusal, children>>

(* --- --replace ---------------------------------------------------------- *)

Gone(o) == pc[o] = "dead"
EngineAbsent(r) == engine[r] # "live"

ReplaceBegin(l, r) ==
  /\ pc[l] = "idle" /\ r \in used /\ owner[r] # l
  /\ \E i \in TrueOpen(led) : led[i].run = r
  /\ target' = [target EXCEPT ![l] = r]
  /\ pc' = [pc EXCEPT ![l] = "read1"]
  /\ UNCHANGED <<led, cur, stamp, tries, used, pending, answer, holder, seen, engine,
                 owner, badClose, badRefusal, children>>

Read1(l) ==
  LET r == target[l] IN
  /\ pc[l] = "read1"
  /\ CASE Mutation = "replace_without_launcher_read" -> TRUE
       [] Mutation = "reads_swapped" -> EngineAbsent(r)
       [] OTHER -> Gone(owner[r])
  /\ pc' = [pc EXCEPT ![l] = "read2"]
  /\ UNCHANGED <<led, cur, stamp, tries, used, pending, answer, holder, seen, engine,
                 target, owner, badClose, badRefusal, children>>

Read2(l) ==
  LET r == target[l] IN
  /\ pc[l] = "read2"
  /\ CASE Mutation = "replace_without_engine_read" -> TRUE
       [] Mutation = "reads_swapped" -> Gone(owner[r])
       [] OTHER -> EngineAbsent(r)
  /\ pc' = [pc EXCEPT ![l] = "write"]
  /\ UNCHANGED <<led, cur, stamp, tries, used, pending, answer, holder, seen, engine,
                 target, owner, badClose, badRefusal, children>>

ReplaceWrite(l) ==
  LET r == target[l] IN
  /\ pc[l] = "write" /\ Room /\ holder = NoReq
  /\ \E s \in CloseStamps : led' = Append(led, CloseRow(r, stamp[r], s))
  /\ badClose' = (badClose \/ ~Gone(owner[r]) \/ ~EngineAbsent(r))
  /\ pc' = [pc EXCEPT ![l] = "idle"]
  /\ UNCHANGED <<cur, stamp, tries, used, pending, answer, holder, seen, engine,
                 target, owner, badRefusal, children>>

(* --- the append boundary ------------------------------------------------ *)

\* A request already answered keeps its answer: it is never judged again.
Take(q) ==
  /\ q \in pending /\ holder = NoReq /\ answer[q] = "none"
  /\ holder' = q
  /\ IF Mutation = "decide_before_lock" THEN UNCHANGED seen ELSE seen' = <<"live">>
  /\ UNCHANGED <<led, pc, cur, stamp, tries, used, pending, answer, engine, target,
                 owner, badClose, badRefusal, children>>

\* The planted version that reads before the lock: a second request may read too.
EarlyRead(q) ==
  /\ Mutation = "decide_before_lock"
  /\ q \in pending /\ answer[q] = "none" /\ seen = <<>>
  /\ seen' = <<"early", q, Believed(led, q[1]) = {}>>
  /\ UNCHANGED <<led, pc, cur, stamp, tries, used, pending, answer, holder, engine,
                 target, owner, badClose, badRefusal, children>>

FailoverExempt(q) ==
  /\ Mutation = "failover_not_judged"
  /\ \E o \in used \ {q[1]} : owner[o] = owner[q[1]]

Admit(q, readable) ==
  \/ FailoverExempt(q)
  \/ /\ Mutation = "unreadable_accepted" /\ ~readable
  \/ /\ readable
     /\ IF Mutation = "decide_before_lock" /\ seen # <<>> /\ seen[2] = q
          THEN seen[3]
          ELSE Believed(led, q[1]) = {}

Decide(readable) ==
  LET q == holder IN
  /\ q # NoReq /\ answer[q] = "none"
  /\ IF Admit(q, readable)
       THEN /\ Room
            /\ led' = Append(led, [kind |-> "claim", run |-> q[1], stamp |-> stamp[q[1]],
                                   named |-> 0, child |-> FALSE])
            /\ answer' = [answer EXCEPT ![q] = "accept"]
            /\ UNCHANGED badRefusal
       ELSE /\ led' = led
            /\ answer' = [answer EXCEPT ![q] = IF readable THEN "refuse" ELSE Unread]
            /\ badRefusal' = (badRefusal \/ (readable /\ TrueOpen(led) = {}))
  /\ holder' = NoReq
  /\ pending' = pending \ {q}
  /\ seen' = IF Mutation = "decide_before_lock" /\ seen # <<>> /\ seen[2] = q THEN <<>>
             ELSE IF Mutation = "decide_before_lock" THEN seen ELSE <<>>
  /\ UNCHANGED <<pc, cur, stamp, tries, used, engine, target, owner, badClose, badRefusal, children>>

Next ==
  \/ \E l \in Launchers, r \in Runs, s \in Stamps : Claim(l, r, s)
  \/ \E l \in Launchers : AskAgain(l) \/ Start(l) \/ GiveUp(l) \/ Die(l)
                          \/ Read1(l) \/ Read2(l) \/ ReplaceWrite(l)
  \/ \E l \in Launchers, b \in BOOLEAN : CloseOwn(l, b)
  \/ \E l \in Launchers, s \in Stamps : Child(l, s)
  \/ \E l \in Launchers, r \in Runs : ReplaceBegin(l, r)
  \/ \E r \in Runs : EngineExit(r)
  \/ ChildClose
  \/ \E q \in Reqs : Take(q) \/ EarlyRead(q)
  \/ \E b \in BOOLEAN : Decide(b)

Spec == Init /\ [][Next]_vars

(* --- the invariants ----------------------------------------------------- *)

TypeOK ==
  /\ Len(led) <= MaxRows
  /\ \A r \in Runs : engine[r] \in {"none", "live", "ended"}

\* The promise: never two open runner CLAIMs of the name.
NoSecondOpen == Cardinality(TrueOpen(led)) <= 1

StoredClaim(r) == \E i \in RunnerClaims(led) : led[i].run = r

\* An engine exists only on a stored CLAIM of its own run.
EngineNeedsItsClaim == \A r \in Runs : engine[r] # "none" => StoredClaim(r)

\* A live engine's CLAIM stays open: no replacement, and no successor's twin
\* stamp, closes it.
LiveEngineStaysOpen ==
  \A r \in Runs : engine[r] = "live" => \E i \in TrueOpen(led) : led[i].run = r

ReplaceOnlyTheGone == ~badClose

\* A refusal means something was open: a freed name can be started again.
RefusalHasCause == ~badRefusal

(* --- witnesses: each must be violated, which shows the state is reached -- *)

NeverStartsAfterAClose ==
  ~\E i, j \in RunnerClaims(led) : i < j /\ led[j].run \in Runs /\ engine[led[j].run] = "live"
NeverReplacedAndStarted ==
  ~\E l \in Launchers, r \in Runs :
      /\ target[l] = r /\ pc[l] = "running" /\ pc[owner[r]] = "dead"
NeverFailoverStarts ==
  ~\E a, b \in Runs : a # b /\ owner[a] = owner[b] /\ engine[a] = "ended" /\ engine[b] = "live"
NeverRefused == \A q \in Reqs : answer[q] # "refuse"
NeverDeadWithLiveEngine ==
  ~\E r \in Runs : engine[r] = "live" /\ pc[owner[r]] = "dead"
NeverChildWhileOpen == ~\E i \in 1..Len(led) : IsClaim(led[i]) /\ led[i].child

=================================================================================
