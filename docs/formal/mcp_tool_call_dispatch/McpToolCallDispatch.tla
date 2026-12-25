---- MODULE McpToolCallDispatch ----
\* One admitted tools/call on the MCP server: it publishes a command, then ends in exactly
\* one result (completed reply, failed reply, or timeout). A reply that arrives after the
\* call ended finds no pending entry and is dropped. A re-registered topic retires the old
\* route: it takes no new call and closes once its in-flight calls end.
EXTENDS Naturals, FiniteSets

CONSTANTS Calls, Routes

VARIABLES state, results, route, routeState, replyOnBus

vars == <<state, results, route, routeState, replyOnBus>>

\* state: "idle" (not admitted), "pending", "done"
\* results[c]: number of results the caller got for c
\* route[c]: the route c was published on
\* routeState[r]: "none", "current", "retired", "closed"
\* replyOnBus[c]: a reply for c is on the bus (may arrive late)

TypeOK ==
    /\ state \in [Calls -> {"idle", "pending", "done"}]
    /\ results \in [Calls -> 0..2]
    /\ route \in [Calls -> Routes \cup {"none"}]
    /\ routeState \in [Routes -> {"none", "current", "retired", "closed"}]
    /\ replyOnBus \in [Calls -> BOOLEAN]

Init ==
    /\ state = [c \in Calls |-> "idle"]
    /\ results = [c \in Calls |-> 0]
    /\ route = [c \in Calls |-> "none"]
    /\ routeState = [r \in Routes |-> "none"]
    /\ replyOnBus = [c \in Calls |-> FALSE]

CurrentRoutes == {r \in Routes : routeState[r] = "current"}

\* Open a route: only when no route is current (the old one was retired first).
OpenRoute(r) ==
    /\ routeState[r] = "none"
    /\ CurrentRoutes = {}
    /\ routeState' = [routeState EXCEPT ![r] = "current"]
    /\ UNCHANGED <<state, results, route, replyOnBus>>

\* Admit and publish: re-read admission, take the one current route.
Admit(c, r) ==
    /\ state[c] = "idle"
    /\ routeState[r] = "current"
    /\ state' = [state EXCEPT ![c] = "pending"]
    /\ route' = [route EXCEPT ![c] = r]
    /\ UNCHANGED <<results, routeState, replyOnBus>>

\* The owning node answers (completed or failed topic, one reply per call).
NodeReplies(c) ==
    /\ state[c] \in {"pending", "done"}
    /\ ~replyOnBus[c]
    /\ replyOnBus' = [replyOnBus EXCEPT ![c] = TRUE]
    /\ UNCHANGED <<state, results, route, routeState>>

\* The reply reaches a pending call: the one result.
Deliver(c) ==
    /\ replyOnBus[c]
    /\ state[c] = "pending"
    /\ state' = [state EXCEPT ![c] = "done"]
    /\ results' = [results EXCEPT ![c] = @ + 1]
    /\ UNCHANGED <<route, routeState, replyOnBus>>

\* The deadline passes with no reply: the one result.
Timeout(c) ==
    /\ state[c] = "pending"
    /\ state' = [state EXCEPT ![c] = "done"]
    /\ results' = [results EXCEPT ![c] = @ + 1]
    /\ UNCHANGED <<route, routeState, replyOnBus>>

\* A reply for an ended call is dropped.
DropLate(c) ==
    /\ replyOnBus[c]
    /\ state[c] = "done"
    /\ replyOnBus' = [replyOnBus EXCEPT ![c] = FALSE]
    /\ UNCHANGED <<state, results, route, routeState>>

\* A changed topic (or a withdrawn row) retires the current route.
Retire(r) ==
    /\ routeState[r] = "current"
    /\ routeState' = [routeState EXCEPT ![r] = "retired"]
    /\ UNCHANGED <<state, results, route, replyOnBus>>

\* A retired route closes once none of its calls is in flight.
Close(r) ==
    /\ routeState[r] = "retired"
    /\ \A c \in Calls : route[c] = r => state[c] = "done"
    /\ routeState' = [routeState EXCEPT ![r] = "closed"]
    /\ UNCHANGED <<state, results, route, replyOnBus>>

Next ==
    \/ \E r \in Routes : OpenRoute(r) \/ Retire(r) \/ Close(r)
    \/ \E c \in Calls : \E r \in Routes : Admit(c, r)
    \/ \E c \in Calls : NodeReplies(c) \/ Deliver(c) \/ Timeout(c) \/ DropLate(c)

Spec == Init /\ [][Next]_vars /\ \A c \in Calls : WF_vars(Timeout(c))

\* Each admitted call ends in exactly one result.
AtMostOneResult == \A c \in Calls : results[c] <= 1
DoneHasOneResult == \A c \in Calls : state[c] = "done" => results[c] = 1
NoResultBeforeAdmit == \A c \in Calls : state[c] = "idle" => results[c] = 0
\* A late reply never counts: results stay at one after done.
OneRouteTakesNewCalls == Cardinality(CurrentRoutes) <= 1
\* An in-flight call is never on a closed route.
NoPendingOnClosedRoute ==
    \A c \in Calls : state[c] = "pending" => routeState[route[c]] # "closed"

Safety == AtMostOneResult /\ DoneHasOneResult /\ NoResultBeforeAdmit
          /\ OneRouteTakesNewCalls /\ NoPendingOnClosedRoute

\* Every admitted call ends.
EveryAdmittedCallEnds == \A c \in Calls : (state[c] = "pending") ~> (state[c] = "done")
====
