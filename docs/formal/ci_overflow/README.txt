CiOverflow: the stored state of the test overflow
=================================================

The test overflow sends a CI job's tests to an outside runner when our own runners are backed
up. This directory holds a checked model of the state its reducer stores, written before the
reducer. It holds no product code.

Files
-----
CiOverflow.tla       the questions, the day count and the facts a reservation is checked
                     against (R3 to R13, O3, O6, M1 to M7)
CiOverflowLoad.tla   the folding of host readings (R1, R2, M4, M8)
Model*.cfg, Load.cfg the design: every knob TRUE
mut_*, load_mut_*    one broken version each: one knob set to FALSE
wit_*, load_wit_*    witnesses: an invariant saying a state is unreachable, which must fail
results/             one TLC output per config (last line exit=<code>) and SUMMARY.txt with the
                     sha256 of each model, config, output and of the checker jar

R1 to R13 are the reducer rules and O3, O6 the orchestrator rules of the accepted design.
M1 to M8 are the points of the agreed amendment. Stopping a run is not in the first version.

Run
---
  python3 tests/formal/ci_overflow_tlc.py

TLC 2.19 (tla2tools.jar v1.7.4, checked by sha256). The runner runs one config at a time with
-Xmx4g and 4 workers (HEAP and WORKERS override). TLA2TOOLS_JAR and JAVA name a local jar and
java. Run the whole matrix after changing a model or a config;
tests/formal/test_ci_overflow_state_model.py fails until the results match.

The steps
---------
Every event the reducer folds. "Between" is what the environment may do between this step
and the next, and the model lets it do.

event            reads                          writes                  between
---------------- ------------------------------ ----------------------- ---------------------------
asked            records, asked_floor           the new record; closes  deliver again or late, lose
                                                older ones of its job   the answer, prune, ask again
backlog_read     the record                     its backlog, once       lose, deliver again or late
decided          record, routed settings,       RESERVED or STAYED;     recover, silence, change
                 load, count, today             count                   terms, switch off, turn day
start_answered   record, today                  STARTED or GAVE_UP;     lose, deliver again or late,
                                                count                   crash writer before or after
                                                                        the request
runs_seen        record                         phase, own run          lose, bring an old status,
                                                                        bring another run
report_read      record                         ACCEPTED or GAVE_UP     lose, ask again
time_passed      records                        closes; prunes          lose (next window)
host_reported    load                           hosts, since, terms     any order, again, a clock
                                                                        ahead (CiOverflowLoad.tla)

Between the commit of RESERVED and the send of the command the environment may switch the
overflow off, deliver the command again, lose it, or let the deadline pass.

Steps of the rules the model leaves out, with the reason
  capacity of other hosts, ticks that open no window  they reach no reducer state
  O1's count of distinct run ids, the backlog title   made before the event is folded
  R1 pressure and load bars                           a reading is "over" or "idle" here
  R2 runner_hosts membership                          both model hosts are members
  R3 an event dated earlier than today                events carry no date; today only rises
  R4 a known id with other content                    changes nothing; answered "run here"
  R4 asked order differing from workflow run order    a question's number is both
  R6 COMPLETED dry run, answers without claim fields  both are "unknown"
  R7 a FAILURE conclusion                             folds as SUCCESS does (ENDED)
  R8 a cut artifact list                              changes nothing
  R10, R11 keep time and outside lifetime             any closed record may be pruned
  R12 prices and the two minute sums                  arithmetic, no part of a safety property
  R13 the "changed" flag and the "due" list           which messages are sent, not stored state
  M4 a changed day_limit, a changed hold              the limit is fixed; a longer hold is the
                                                      same as "no longer enough" (fresh = FALSE)
  M7 a question dated ahead of the event              refused before any record
  O6 job entry differing from the record's            as the switched-off case

Properties (CiOverflow.tla)
---------------------------
DayLimit                  never more reservations of a day than its limit, counted both in the
                          stored count and as starts that may have happened
CountCovers               the count never holds fewer places than starts that may have happened
OneCountedStart           one counted start for a question, also after pruning and asking again
OneRun                    the writer starts one run for a question
RefundOnlyProven          a place is given back once at most, and only for a proven refusal
RunHereNeverAccept        "run here" is never followed by "accept"
AcceptedIsOwn             an accepted report is the question's own run and attempt 1
AcceptedOnlyEnded         accept only for a run that ended
NoOldReading, NoOtherTerms, NoReserveWithoutBacklog, ReservedOnStoredReading, NoReserveLate,
NoReserveSwitchedOff, NoReserveOtherJob
                          a decision on an old reading, under other terms, without the stored
                          backlog, after the start limit, when switched off or for another job
                          never reserves
NoStartSwitchedOff, NoStartAfterExpiry
                          no run is started when switched off or after the command expired
ClosedStaysClosed         a closed question never opens again
EveryQuestionEnds         (progress) every open question closes
EveryRunEnds              (progress) every outside run is ended, by its own limit at the latest

Fairness for the two progress properties: the three limits of a question pass, the tick closes
what is over a limit, and every outside run ends by its own limit. Nothing is assumed about
messages: any may be lost. The answer to a job that keeps asking is read from the record, so it
is final once the record is closed.

The same deliveries in another order
------------------------------------
Equal, and checked: a look or tick delivered twice (RedeliveryChangesNothing); two looks at one
run in either order (SeenCommutes); a start answer that does not refuse against a look at the
run (StartAndSeenCommute); two new questions of one job (AsksCommute); a host event delivered
twice (RedeliveryChangesNothing in CiOverflowLoad.tla).

The order decides, by the rules:
  backlog readings        the first stored one stays, a failed one too (M2)
  two matching runs       the first seen is the question's own (R7, M5)
  a tick and a decision   or a look, a report: whichever commits first; a limit that closed the
                          record wins over the later event
  host events             one with an earlier "at" than the newest folded changes nothing (M4)
  a refusal and a close   see below

A refused start gives its place back at most once
-------------------------------------------------
R6 changes RESERVED only. When the record left RESERVED before the refusal arrives, the place
stays counted: asked, backlog, decided (RESERVED), writer refused (4xx), then a newer question,
a tick or a look closes the record, then start_answered REFUSED. Witness:
wit_NeverRefusedKeepsPlace. The design's R6 row 5 and M6 say the same.

Sizes and bounds
----------------
A behaviour may hold at most Budget disturbances (pruning, asking again, day turn, switch off,
load change, terms change, caller leaving, another run, a decision for another job). Lost,
repeated and late messages and lost answers are free and unlimited.

config               questions  limit  budget  disturbances
Model                2, one job   1      1     all
Model_two_questions  2, one job   1      2     prune, ask again, day, leave
Model_two_settings   2, one job   1      2     switch, load, terms, day, other job, leave
Model_two_runs       2, one job   1      2     twin, other path, attempt 2, prune
Model_progress       2, one job   1      1     all
Model_three          3, two jobs  2      1     day
Load                 2 hosts, 2 needed, reading age 1, time 0 to 3

Model_three sets Core = TRUE: only the steps that write or read the count (ask, backlog,
decide, the writer's send or 4xx, start answer, the three limits and the tick). The steps left
out never lower the count and never reserve.

Broken versions and witnesses run with the bounds of Model and Budget 2; those of the two
progress properties with no disturbance at all. State counts are in each
results/*.out.

What is not shown
-----------------
- Behaviours that need more disturbances than a config's budget, or a pair that no two-budget
  config holds together (for example pruning with a switched-off overflow).
- Three questions with runs, reports, pruning or changing settings.
- More than two hosts, or more than one change of terms or of load episode after another.
- A broken version shows that its named property fails. Where the same fault breaks another
  invariant that TLC meets first, the config leaves that one out; the test lists which.
- Amounts of money, the clock arithmetic at the boundaries (at the limit, one second after),
  the form of the id and the mapping of gateway rows. Those belong to the reducer's and the
  gateway's tests.
- The moment between the writer's last clock check and its call, and the time GitHub takes.
