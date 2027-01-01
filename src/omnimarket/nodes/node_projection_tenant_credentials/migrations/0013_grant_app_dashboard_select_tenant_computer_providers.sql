-- OMN-28737 AC10: the RLS-scoped dashboard reader gets SELECT on tenant_computer_providers.
-- 0012 made the tenant_isolation policy and is already merged in omnibase_infra, so
-- it stays byte-identical to that copy; the reader grant is its own step here
-- (OMN-14894: without SELECT the policy cannot be reached by app_dashboard). The
-- role is not the owner and does not bypass RLS, so it sees one account's rows only.
-- omnibase_infra 097 grants USAGE on the schema, so this file does not (two runs at
-- the same moment would collide there).
DO $require_app_dashboard$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_roles
        WHERE rolname = 'app_dashboard' AND NOT rolsuper AND NOT rolbypassrls
    ) THEN
        RAISE EXCEPTION
            'app_dashboard role missing or RLS-bypassing; apply omnibase_infra migration 094_create_app_dashboard_role.sql before this migration';
    END IF;
END
$require_app_dashboard$;

GRANT SELECT ON public.tenant_computer_providers TO app_dashboard;

DO $assert_app_dashboard_privilege$
BEGIN
    IF NOT has_table_privilege('app_dashboard', 'public.tenant_computer_providers', 'SELECT') THEN
        RAISE EXCEPTION 'missing required app_dashboard privilege SELECT on public.tenant_computer_providers';
    END IF;
END
$assert_app_dashboard_privilege$;
