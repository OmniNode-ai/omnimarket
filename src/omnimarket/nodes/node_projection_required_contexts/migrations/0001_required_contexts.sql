-- =============================================================================
-- MIGRATION: required status-check contexts read model
-- =============================================================================
-- Ticket:  OMN-28369 (table of OMN-26316's writer)
-- Owner:   omnimarket.nodes.node_projection_required_contexts
-- Version: 1.0.0
--
-- One row per (repo, branch), upserted by RequiredContextsProjectionWriter. An
-- audit not newer than the stored audited_at is refused by the writer's
-- conflict arm. node_required_contexts_read_compute reads the rows.
--
-- No grant here: the omninode_runtime grants land with the omnibase_infra
-- topology entry that lists the table (see the node's contract.yaml).
--
-- Idempotency: CREATE TABLE IF NOT EXISTS plus one guarded ADD COLUMN per
-- declared column, so re-running converges the shape.
-- =============================================================================

CREATE TABLE IF NOT EXISTS omninode_internal.required_contexts (
    repo               TEXT        NOT NULL,
    branch             TEXT        NOT NULL,
    contexts           JSONB       NOT NULL DEFAULT '[]'::jsonb,
    audited_at         TIMESTAMPTZ NOT NULL,
    audit_count        INTEGER     NOT NULL DEFAULT 1,
    first_seen_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    projection_cursor  BIGSERIAL   NOT NULL,

    CONSTRAINT pk_required_contexts PRIMARY KEY (repo, branch)
);

ALTER TABLE omninode_internal.required_contexts
    ADD COLUMN IF NOT EXISTS repo              TEXT;
ALTER TABLE omninode_internal.required_contexts
    ADD COLUMN IF NOT EXISTS branch            TEXT;
ALTER TABLE omninode_internal.required_contexts
    ADD COLUMN IF NOT EXISTS contexts          JSONB DEFAULT '[]'::jsonb;
ALTER TABLE omninode_internal.required_contexts
    ADD COLUMN IF NOT EXISTS audited_at        TIMESTAMPTZ;
ALTER TABLE omninode_internal.required_contexts
    ADD COLUMN IF NOT EXISTS audit_count       INTEGER DEFAULT 1;
ALTER TABLE omninode_internal.required_contexts
    ADD COLUMN IF NOT EXISTS first_seen_at     TIMESTAMPTZ DEFAULT NOW();
ALTER TABLE omninode_internal.required_contexts
    ADD COLUMN IF NOT EXISTS updated_at        TIMESTAMPTZ DEFAULT NOW();
ALTER TABLE omninode_internal.required_contexts
    ADD COLUMN IF NOT EXISTS projection_cursor BIGSERIAL;

-- The projection cursor the snapshot exposure pages on.
CREATE UNIQUE INDEX IF NOT EXISTS idx_required_contexts_projection_cursor
    ON omninode_internal.required_contexts (projection_cursor);

COMMENT ON TABLE omninode_internal.required_contexts IS
    'Newest required status-check contexts per repository and branch, folded from '
    'the branch-protection audit event by node_projection_required_contexts.';
