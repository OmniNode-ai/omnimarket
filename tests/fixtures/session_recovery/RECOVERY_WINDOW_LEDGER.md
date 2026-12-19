# Fixture ledger for the recovery block: window 2026-10-29T06:00:00Z to 2026-10-29T12:00:00Z, session lane sess-a. Every value is fake.

2026-10-28T10:00:00Z | RULING | lane=sess-a | principal=fixture-member-a-dev | ticket=OMN-9000001 | question=Before the window | kind=decision | "stale ruling before the window" | ruling that predates the window
2026-10-28T20:00:00Z | HOLD | lane=lane-old | principal=fixture-member-a-dev | id=2026-10-28T20:00:00Z-lane-old | to=all | ticket=OMN-9000011 | surface=fixture-surface-old | hold older than the window and never released
2026-10-28T20:05:00Z | HOLD | lane=lane-rel | principal=fixture-member-a-dev | id=2026-10-28T20:05:00Z-lane-rel | to=all | ticket=OMN-9000012 | surface=fixture-surface-rel | hold released inside the window
2026-10-29T07:00:00Z | RELEASE | lane=lane-rel | principal=fixture-member-a-dev | re=2026-10-28T20:05:00Z-lane-rel | ticket=OMN-9000012 | surface=fixture-surface-rel | result=PASS | restored=yes | released
2026-10-29T07:10:00Z | HOLD | lane=lane-exp | principal=fixture-member-a-dev | id=2026-10-29T07:10:00Z-lane-exp | to=all | ticket=OMN-9000013 | surface=fixture-surface-exp | until=2026-10-29T08:00:00Z | timed hold that expired before the as-of time
2026-10-29T07:20:00Z | HOLD | lane=lane-live | principal=fixture-member-a-dev | id=2026-10-29T07:20:00Z-lane-live | to=all | ticket=OMN-9000014 | surface=fixture-surface-live | hold in force
2026-10-29T07:30:00Z | RULING | lane=sess-a | principal=fixture-member-a-dev | ticket=OMN-9000001 | question=Plain ruling | kind=decision | "keep the plain ruling" | ruling in force
2026-10-29T07:31:00Z | RULING | lane=sess-a | principal=fixture-member-a-dev | ticket=OMN-9000001 | question=Ruling that is replaced | kind=decision | "first answer" | ruling superseded below
2026-10-29T07:40:00Z | RULING | lane=sess-a | principal=fixture-member-a-dev | ticket=OMN-9000001 | question=Ruling that replaces | kind=decision | supersedes=2026-10-29T07:31:00Z | "second answer" | ruling that supersedes the one before
2026-10-29T07:50:00Z | RULING | lane=sess-a | principal=fixture-member-a-dev | ticket=OMN-9000001 | question=Ruling that is amended | kind=decision | "base answer" | ruling that is amended below
2026-10-29T07:55:00Z | RULING | lane=sess-a | principal=fixture-member-a-dev | ticket=OMN-9000001 | question=Amendment | kind=decision | amends=2026-10-29T07:50:00Z | "amended wording" | amendment of the ruling above
2026-10-29T08:00:00Z | OPERATOR-CONSENT | lane=sess-a | principal=fixture-member-a-dev | ticket=OMN-9000001 | "yes fixture consent" | APPROVED SCOPE: fixture scope | OUT OF SCOPE: everything else
2026-10-29T08:10:00Z | MSG | from=lane-a | principal=fixture-member-a-dev | id=2026-10-29T08:10:00Z-lane-a | to=operator | ticket=OMN-9000003 | question="open fixture question for the operator?" | the question stays open
2026-10-29T08:11:00Z | MSG | from=lane-a | principal=fixture-member-a-dev | id=2026-10-29T08:11:00Z-lane-a | to=operator | ticket=OMN-9000003 | question="answered fixture question?" | the question is answered below
2026-10-29T08:12:00Z | ACK | from=sess-a | principal=fixture-member-a-dev | to=lane-a | id=2026-10-29T08:12:00Z-sess-a | re=2026-10-29T08:11:00Z-lane-a | ticket=OMN-9000003 | answered
2026-10-29T08:20:00Z | CLAIM | lane=lane-open | principal=fixture-member-a-dev | actor=claude:fixture | ticket=OMN-9000015 | worktree=none | scope=open claim that is discretionary
2026-10-29T08:21:00Z | CLAIM | lane=lane-shut | principal=fixture-member-a-dev | actor=claude:fixture | ticket=OMN-9000016 | worktree=none | scope=claim closed below
2026-10-29T08:22:00Z | TERMINAL | lane=lane-shut | principal=fixture-member-a-dev | closes-CLAIM=2026-10-29T08:21:00Z-lane-shut | ticket=OMN-9000016 | outcome=landed | delegation=na:fixture | closed
