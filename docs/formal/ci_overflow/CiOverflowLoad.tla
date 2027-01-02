-------------------------- MODULE CiOverflowLoad --------------------------
(* The stored load of the test overflow: R1 and R2 with points M4 and M8   *)
(* of the agreed amendment.  CiOverflow.tla reads this state only through  *)
(* overtaxed_since, "enough hosts are fresh" and the terms.                *)
(*                                                                          *)
(* A host event is <<host, measured_at, at, terms>> plus the reading of    *)
(* that measurement.  Any event whose "at" is not in the future may be     *)
(* folded at any time, which covers delivery again, late and out of order. *)
(* A host clock may be one step ahead.  Every knob is TRUE in the design.  *)
EXTENDS Integers, FiniteSets

CONSTANTS
    T,            \* last time step
    Age,          \* the reading age
    MinHosts,     \* hosts that must be over together
    SeenMin,      \* M4: seen_at is the earlier of measured_at and at
    JudgedGuard,  \* M4: an event older than judged_at changes nothing
    Wipe,         \* M4: other terms empty the load
    KeepMeasured, \* M4: the greatest measured_at survives the wipe
    SilenceEnds,  \* R2: overtaxed_since starts anew after a silence
    NonNegative   \* M8: a negative age is not fresh

Hosts == {"a", "b"}
Time == 0..T
Meas == 0..(T + 1)
None == -1
NoEntry == [m |-> None, seen |-> None, over |-> FALSE, terms |-> 0]

VARIABLES
    now, switchAt,  \* the clock, and when the settings changed to terms 1
    reading,        \* what each measurement said: <<host, m>> -> over or unread
    hosts, maxm, since, judged, stTerms,  \* the stored load
    newest,         \* ghost: the greatest "at" of any folded event
    used,           \* ghost: the greatest measured_at that ever counted
    viol

store == <<hosts, maxm, since, judged, stTerms>>
vars == <<now, switchAt, reading, store, newest, used, viol>>

Init ==
    /\ now = 0 /\ switchAt = None
    /\ reading = [k \in Hosts \X Meas |-> "unread"]
    /\ hosts = [h \in Hosts |-> NoEntry]
    /\ maxm = [h \in Hosts |-> None]
    /\ since = None /\ judged = 0 /\ stTerms = 0
    /\ newest = 0
    /\ used = [h \in Hosts |-> None]
    /\ viol = {}

FreshAt(e, at) ==
    /\ e.m # None
    /\ at - e.seen <= Age
    /\ NonNegative => at - e.seen >= 0

Enough(hs, at) == Cardinality({h \in Hosts : hs[h].over /\ FreshAt(hs[h], at)}) >= MinHosts

Min(x, y) == IF x < y THEN x ELSE y

\* the fold of one host event on the stored load s
Fold(s, h, m, at, terms, over) ==
    IF (JudgedGuard /\ at < s.judged) \/ m > at + Age THEN s
    ELSE
      LET other == Wipe /\ terms # s.terms
          hs == IF other THEN [x \in Hosts |-> NoEntry] ELSE s.hosts
          sn == IF other THEN None ELSE s.since
          mm == IF other /\ ~KeepMeasured THEN [x \in Hosts |-> None] ELSE s.maxm
          j == IF at > s.judged THEN at ELSE s.judged
          seen == IF SeenMin THEN Min(m, at) ELSE m
          e == [m |-> m, seen |-> seen, over |-> over, terms |-> terms]
          hs2 == [hs EXCEPT ![h] = e]
          sn2 == IF Enough(hs2, at)
                 THEN IF sn # None /\ (~SilenceEnds \/ Enough(hs, at)) THEN sn ELSE at
                 ELSE None
      IN IF m <= mm[h]
         THEN [hosts |-> hs, maxm |-> mm, since |-> sn, judged |-> j, terms |-> terms]
         ELSE [hosts |-> hs2, maxm |-> [mm EXCEPT ![h] = m], since |-> sn2,
               judged |-> j, terms |-> terms]

Stored == [hosts |-> hosts, maxm |-> maxm, since |-> since, judged |-> judged,
           terms |-> stTerms]

TermsAt(at) == IF switchAt # None /\ at >= switchAt THEN 1 ELSE 0

Deliver(h, m, at, over) ==
    /\ reading[<<h, m>>] \in {"unread", over}
    /\ m <= at + 1
    /\ LET s == Stored
           n == Fold(s, h, m, at, TermsAt(at), over = "over")
           wiped == n.terms # s.terms
           taken == n.hosts[h] # s.hosts[h] /\ n.hosts[h].m # None
           before == IF wiped THEN [x \in Hosts |-> NoEntry] ELSE s.hosts
       IN
       /\ n # s
       /\ hosts' = n.hosts /\ maxm' = n.maxm /\ since' = n.since
       /\ judged' = n.judged /\ stTerms' = n.terms
       /\ newest' = IF at > newest /\ m <= at + Age THEN at ELSE newest
       /\ used' = IF taken /\ m > used[h] THEN [used EXCEPT ![h] = m] ELSE used
       /\ viol' = viol
             \cup (IF at < newest /\ <<n.hosts, n.since, n.terms>> # <<s.hosts, s.since, s.terms>>
                   THEN {"late"} ELSE {})
             \cup (IF taken /\ m <= used[h] THEN {"freshagain"} ELSE {})
             \cup (IF taken /\ n.since # None /\ s.since = n.since /\ n.since # at
                      /\ ~Enough(before, at)
                   THEN {"silence"} ELSE {})
    /\ reading' = [reading EXCEPT ![<<h, m>>] = over]
    /\ UNCHANGED <<now, switchAt>>

Tick == /\ now < T /\ now' = now + 1
        /\ UNCHANGED <<switchAt, reading, store, newest, used, viol>>

\* a changed setting: events received from now on carry terms 1
Switch == /\ switchAt = None /\ now < T /\ switchAt' = now + 1 /\ now' = now + 1
          /\ UNCHANGED <<reading, store, newest, used, viol>>

Next ==
    \/ Tick \/ Switch
    \/ \E h \in Hosts, m \in Meas, at \in 0..now, over \in {"over", "idle"} :
          Deliver(h, m, at, over)

Spec == Init /\ [][Next]_vars

--------------------------------------------------------------------------
TypeOK == since \in {None} \cup Time /\ judged \in Time /\ stTerms \in {0, 1}

NoFutureSeen == \A h \in Hosts : hosts[h].seen <= judged
LateChangesNothing == "late" \notin viol
NothingUnderOldTerms == \A h \in Hosts : hosts[h].m # None => hosts[h].terms = stTerms
NeverFreshAgain == "freshagain" \notin viol
SilenceRestarts == "silence" \notin viol
\* M8: the check at a commit at time d counts no host first seen after d
NoLaterHostCounts ==
    \A d \in Time, h \in Hosts : FreshAt(hosts[h], d) => hosts[h].seen <= d
\* the same event delivered twice leaves what one delivery left
RedeliveryChangesNothing ==
    \A h \in Hosts, m \in Meas, at \in 0..now :
        LET r == reading[<<h, m>>]
            once == Fold(Stored, h, m, at, TermsAt(at), r = "over")
        IN r # "unread" => Fold(once, h, m, at, TermsAt(at), r = "over") = once

(* witness *)
NeverOvertaxed == since = None
NeverRecoveredByTerms == ~(stTerms = 1 /\ \E h \in Hosts : maxm[h] # None /\ hosts[h].m = None)
=============================================================================
