-- =============================================================================
-- MIGRATION: Lane mirror receipts
-- =============================================================================
-- Ticket:  OMN-17541
-- Owner:   omnimarket.nodes.node_lane_mirror_refresh_scheduled_effect
-- Version: 1.0.0
--
-- WHAT THIS HOLDS
--   One row per lane refresh attempt, keyed (lane_id, identity_hash, attempt),
--   recording the terminal state, reason and end time the scheduled tick reads
--   to decide whether today's refresh already ran.
--
-- Idempotency: CREATE TABLE IF NOT EXISTS, then ALTER TABLE ... ADD COLUMN IF NOT
-- EXISTS per declared column so a drifted pre-existing table is reconciled.
-- Nothing here touches RLS, ownership or any role attribute.
-- =============================================================================

CREATE TABLE IF NOT EXISTS omninode_internal.lane_mirror_receipts (
    lane_id TEXT NOT NULL,
    identity_hash TEXT NOT NULL,
    attempt INTEGER NOT NULL CHECK (attempt >= 1),
    state TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    ended_at TIMESTAMPTZ,
    PRIMARY KEY (lane_id, identity_hash, attempt)
);

-- Reconcile a drifted pre-existing table: CREATE TABLE IF NOT EXISTS no-ops there.
ALTER TABLE omninode_internal.lane_mirror_receipts ADD COLUMN IF NOT EXISTS lane_id TEXT;
ALTER TABLE omninode_internal.lane_mirror_receipts ADD COLUMN IF NOT EXISTS identity_hash TEXT;
ALTER TABLE omninode_internal.lane_mirror_receipts ADD COLUMN IF NOT EXISTS attempt INTEGER;
ALTER TABLE omninode_internal.lane_mirror_receipts ADD COLUMN IF NOT EXISTS state TEXT;
ALTER TABLE omninode_internal.lane_mirror_receipts ADD COLUMN IF NOT EXISTS reason TEXT DEFAULT '';
ALTER TABLE omninode_internal.lane_mirror_receipts ADD COLUMN IF NOT EXISTS ended_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS lane_mirror_receipts_lane_ended_idx ON omninode_internal.lane_mirror_receipts (lane_id, ended_at DESC);

GRANT USAGE ON SCHEMA omninode_internal TO omninode_runtime;

GRANT SELECT ON omninode_internal.lane_mirror_receipts TO omninode_runtime;
