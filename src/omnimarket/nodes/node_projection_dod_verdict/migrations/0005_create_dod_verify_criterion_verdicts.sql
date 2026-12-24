-- =============================================================================
-- MIGRATION: one row per acceptance criterion per verification run
-- =============================================================================
-- Ticket:  OMN-28271
-- Owner:   omnimarket.nodes.node_projection_dod_verdict
-- Version: 1.0.0
--
-- dod_verify_runs keeps one row per run with counts only, so no stored record
-- says which criterion a run verified. The key is the run (the same three
-- columns as dod_verify_runs) plus the criterion: a redelivery inserts
-- nothing and a later run keeps the earlier rows.
-- =============================================================================

CREATE TABLE IF NOT EXISTS omninode_internal.dod_verify_criterion_verdicts (
    ticket_id            TEXT        NOT NULL,
    correlation_id       UUID        NOT NULL,
    completed_at         TIMESTAMPTZ NOT NULL,
    criterion_label      TEXT        NOT NULL,
    -- verified | failed | unproven
    verdict              TEXT        NOT NULL,
    -- The deciding check; NULL when no check answers the criterion.
    evidence_id          TEXT,
    contract_revision    UUID,
    contract_commit_sha  TEXT,
    criteria_revision    TEXT,
    projected_at         TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (ticket_id, correlation_id, completed_at, criterion_label)
);

-- CREATE TABLE IF NOT EXISTS no-ops against an existing table of another shape,
-- so each declared column is also added on its own (the OMN-15376 class). NOT
-- NULL is left to the CREATE: PostgreSQL refuses a NOT NULL column with no
-- default on a table that already has rows.
ALTER TABLE omninode_internal.dod_verify_criterion_verdicts
    ADD COLUMN IF NOT EXISTS ticket_id            TEXT;
ALTER TABLE omninode_internal.dod_verify_criterion_verdicts
    ADD COLUMN IF NOT EXISTS correlation_id       UUID;
ALTER TABLE omninode_internal.dod_verify_criterion_verdicts
    ADD COLUMN IF NOT EXISTS completed_at         TIMESTAMPTZ;
ALTER TABLE omninode_internal.dod_verify_criterion_verdicts
    ADD COLUMN IF NOT EXISTS criterion_label      TEXT;
ALTER TABLE omninode_internal.dod_verify_criterion_verdicts
    ADD COLUMN IF NOT EXISTS verdict              TEXT;
ALTER TABLE omninode_internal.dod_verify_criterion_verdicts
    ADD COLUMN IF NOT EXISTS evidence_id          TEXT;
ALTER TABLE omninode_internal.dod_verify_criterion_verdicts
    ADD COLUMN IF NOT EXISTS contract_revision    UUID;
ALTER TABLE omninode_internal.dod_verify_criterion_verdicts
    ADD COLUMN IF NOT EXISTS contract_commit_sha  TEXT;
ALTER TABLE omninode_internal.dod_verify_criterion_verdicts
    ADD COLUMN IF NOT EXISTS criteria_revision    TEXT;
ALTER TABLE omninode_internal.dod_verify_criterion_verdicts
    ADD COLUMN IF NOT EXISTS projected_at         TIMESTAMPTZ;

-- "The newest stored run of this ticket" is the read the table exists for.
CREATE INDEX IF NOT EXISTS idx_dod_verify_criterion_verdicts_ticket_time
    ON omninode_internal.dod_verify_criterion_verdicts
    (ticket_id, completed_at DESC);

-- The writer inserts and reads back; it issues no UPDATE and no DELETE.
-- UPDATE is still granted: the runtime refuses to wire an `access: write`
-- table unless its principal holds SELECT, INSERT and UPDATE.
GRANT USAGE ON SCHEMA omninode_internal TO omninode_runtime;
GRANT SELECT, INSERT, UPDATE ON omninode_internal.dod_verify_criterion_verdicts TO omninode_runtime;

SELECT 1 / count(*) AS dod_verify_criterion_verdicts_insert_grant_assertion
FROM information_schema.role_table_grants
WHERE table_schema = 'omninode_internal'
  AND table_name = 'dod_verify_criterion_verdicts'
  AND grantee = 'omninode_runtime'
  AND privilege_type = 'INSERT';

SELECT 1 / count(*) AS dod_verify_criterion_verdicts_select_grant_assertion
FROM information_schema.role_table_grants
WHERE table_schema = 'omninode_internal'
  AND table_name = 'dod_verify_criterion_verdicts'
  AND grantee = 'omninode_runtime'
  AND privilege_type = 'SELECT';

SELECT 1 / count(*) AS dod_verify_criterion_verdicts_update_grant_assertion
FROM information_schema.role_table_grants
WHERE table_schema = 'omninode_internal'
  AND table_name = 'dod_verify_criterion_verdicts'
  AND grantee = 'omninode_runtime'
  AND privilege_type = 'UPDATE';
