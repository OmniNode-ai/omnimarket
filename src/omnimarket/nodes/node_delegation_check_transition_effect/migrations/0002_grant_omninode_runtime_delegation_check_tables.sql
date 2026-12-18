-- =============================================================================
-- MIGRATION: grant the runtime role its write set on the delegation check tables
-- =============================================================================
-- Ticket: OMN-17427. Split from 0001, as the merge override store splits its grant, so the DDL can be
-- applied to a throwaway database without the role. SELECT, INSERT, UPDATE and deliberately NOT
-- DELETE: both records only grow (a seen event is never forgotten, a build is never removed).
-- =============================================================================

GRANT USAGE ON SCHEMA omninode_internal TO omninode_runtime;

GRANT SELECT, INSERT, UPDATE
    ON omninode_internal.delegation_check_regression_seen,
       omninode_internal.delegation_check_dev_builds
    TO omninode_runtime;

SELECT 1 / (count(DISTINCT table_name) / 2) AS delegation_check_write_grant_assertion
FROM information_schema.role_table_grants
WHERE table_schema = 'omninode_internal'
  AND table_name IN (
      'delegation_check_regression_seen',
      'delegation_check_dev_builds'
  )
  AND grantee = 'omninode_runtime'
  AND privilege_type = 'UPDATE';
