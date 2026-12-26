-- SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
-- SPDX-License-Identifier: MIT
-- OMN-21128. Owned by omnimarket.nodes.node_projection_exemplar_registry.
-- One row per example node of a repository, written only from admission events.
-- Content free: paths, shas, digests, reason codes and the gate receipt.
CREATE TABLE IF NOT EXISTS omninode_internal.exemplar_registry (
    repository         TEXT        NOT NULL,
    node_id            TEXT        NOT NULL,
    commit_sha         TEXT        NOT NULL,
    node_archetype     TEXT        NOT NULL,
    contract_path      TEXT        NOT NULL,
    handler_module     TEXT        NOT NULL,
    content_sha256     TEXT        NOT NULL,
    version_digest     TEXT        NOT NULL,
    state              TEXT        NOT NULL,
    reason_codes       JSONB       NOT NULL,
    receipt            JSONB,
    admission_event_id TEXT        NOT NULL,
    observed_at        TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (repository, node_id),
    CONSTRAINT exemplar_registry_archetype_check
        CHECK (node_archetype IN ('compute', 'effect', 'orchestrator', 'reducer')),
    CONSTRAINT exemplar_registry_state_check
        CHECK (state IN ('active', 'deprecated', 'revoked')),
    -- An active example always carries the receipt that admitted it.
    CONSTRAINT exemplar_registry_active_receipt_check
        CHECK (state <> 'active' OR receipt IS NOT NULL)
);

-- A table of this name that already exists with another shape converges column by
-- column (the node-migration shape reconciliation gate, OMN-15376).
ALTER TABLE omninode_internal.exemplar_registry ADD COLUMN IF NOT EXISTS repository TEXT;
ALTER TABLE omninode_internal.exemplar_registry ADD COLUMN IF NOT EXISTS node_id TEXT;
ALTER TABLE omninode_internal.exemplar_registry ADD COLUMN IF NOT EXISTS commit_sha TEXT;
ALTER TABLE omninode_internal.exemplar_registry ADD COLUMN IF NOT EXISTS node_archetype TEXT;
ALTER TABLE omninode_internal.exemplar_registry ADD COLUMN IF NOT EXISTS contract_path TEXT;
ALTER TABLE omninode_internal.exemplar_registry ADD COLUMN IF NOT EXISTS handler_module TEXT;
ALTER TABLE omninode_internal.exemplar_registry ADD COLUMN IF NOT EXISTS content_sha256 TEXT;
ALTER TABLE omninode_internal.exemplar_registry ADD COLUMN IF NOT EXISTS version_digest TEXT;
ALTER TABLE omninode_internal.exemplar_registry ADD COLUMN IF NOT EXISTS state TEXT;
ALTER TABLE omninode_internal.exemplar_registry ADD COLUMN IF NOT EXISTS reason_codes JSONB;
ALTER TABLE omninode_internal.exemplar_registry ADD COLUMN IF NOT EXISTS receipt JSONB;
ALTER TABLE omninode_internal.exemplar_registry ADD COLUMN IF NOT EXISTS admission_event_id TEXT;
ALTER TABLE omninode_internal.exemplar_registry ADD COLUMN IF NOT EXISTS observed_at TIMESTAMPTZ;

-- The planner's lookup: an approved example for a kind of node.
CREATE INDEX IF NOT EXISTS exemplar_registry_lookup_idx
    ON omninode_internal.exemplar_registry (node_archetype, state);
