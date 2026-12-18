-- OMN-17427: tables of node_delegation_check_transition_effect.
-- Seen: one row per regression event already raised, so a restarted runtime does not raise it again.
CREATE TABLE IF NOT EXISTS omninode_internal.delegation_check_regression_seen (
    event_id TEXT PRIMARY KEY,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---- BEGIN OMN-15376 shape reconciliation: delegation_check_regression_seen ----
-- Converges a drifted pre-existing table onto the declared shape; no-ops on fresh create. No DROP.
ALTER TABLE omninode_internal.delegation_check_regression_seen ADD COLUMN IF NOT EXISTS event_id TEXT;
ALTER TABLE omninode_internal.delegation_check_regression_seen ADD COLUMN IF NOT EXISTS recorded_at TIMESTAMPTZ DEFAULT now();
-- ---- END OMN-15376 shape reconciliation: delegation_check_regression_seen ----

-- Dev builds: one row per rebuild the deploy agent completed on the watched lane, so an event can name the builds between two runs.
CREATE TABLE IF NOT EXISTS omninode_internal.delegation_check_dev_builds (
    build_key TEXT PRIMARY KEY,
    git_sha TEXT NOT NULL,
    completed_at TIMESTAMPTZ NOT NULL,
    runtime_lane TEXT NOT NULL,
    requested_git_ref TEXT
);

-- ---- BEGIN OMN-15376 shape reconciliation: delegation_check_dev_builds ----
-- Converges a drifted pre-existing table onto the declared shape; no-ops on fresh create. No DROP.
ALTER TABLE omninode_internal.delegation_check_dev_builds ADD COLUMN IF NOT EXISTS build_key TEXT;
ALTER TABLE omninode_internal.delegation_check_dev_builds ADD COLUMN IF NOT EXISTS git_sha TEXT;
ALTER TABLE omninode_internal.delegation_check_dev_builds ADD COLUMN IF NOT EXISTS completed_at TIMESTAMPTZ;
ALTER TABLE omninode_internal.delegation_check_dev_builds ADD COLUMN IF NOT EXISTS runtime_lane TEXT;
ALTER TABLE omninode_internal.delegation_check_dev_builds ADD COLUMN IF NOT EXISTS requested_git_ref TEXT;
-- ---- END OMN-15376 shape reconciliation: delegation_check_dev_builds ----
