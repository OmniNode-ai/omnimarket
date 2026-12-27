PlacerGrant: a paused launcher cannot start the same job a second time
=====================================================================

It extends the finished model ../placer_start. That model allows one gap: a launcher that
marks, pauses, loses its lease and wakes after a takeover can still make the FIRST start.
PausedBefore.cfg shows it on the finished model, unchanged (expected: violated).
PausedAfter.cfg states the same sentence on this model (expected: holds).

The way chosen
--------------
A start grant owned by the queue, a fence at the target, and a rule on transitions.
1. Mark, revision, send number and consumed grant are ONE document; a grant is consumed by
   one compare-and-set, with owner, lease generation, send number, attempt, revision and
   the expiry read inside that write.
2. The target holds one slot per grant. The launcher takes it before the engine start; a
   successor revokes it. Both are the same atomic create, so exactly one wins.
3. While a consumed grant is undecided (slot free, or taken with no evidence of a start),
   no takeover, release, reset or new revision commits. Otherwise the line is held.

Why both. The grant alone cannot reach a launcher that already has its yes: between the
yes and the start it can pause for any time, and a last read before the start races again
(mut_last_read). A fence alone leaves a window between a takeover and the fence write in
which the old start still passes (mut_takeover_unrevoked). With the fence decided first,
the takeover commits only once the old launch can no longer start or is already seen.
It does not block everything: wit_revoked_then_settled revokes, takes over, releases,
starts once and settles.

NAMED ASSUMPTIONS, NOT DISCHARGED HERE
--------------------------------------
A-CAS       one atomic compare-and-set on the one document.
A-FENCE     the slot create at the target is atomic and durable; every engine start of an
            assigned job passes it; the start evidence is written only after the engine
            process exists.
A-DELIVERY  a start request is not invented. It may be delayed, lost or delivered more than
            once. Nothing about "once" is assumed here: the finished model's A-DELIVERY
            ("reaches a physical start at most once") is the rule under proof and is not used.
A-PATIENCE  (progress only) an undisturbed launch ends before the bounded reads run out.
A-FAIR      (progress only) enabled steps are eventually taken. The held-line check asks
            only that SOME placer takes each step (HeldFair).

A-CAS: what the document adds and what the queue's own model must show
--------------------------------------------------------------------
Added by the one document: the revision, the mark, the send number and the consumed grant
change under one version, so no edit or takeover can slip between a check and the grant.
Left for the queue's own model: that the store's write is that atomic step; that lease
generation and send number never go down or reset, through release, reopen, activate and a
restart; that expiry is read inside the critical section; that a takeover, release, reset
or edit of a line with a consumed grant commits only after the slot is decided. No
discharge is claimed.

Roads
-----
An assigned job takes one road: the engine start that asks for the grant and takes the
slot. Never given an assigned job: the cloud road, automatic overflow to it, a separate
resume, an inline run after a lost confirmation, a local run after a lost acknowledgment,
and any runner without the guard. A lost confirmation is its own step and holds.

Run
---
  TLA2TOOLS_JAR=<tla2tools.jar> python3 -m tests.formal.placer_grant_tlc [config ...]

java -Xmx4g, one config at a time, at most 4 workers, states on disk, 9 minute limit.
Select the tests with -k "placer_start_once and paused_launcher_is_excluded". The live test
is reported as skipped: not run, when the checker is absent.

Configs
-------
Model          lapse, restart, edit, killed launcher or lost message
Model_dup      duplicated delivery with lapse, edit and killed launcher (no restart)
Model_lost     lost confirmation, one attempt
Model_down     target unreachable
Model_wide     Model with four lease generations
live_*         progress, and two controls that must fail
mut_*          one knob changed, one rule broken; ctl_* (made by the runner) is the same
               environment and rule with the knob restored
mut_refuses_all  passes "never done", so it fails the undisturbed witness
wit_*          the state is reachable

Bounds (not operating limits): two placers, one line, three launcher processes, two sends,
three lease generations (four in Model_wide), two revisions, two attempts.

Not shown
---------
- A-CAS and A-FENCE. No code exists and nothing was compared with running code.
- A lease that only lapses, with no takeover, still holds (as in the finished model): a
  launcher holding a grant can start after the lapse while nobody has taken the line. That
  start is the only one. A successor closes it by revoking before it takes over.
- A slot taken with no evidence of a start holds the line until a receipt. A launcher
  killed there is never released by this model; how a person does it is not modelled.
- A resume inside a running engine process is not modelled.
- The observation and the read-before-mark step are the finished model's; not repeated.
- Each environment is checked apart. Duplicated delivery, lost confirmation and an
  unreachable target were not checked together.
- Model_wide with three sends, and Model_dup with a restart, did not finish within 9 minutes:
  not proven at those bounds.
- More placers, lines or launchers, two restarts, and clocks.
