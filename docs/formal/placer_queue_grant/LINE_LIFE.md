# The life of a queue line

This describes the checked model, not running code. Nothing here is built yet.

## States

| State | Means | Leaves it |
|---|---|---|
| open (released) | waiting; no one holds it | a placer takes it |
| leased | one placer holds it for a limited time | it sends, gives it back, or its time runs out |
| marked | the start was written down and sent | the launcher gets the one authority, or is refused |
| started | the authority was used at the host | the run writes its receipt |
| review | a person has to look | see below |
| done | its own receipt said "ok" | nothing |
| withdrawn | a person or check took it out | a person reopens it |

## Who may end a line, and on which proof

| Who | What happens | Proof needed |
|---|---|---|
| any placer holding it, also after a restart or takeover | done, or one more attempt, or review | the run's own receipt, matching the mark |
| the same, on a line already in review | the receipt is applied | the same receipt |
| a writer refusing, withdrawing, replacing or reopening | the line changes | the revision and send number it read, still current, and no standing start mark |
| a successor | the old authority ends for good | a revocation that wins at the host |
| every pass, once the authority is too old | it tries to revoke | the slot at the host is free |
| a person, one line at a time | the mark is dropped, the line stays in review | a reading, taken while the host answers, that no process of the run lives |

A claim, a wrapper's answer, an exit code and the age of a line end nothing.
A lease that runs out ends no authority.

A new text that arrives after the authority was given waits beside the running
one. When the old run's receipt is read, the old run is history and the new text
is open. Note: if the new text arrives after the authority but before the
program has started, the old text still starts.

## What a person sees when a line is held

Every finished pass lists the line with the moment it was first held and, when
known, that the program was seen starting and when. A pass that could not read
the queue says so instead of showing an empty list. A pass that found the line
changed while reading says it is incomplete.

A line can stay held when: the host cannot be read; a run died after taking its
slot (a person's audited exit ends it); the last allowed attempt failed (the line
stays in review with its receipt; no write releases it, because a release would
let the same attempt start twice).
