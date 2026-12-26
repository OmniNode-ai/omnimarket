-- =============================================================================
-- MIGRATION: a second worker's lab reading of one acceptance criterion
-- =============================================================================
-- Ticket:  OMN-28328
-- Owner:   omnimarket.nodes.node_projection_criterion_reading
-- Version: 1.0.0
--
-- A lab reading of a requirement exists only as free words today, so no program
-- can use it. Every reading keeps its own row: the key is the ticket, the
-- criterion and the request that brought it in, so a redelivery inserts nothing
-- and a later reading keeps the earlier rows.
-- =============================================================================

CREATE TABLE IF NOT EXISTS omninode_internal.criterion_readings (
    ticket_id         TEXT        NOT NULL,
    criterion_label   TEXT        NOT NULL,
    -- The request that brought the reading in: a redelivery inserts nothing.
    correlation_id    UUID        NOT NULL,
    -- sha256 of the requirement's text as the ticket showed it.
    criterion_hash    TEXT        NOT NULL,
    -- met | not_met | could_not_read
    verdict           TEXT        NOT NULL,
    -- [{"repository": ..., "commit": <40 hex>}], one per repository that ran.
    revisions         JSONB       NOT NULL,
    running_path      TEXT        NOT NULL,
    running_line      TEXT        NOT NULL,
    command           TEXT        NOT NULL,
    -- {"kind": "contains|absent|equals", "value": ...}
    expected          JSONB       NOT NULL,
    read_at           TIMESTAMPTZ NOT NULL,
    reader_lane       TEXT        NOT NULL,
    reader_run        TEXT        NOT NULL,
    -- When the reader's job started, read from the work record: a job that started
    -- after the merge cannot have written the change.
    reader_started_at TIMESTAMPTZ NOT NULL,
    projected_at      TIMESTAMPTZ NOT NULL,
    -- The id of the contract's check that the reading judged. Empty for a
    -- reading of a running system.
    bound_check       TEXT        NOT NULL DEFAULT '',
    PRIMARY KEY (ticket_id, criterion_label, correlation_id),
    CONSTRAINT criterion_readings_hash_is_sha256
        CHECK (criterion_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT criterion_readings_verdict_known
        CHECK (verdict IN ('met', 'not_met', 'could_not_read')),
    -- CASE: PostgreSQL may evaluate jsonb_array_length on a value that is no
    -- array when both conditions are joined by AND.
    CONSTRAINT criterion_readings_revisions_non_empty
        CHECK (CASE WHEN jsonb_typeof(revisions) = 'array'
                    THEN jsonb_array_length(revisions) > 0
                    ELSE false END),
    CONSTRAINT criterion_readings_reader_started_before_read
        CHECK (reader_started_at <= read_at)
);

-- CREATE TABLE IF NOT EXISTS no-ops against an existing table of another shape,
-- so each declared column is also added on its own (the OMN-15376 class). NOT
-- NULL without a default is left to the CREATE: PostgreSQL refuses a NOT NULL
-- column with no default on a table that already has rows.
ALTER TABLE omninode_internal.criterion_readings
    ADD COLUMN IF NOT EXISTS ticket_id         TEXT;
ALTER TABLE omninode_internal.criterion_readings
    ADD COLUMN IF NOT EXISTS criterion_label   TEXT;
ALTER TABLE omninode_internal.criterion_readings
    ADD COLUMN IF NOT EXISTS correlation_id    UUID;
ALTER TABLE omninode_internal.criterion_readings
    ADD COLUMN IF NOT EXISTS criterion_hash    TEXT;
ALTER TABLE omninode_internal.criterion_readings
    ADD COLUMN IF NOT EXISTS verdict           TEXT;
ALTER TABLE omninode_internal.criterion_readings
    ADD COLUMN IF NOT EXISTS revisions         JSONB;
ALTER TABLE omninode_internal.criterion_readings
    ADD COLUMN IF NOT EXISTS running_path      TEXT;
ALTER TABLE omninode_internal.criterion_readings
    ADD COLUMN IF NOT EXISTS running_line      TEXT;
ALTER TABLE omninode_internal.criterion_readings
    ADD COLUMN IF NOT EXISTS command           TEXT;
ALTER TABLE omninode_internal.criterion_readings
    ADD COLUMN IF NOT EXISTS expected          JSONB;
ALTER TABLE omninode_internal.criterion_readings
    ADD COLUMN IF NOT EXISTS read_at           TIMESTAMPTZ;
ALTER TABLE omninode_internal.criterion_readings
    ADD COLUMN IF NOT EXISTS reader_lane       TEXT;
ALTER TABLE omninode_internal.criterion_readings
    ADD COLUMN IF NOT EXISTS reader_run        TEXT;
ALTER TABLE omninode_internal.criterion_readings
    ADD COLUMN IF NOT EXISTS reader_started_at TIMESTAMPTZ;
ALTER TABLE omninode_internal.criterion_readings
    ADD COLUMN IF NOT EXISTS projected_at      TIMESTAMPTZ;
ALTER TABLE omninode_internal.criterion_readings
    ADD COLUMN IF NOT EXISTS bound_check       TEXT NOT NULL DEFAULT '';

-- "The newest reading of a requirement" is the read the table exists for.
CREATE INDEX IF NOT EXISTS idx_criterion_readings_ticket_label_time
    ON omninode_internal.criterion_readings
    (ticket_id, criterion_label, read_at DESC);

-- The writer inserts and reads back; it issues no UPDATE and no DELETE.
-- UPDATE is still granted: the runtime refuses to wire an `access: write`
-- table unless its principal holds SELECT, INSERT and UPDATE.
GRANT USAGE ON SCHEMA omninode_internal TO omninode_runtime;
GRANT SELECT, INSERT, UPDATE ON omninode_internal.criterion_readings TO omninode_runtime;

SELECT 1 / count(*) AS criterion_readings_insert_grant_assertion
FROM information_schema.role_table_grants
WHERE table_schema = 'omninode_internal'
  AND table_name = 'criterion_readings'
  AND grantee = 'omninode_runtime'
  AND privilege_type = 'INSERT';

SELECT 1 / count(*) AS criterion_readings_select_grant_assertion
FROM information_schema.role_table_grants
WHERE table_schema = 'omninode_internal'
  AND table_name = 'criterion_readings'
  AND grantee = 'omninode_runtime'
  AND privilege_type = 'SELECT';

SELECT 1 / count(*) AS criterion_readings_update_grant_assertion
FROM information_schema.role_table_grants
WHERE table_schema = 'omninode_internal'
  AND table_name = 'criterion_readings'
  AND grantee = 'omninode_runtime'
  AND privilege_type = 'UPDATE';
