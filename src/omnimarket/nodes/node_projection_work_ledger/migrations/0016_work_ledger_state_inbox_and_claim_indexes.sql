-- SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
-- SPDX-License-Identifier: MIT
-- =============================================================================
-- MIGRATION: work_ledger_state indexes for the windowed inbox and the lane claim (OMN-17427)
-- =============================================================================
-- The inbox point query lists the entries opened since a time that name a lane (or "all"), oldest first,
-- and the open-claims point query names one lane. Both read work_ledger_state through the one partial
-- index on (kind), so each read walked every open entry of its kind:
--   inbox         the open msg and hold entries, filtered by scope_to and ordered by opened_at;
--   open-claims   the open claim entries, filtered by lane.
-- opened_at is the inbox's ts: the window is a range of it, in the order the page reads, and the scope_to
-- list is filtered on the few entries of the window. (A GIN over the scope_to list was measured on the dev
-- store and the planner did not choose it, so it is not created.) The open-claims read pairs lane with
-- opened_at. The activity count of an open claim reads the lane's rows by (row_lane, row_ts).
-- =============================================================================

CREATE INDEX IF NOT EXISTS idx_work_ledger_state_open_inbox_ts
    ON omninode_internal.work_ledger_state (opened_at, entity_key)
    WHERE is_open AND kind IN ('msg', 'hold');

CREATE INDEX IF NOT EXISTS idx_work_ledger_state_open_lane
    ON omninode_internal.work_ledger_state (lane, opened_at)
    WHERE is_open;

CREATE INDEX IF NOT EXISTS idx_work_ledger_rows_lane_ts
    ON omninode_internal.work_ledger_rows (row_lane, row_ts);
