-- OMN-27099: omninode_runtime grants for the Claude budget authority row.
-- Node: node_claude_review_budget_admission_effect
--
-- The runtime reads and updates the one row the migration before this one inserts. It gets
-- no DELETE: a counter that can be emptied is not a limit. INSERT adds no second row (the
-- key is TRUE only); it is granted because the platform declares a written table as
-- SELECT, INSERT, UPDATE and refuses a grant that differs from its declaration.
--
-- Idempotency: GRANT is idempotent. Nothing here touches RLS, ownership, or any role attribute.

GRANT USAGE ON SCHEMA omninode_internal TO omninode_runtime;

GRANT SELECT, INSERT, UPDATE
    ON omninode_internal.claude_review_budget_authority
    TO omninode_runtime;
