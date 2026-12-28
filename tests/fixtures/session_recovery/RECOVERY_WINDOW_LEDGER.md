# Fixture ledger for the session recovery block: a window opening 2026-12-18T08:00:00Z, read at 2026-12-19T08:00:00Z. Every value is fake.

2026-12-01T08:00:00Z | HOLD | lane=lane-h | principal=fixture-op-dev | id=2026-12-01T08:00:00Z-lane-h | to=all | ticket=OMN-9000001 | surface=fixture-old-surface | old hold, still in force, older than the window
2026-12-18T09:00:00Z | HOLD | lane=lane-h | principal=fixture-op-dev | id=2026-12-18T09:00:00Z-lane-h | to=all | ticket=OMN-9000001 | surface=fixture-released-surface | hold released inside the window
2026-12-18T09:30:00Z | HOLD | lane=lane-h | principal=fixture-op-dev | id=2026-12-18T09:30:00Z-lane-h | to=all | ticket=OMN-9000001 | surface=fixture-timed-surface | until=2026-12-18T20:00:00Z | timed hold, expired before the read
2026-12-18T10:00:00Z | RELEASE | lane=lane-h | principal=fixture-op-dev | re=2026-12-18T09:00:00Z-lane-h | released
2026-12-18T11:00:00Z | RULING | lane=lane-r | principal=fixture-op-dev | ticket=OMN-9000002 | question=First question | kind=decision | "first answer, later superseded" | superseded below
2026-12-18T12:00:00Z | RULING | lane=lane-r | principal=fixture-op-dev | ticket=OMN-9000002 | question=Second question | kind=decision | supersedes=2026-12-18T11:00:00Z | "second answer, in force" | supersedes the first
2026-12-18T12:30:00Z | RULING | lane=lane-r | principal=fixture-op-dev | ticket=OMN-9000002 | question=Second question amended | kind=decision | amends=2026-12-18T12:00:00Z | "amendment of the second answer" | amends the second
2026-12-18T13:00:00Z | MSG | lane=lane-s | principal=fixture-op-dev | id=2026-12-18T13:00:00Z-lane-s | to=operator | ticket=OMN-9000003 | question=Which option stays open? | open question to the operator
2026-12-18T13:10:00Z | MSG | lane=lane-s | principal=fixture-op-dev | id=2026-12-18T13:10:00Z-lane-s | to=operator | ticket=OMN-9000003 | question=Which option was answered? | answered question to the operator
2026-12-18T13:20:00Z | ACK | lane=operator | principal=fixture-op-dev | re=2026-12-18T13:10:00Z-lane-s | answered
2026-12-18T14:00:00Z | HOLD | lane=lane-h | principal=fixture-op-dev | id=2026-12-18T14:00:00Z-lane-h | to=all | ticket=OMN-9000001 | surface=fixture-live-surface | hold in force inside the window
2026-12-18T15:00:00Z | OPERATOR-CONSENT | lane=lane-c | principal=fixture-op-dev | ticket=OMN-9000004 | scope=fixture consent in force | in-scope=fixture-a | out-of-scope=fixture-b | "consent in force"
2026-12-18T15:30:00Z | OPERATOR-CONSENT | lane=lane-c | principal=fixture-op-dev | ticket=OMN-9000004 | scope=fixture consent superseded | in-scope=fixture-a | out-of-scope=fixture-b | "consent later superseded"
2026-12-18T16:00:00Z | OPERATOR-CONSENT | lane=lane-c | principal=fixture-op-dev | ticket=OMN-9000004 | scope=fixture consent replacing | in-scope=fixture-a | out-of-scope=fixture-b | supersedes=2026-12-18T15:30:00Z | "consent replacing the earlier one"
2026-12-18T17:00:00Z | CLAIM | lane=lane-x | principal=fixture-op-dev | actor=claude:fixture | ticket=OMN-9000005 | worktree=none | scope=open claim, discretionary
2026-12-18T17:05:00Z | CLAIM | lane=lane-y | principal=fixture-op-dev | actor=claude:fixture | ticket=OMN-9000006 | worktree=none | scope=claim closed below
2026-12-18T17:30:00Z | TERMINAL | lane=lane-y | principal=fixture-op-dev | closes-CLAIM=2026-12-18T17:05:00Z-lane-y | ticket=OMN-9000006 | outcome=landed | delegation=na:fixture | closed
