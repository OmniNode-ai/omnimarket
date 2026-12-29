-------------------------- MODULE ClaimSendOnce --------------------------
(* One claim, one request. Adapts design B of consume_once/ConsumeOnce.tla: *)
(* a mark is written in one atomic step BEFORE the act that cannot be       *)
(* undone, and whoever finds the mark without an outcome does not act again. *)
(* It is a separate module, not a TLA+ EXTENDS of that one.                 *)
(*                                                                          *)
(* The store holds one ticket's entry with a revision. state: granted,      *)
(* claimed, sending, used. "withdrawn" is inList = FALSE and "expired" is   *)
(* expired = TRUE. "unknown" is sending with no call left that will settle. *)
(* Calls are dispatch calls (two workflow servers, or two identical calls). *)
(* A call mints its own write id (call, incarnation). Mutations named       *)
(* shared_wid* make identical calls carry one write id instead.             *)
EXTENDS Naturals, FiniteSets

CONSTANTS Calls, MaxGrant, MaxRestart, MaxStale, Mutation

VARIABLES rev, state, inList, expired, gen, grants, applied, replies,
          pc, seen, held, right, port, marked, restarts, stales, badCommit, inc, lateRight

vars == <<rev, state, inList, expired, gen, grants, applied, replies,
          pc, seen, held, right, port, marked, restarts, stales, badCommit, inc, lateRight>>

Shared == Mutation \in {"shared_wid_late", "shared_wid_bound", "accept_replay"}
Wid(c) == IF Shared THEN <<"shared", held[c]>> ELSE <<c, inc[c]>>

Gens == 1..MaxGrant

Init ==
  /\ rev = 1 /\ state = "granted" /\ inList = TRUE /\ expired = FALSE
  /\ gen = 0 /\ grants = 1 /\ applied = {} /\ replies = {}
  /\ pc = [c \in Calls |-> "idle"] /\ seen = [c \in Calls |-> 0]
  /\ held = [c \in Calls |-> 0] /\ right = [c \in Calls |-> FALSE]
  /\ port = [g \in Gens |-> 0] /\ marked = {}
  /\ restarts = 0 /\ stales = 0 /\ badCommit = FALSE
  /\ inc = [c \in Calls |-> 0] /\ lateRight = FALSE

\* The starter's claim commit: granted -> claimed, a new claim generation.
Claim ==
  /\ state = "granted" /\ inList /\ ~expired /\ gen < MaxGrant
  /\ state' = "claimed" /\ gen' = gen + 1 /\ rev' = rev + 1
  /\ UNCHANGED <<lateRight, inc, inList, expired, grants, applied, replies, pc, seen, held,
                 right, port, marked, restarts, stales, badCommit>>

\* The operator: a withdrawal (entry kept), a new grant for the same ticket, expiry.
Withdraw ==
  /\ inList /\ inList' = FALSE /\ rev' = rev + 1
  /\ UNCHANGED <<lateRight, inc, state, expired, gen, grants, applied, replies, pc, seen,
                 held, right, port, marked, restarts, stales, badCommit>>
NewGrant ==
  /\ grants < MaxGrant /\ state # "granted"
  /\ state' = "granted" /\ inList' = TRUE /\ expired' = FALSE
  /\ grants' = grants + 1 /\ rev' = rev + 1
  /\ UNCHANGED <<lateRight, inc, gen, applied, replies, pc, seen, held, right, port, marked,
                 restarts, stales, badCommit>>
Expire ==
  /\ ~expired /\ expired' = TRUE
  /\ UNCHANGED <<lateRight, inc, rev, state, inList, gen, grants, applied, replies, pc, seen,
                 held, right, port, marked, restarts, stales, badCommit>>

\* A late write of an older grant: based on revision 1.
StaleWrite ==
  /\ stales < MaxStale /\ stales' = stales + 1
  /\ IF rev = 1 \/ Mutation = "no_revision"
       THEN /\ state' = "granted" /\ rev' = rev + 1
       ELSE UNCHANGED <<lateRight, inc, state, rev>>
  /\ UNCHANGED <<lateRight, inc, inList, expired, gen, grants, applied, replies, pc, seen,
                 held, right, port, marked, restarts, badCommit>>

\* A call holds the claim of the newest generation it was started with.
Read(c) ==
  /\ pc[c] = "idle" /\ gen > 0
  /\ \E g \in 1..gen :
       IF state = "claimed" /\ inList /\ ~expired
          /\ (g = gen \/ Mutation = "any_claim")
         THEN /\ pc' = [pc EXCEPT ![c] =
                          IF Mutation = "mark_after_send" THEN "send_first" ELSE "read"]
              /\ seen' = [seen EXCEPT ![c] = rev]
              /\ held' = [held EXCEPT ![c] = g]
         ELSE /\ pc' = [pc EXCEPT ![c] = "done"] /\ UNCHANGED <<seen, held>>
  /\ UNCHANGED <<lateRight, inc, rev, state, inList, expired, gen, grants, applied, replies,
                 right, port, marked, restarts, stales, badCommit>>

\* Mutation only: the request leaves before SENDING is written.
SendFirst(c) ==
  /\ pc[c] = "send_first"
  /\ port' = [port EXCEPT ![held[c]] = @ + 1]
  /\ pc' = [pc EXCEPT ![c] = "read"]
  /\ UNCHANGED <<lateRight, inc, rev, state, inList, expired, gen, grants, applied, replies,
                 seen, held, right, marked, restarts, stales, badCommit>>

\* The store: compare-and-write claimed -> sending under write id held[c].
Write(c) ==
  /\ pc[c] = "read"
  /\ pc' = [pc EXCEPT ![c] = "wait"]
  /\ IF Wid(c) \in applied
       THEN /\ replies' = replies \cup {<<c, Wid(c), "replayed">>}
            /\ UNCHANGED <<rev, state, applied, marked, badCommit>>
       ELSE IF rev = seen[c] \/ Mutation = "no_revision"
         THEN /\ state' = "sending" /\ rev' = rev + 1
              /\ applied' = applied \cup {Wid(c)}
              /\ marked' = marked \cup {held[c]}
              /\ badCommit' = (badCommit \/ ~inList)
              /\ replies' = replies \cup {<<c, Wid(c), "fresh">>}
         ELSE /\ replies' = replies \cup {<<c, Wid(c), "conflict">>}
              /\ UNCHANGED <<rev, state, applied, marked, badCommit>>
  /\ UNCHANGED <<lateRight, inc, inList, expired, gen, grants, seen, held, right, port,
                 restarts, stales>>

\* An answer arrives. Answers stay in the set, so they may be doubled or late.
\* A call takes only an answer for its own write while it waits for one.
Answer(c) ==
  /\ pc[c] = "wait"
  /\ \E a \in replies :
       /\ a[1] = c /\ a[2] = Wid(c)
       /\ IF a[3] = "fresh" \/ (a[3] = "replayed" /\ Mutation = "accept_replay")
            THEN /\ right' = [right EXCEPT ![c] = TRUE]
                 /\ pc' = [pc EXCEPT ![c] = "check"]
            ELSE /\ pc' = [pc EXCEPT ![c] = "done"] /\ UNCHANGED right
  /\ UNCHANGED <<lateRight, inc, rev, state, inList, expired, gen, grants, applied, replies,
                 seen, held, port, marked, restarts, stales, badCommit>>

\* The time is checked again after the commit: past the end, nothing is sent.
Check(c) ==
  /\ pc[c] = "check"
  /\ IF expired /\ Mutation # "no_expiry_check"
       THEN /\ pc' = [pc EXCEPT ![c] = "done"] /\ right' = [right EXCEPT ![c] = FALSE]
            /\ UNCHANGED lateRight
       ELSE /\ pc' = [pc EXCEPT ![c] = "send"] /\ lateRight' = (lateRight \/ expired)
            /\ UNCHANGED right
  /\ UNCHANGED <<inc, rev, state, inList, expired, gen, grants, applied, replies,
                 seen, held, port, marked, restarts, stales, badCommit>>

\* The starter marks a claim that sent nothing as used (mark_claim_used).
MarkUsed ==
  /\ state = "claimed" /\ state' = "used" /\ rev' = rev + 1
  /\ UNCHANGED <<lateRight, inc, inList, expired, gen, grants, applied, replies, pc,
                 seen, held, right, port, marked, restarts, stales, badCommit>>

\* The store's answer is lost: the claim stays as written; this call ends.
LostStoreAnswer(c) ==
  /\ pc[c] = "wait" /\ pc' = [pc EXCEPT ![c] = "done"]
  /\ UNCHANGED <<lateRight, inc, rev, state, inList, expired, gen, grants, applied, replies,
                 seen, held, right, port, marked, restarts, stales, badCommit>>

\* The one request. It uses the right up.
Send(c) ==
  /\ pc[c] = "send" /\ right[c]
  /\ port' = [port EXCEPT ![held[c]] = @ + 1]
  /\ right' = [right EXCEPT ![c] = FALSE]
  /\ pc' = [pc EXCEPT ![c] = "sent"]
  /\ UNCHANGED <<lateRight, inc, rev, state, inList, expired, gen, grants, applied, replies,
                 seen, held, marked, restarts, stales, badCommit>>

\* Mutation only: the transport below sends the same request again.
Retry(c) ==
  /\ Mutation = "transport_retry" /\ pc[c] = "sent" /\ port[held[c]] < 3
  /\ port' = [port EXCEPT ![held[c]] = @ + 1]
  /\ UNCHANGED <<lateRight, inc, rev, state, inList, expired, gen, grants, applied, replies,
                 pc, seen, held, right, marked, restarts, stales, badCommit>>

\* The ticket system answers: sending -> used. Or the answer is lost.
Settle(c) ==
  /\ pc[c] = "sent" /\ pc' = [pc EXCEPT ![c] = "done"]
  /\ IF state = "sending" /\ held[c] = gen
       THEN state' = "used" /\ rev' = rev + 1
       ELSE UNCHANGED <<lateRight, inc, state, rev>>
  /\ UNCHANGED <<lateRight, inc, inList, expired, gen, grants, applied, replies, seen, held,
                 right, port, marked, restarts, stales, badCommit>>
LostTicketAnswer(c) ==
  /\ pc[c] = "sent" /\ pc' = [pc EXCEPT ![c] = "done"]
  /\ UNCHANGED <<lateRight, inc, rev, state, inList, expired, gen, grants, applied, replies,
                 seen, held, right, port, marked, restarts, stales, badCommit>>

\* A death, a reset before the activity, or a new first attempt after deleted
\* history: everything in memory is gone and the call starts again.
Restart(c) ==
  /\ restarts < MaxRestart /\ pc[c] # "idle" /\ restarts' = restarts + 1
  /\ pc' = [pc EXCEPT ![c] = "idle"] /\ right' = [right EXCEPT ![c] = FALSE]
  /\ seen' = [seen EXCEPT ![c] = 0] /\ held' = [held EXCEPT ![c] = 0]
  /\ inc' = [inc EXCEPT ![c] = @ + 1]
  \* An answer is matched by write id, so a late one can reach a new first
  \* attempt that carries the same id. The bound variants drop it instead.
  /\ replies' = IF Mutation \in {"shared_wid_bound", "accept_replay"}
                  THEN {a \in replies : a[1] # c} ELSE replies
  /\ UNCHANGED <<lateRight, rev, state, inList, expired, gen, grants, applied, port,
                 marked, stales, badCommit>>

FreeByAge ==
  /\ Mutation = "free_by_age" /\ state = "sending"
  /\ state' = "claimed" /\ rev' = rev + 1
  /\ UNCHANGED <<lateRight, inc, inList, expired, gen, grants, applied, replies, pc, seen,
                 held, right, port, marked, restarts, stales, badCommit>>

Next ==
  \/ MarkUsed \/ Claim \/ Withdraw \/ NewGrant \/ Expire \/ StaleWrite \/ FreeByAge
  \/ \E c \in Calls : \/ Read(c) \/ SendFirst(c) \/ Write(c) \/ Answer(c)
                      \/ Check(c) \/ LostStoreAnswer(c) \/ Send(c) \/ Retry(c)
                      \/ Settle(c) \/ LostTicketAnswer(c) \/ Restart(c)

Spec == Init /\ [][Next]_vars

TypeOK ==
  /\ state \in {"granted", "claimed", "sending", "used"}
  /\ gen \in 0..MaxGrant

AtMostOneRequestPerGeneration == \A g \in Gens : port[g] <= 1
MarkBeforeSend == \A g \in Gens : port[g] > 0 => g \in marked
NoCommitOverWithdrawal == ~badCommit
\* Nothing is sent when the call already saw the grant's end after its commit.
NoSendSeenExpired == ~lateRight
\* SENDING and used leave only by a new grant; used never turns back to SENDING.
NoFallBack ==
  [][ /\ (state \in {"sending", "used"} /\ state' \notin {"sending", "used"})
           => grants' > grants
      /\ (state = "used" /\ state' = "sending") => grants' > grants ]_vars
\* Witness, expected to be violated: the model can send at all.
NeverSends == \A g \in Gens : port[g] = 0
==========================================================================
