-- OMN-27099: omninode_runtime grants for the Claude budget authority row.
-- Node: node_claude_review_budget_admission_effect
--
-- The runtime reads and updates the one row the migration before this one inserts. It gets
-- no INSERT and no DELETE: a counter that can be emptied is not a limit.
--
-- Idempotency: GRANT is idempotent. Nothing here touches RLS, ownership, or any role attribute.

GRANT USAGE ON SCHEMA omninode_internal TO omninode_runtime;

GRANT SELECT, UPDATE
    ON omninode_internal.claude_review_budget_authority
    TO omninode_runtime;
