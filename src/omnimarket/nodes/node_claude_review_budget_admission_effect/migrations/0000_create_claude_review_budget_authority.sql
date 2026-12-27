-- =============================================================================
-- MIGRATION: Claude budget authority state
-- =============================================================================
-- Ticket:  OMN-27099
-- Owner:   omnimarket.nodes.node_claude_review_budget_admission_effect
-- Version: 1.0.0
--
-- WHAT THIS HOLDS
--   One row: what each Claude API account has spent this day and this cycle, and
--   the calls that are reserved and not ended. No key value and no prompt.
--
-- WHY ONE ROW
--   Every reservation locks it (SELECT ... FOR UPDATE), so callers on several
--   hosts are decided one at a time and cannot pass a limit together.
--
-- Idempotency: CREATE TABLE IF NOT EXISTS, then ADD COLUMN IF NOT EXISTS per
-- column. No limit is stored: limits are the claude_api_credits setting.
-- =============================================================================

CREATE TABLE IF NOT EXISTS omninode_internal.claude_review_budget_authority (
    singleton   BOOLEAN      PRIMARY KEY DEFAULT TRUE CHECK (singleton),
    state       JSONB        NOT NULL DEFAULT '{}'::jsonb,
    updated_at  TIMESTAMPTZ  NOT NULL DEFAULT now()
);

ALTER TABLE omninode_internal.claude_review_budget_authority ADD COLUMN IF NOT EXISTS singleton BOOLEAN DEFAULT TRUE;
ALTER TABLE omninode_internal.claude_review_budget_authority ADD COLUMN IF NOT EXISTS state JSONB DEFAULT '{}'::jsonb;
ALTER TABLE omninode_internal.claude_review_budget_authority ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ DEFAULT now();

INSERT INTO omninode_internal.claude_review_budget_authority (singleton)
VALUES (TRUE)
ON CONFLICT (singleton) DO NOTHING;
