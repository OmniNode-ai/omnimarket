-- The node declares the table write, so the topology derives SELECT, INSERT and UPDATE for the tenant projection writer;
-- the BIGSERIAL projection_cursor default also needs USAGE on its sequence, granted here by its static name. The cluster role is provisioned
-- before node migrations run; a database without it refuses here instead of granting to nothing.
DO $require_tenant_projection_writer$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_roles
        WHERE rolname = 'tenant_projection_writer'
    ) THEN
        RAISE EXCEPTION
            'tenant_projection_writer role missing; apply flat migration 103 before node migrations';
    END IF;
END
$require_tenant_projection_writer$;

GRANT USAGE ON SCHEMA public TO tenant_projection_writer;
GRANT SELECT, INSERT, UPDATE ON public.agent_messages TO tenant_projection_writer;
GRANT USAGE ON SEQUENCE public.agent_messages_projection_cursor_seq TO tenant_projection_writer;
