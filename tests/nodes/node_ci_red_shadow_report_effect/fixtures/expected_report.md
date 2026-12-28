# Red-check shadow report 2026-12-05

- eligible attempts: 6
- agreed: 2, disagreed: 1, pending: 1, refused: 1, no prediction: 1
- agreement (all compared rows): 2/3 (66.7%)
- coverage (confident over eligible): 3/6 (50.0%)
- agreement on confident rows: 1/2 (50.0%)
- resolved accuracy on confident rows: 2/2 (100.0%)
- latency ms: p50 300, max 5000, over 5 records

## Agreement by controller class

| class | compared | agreed |
|---|---|---|
| shared_cause | 1 | 1 |
| flaky_or_base | 0 | 0 |
| real_failure | 2 | 1 |

## Refusals

- endpoint_timeout: 1

## Would have changed

- example-org/example-repo#2 `tests` job 20 attempt 1: model flaky_or_base, controller real_failure, resolved flaky_or_base (https://code.example.invalid/example-org/example-repo/pull/2/commits/0000000000000000000000000000000000000002)

## Rows

| attempt | decider | predicted | controller | resolved | confident | status |
|---|---|---|---|---|---|---|
| example-org/example-repo#1 `tests` job 10 attempt 1 | model | real_failure | real_failure | real_failure | yes | agreed |
| example-org/example-repo#2 `tests` job 20 attempt 1 | model | flaky_or_base | real_failure | flaky_or_base | yes | disagreed |
| example-org/example-repo#3 `tests` job 30 attempt 1 | model | shared_cause | shared_cause | - | no | agreed |
| example-org/example-repo#4 `tests` job 40 attempt 1 | model | flaky_or_base | - | - | yes | pending |
| example-org/example-repo#5 `tests` job 50 attempt 1 | refused | - | real_failure | - | no | refused |
| example-org/example-repo#6 `tests` job 60 attempt 1 | none | - | flaky_or_base | - | no | no_prediction |
