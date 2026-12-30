-- SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
-- SPDX-License-Identifier: MIT
-- =============================================================================
-- MIGRATION: work_ledger_latest holds a pr subject (OMN-27462)
-- =============================================================================
-- A handoff or the freeze gate asks for one PR's newest CLAIM, TERMINAL, STATUS, MSG
-- or HOLD row. With a lane and a ticket as the only subjects it scanned a window of
-- rows for the pr= cell. A pr subject is one more key of the same table, read by the
-- primary key (subject_kind, subject, row_type), never by a window.
-- =============================================================================

ALTER TABLE omninode_internal.work_ledger_latest
    DROP CONSTRAINT IF EXISTS work_ledger_latest_subject_kind;
ALTER TABLE omninode_internal.work_ledger_latest
    ADD CONSTRAINT work_ledger_latest_subject_kind
    CHECK (subject_kind IN ('lane', 'ticket', 'pr'));

INSERT INTO omninode_internal.work_ledger_latest
    (subject_kind, subject, row_type, row_id, at, lane, ticket, pr, outcome, to_cell, projected_at)
SELECT DISTINCT ON (p.pr, r.row_type)
       'pr', p.pr, r.row_type, r.row_id, r.row_ts, r.row_lane,
       r.tickets ->> 0, p.pr,
       NULLIF(btrim(substring(split_part(r.raw_row, E'\n', 1) FROM '(?:^|\|)\s*outcome=([^|]*)')), ''),
       NULLIF(btrim(substring(split_part(r.raw_row, E'\n', 1) FROM '(?:^|\|)\s*to=([^|]*)')), ''),
       clock_timestamp()
FROM omninode_internal.work_ledger_rows r
CROSS JOIN LATERAL (
    SELECT NULLIF(btrim(substring(split_part(r.raw_row, E'\n', 1) FROM '(?:^|\|)\s*pr=([^|]*)')), '') AS pr
) p
WHERE r.row_type IN ('CLAIM', 'TERMINAL', 'STATUS', 'MSG', 'HOLD')
  AND r.row_ts IS NOT NULL
  AND p.pr ~ '^[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)?#[0-9]+$'
ORDER BY p.pr, r.row_type, r.row_ts DESC, r.row_id DESC
ON CONFLICT (subject_kind, subject, row_type) DO UPDATE SET
    row_id = EXCLUDED.row_id, at = EXCLUDED.at, lane = EXCLUDED.lane,
    ticket = EXCLUDED.ticket, pr = EXCLUDED.pr, outcome = EXCLUDED.outcome,
    to_cell = EXCLUDED.to_cell, projected_at = EXCLUDED.projected_at
WHERE (omninode_internal.work_ledger_latest.at, omninode_internal.work_ledger_latest.row_id)
      <= (EXCLUDED.at, EXCLUDED.row_id);
