Acceptance criteria of OMN-19609 as the ticket carried them when read at 2026-12-07T11:12:59Z. Verbatim; the contract pins each line by hash.

- [ ] AC1: the publisher refuses to publish a snapshot that is missing any row already committed on origin/main (ledger plus archive splits). -- falsifier: uv run pytest tests/test_ledger_publish.py -k refuses_a_snapshot_missing_a_committed_row
- [ ] AC2: a publish run leaves the shared tree's index and working tree byte-identical. -- falsifier: uv run pytest tests/test_ledger_publish.py -k leaves_the_shared_tree_untouched
- [ ] AC3: a run with nothing new to publish makes no commit and no GitHub write. -- falsifier: uv run pytest tests/test_ledger_publish.py -k nothing_new_is_a_noop
- [ ] AC4: the ai.omninode.ledger-publish launchd agent is loaded and has fired. -- falsifier: launchctl print gui/$(id -u)/ai.omninode.ledger-publish shows runs of 2 or more and its stdout log has a line from the last two hours
- [ ] AC5: the newest committed row on origin/main is under two hours old on two reads at least a day apart. -- falsifier: git fetch origin main and git show origin/main:docs/tracking/ROLLING_WORK_LEDGER.md piped to tail -1, read on two days
