-- The node declares the table write, so the topology derives SELECT, INSERT and UPDATE for the tenant projection writer;
-- the BIGSERIAL projection_cursor default also needs USAGE on its sequence, granted here by its static name after the column's backing sequence is verified. The cluster role is provisioned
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

-- Static targets keep the application-domain SQL validator able to inspect every granted object;
-- an unexpected sequence needs an explicit schema repair, not a guessed grant.
DO $require_agent_messages_sequence$
BEGIN
    IF pg_catalog.pg_get_serial_sequence('public.agent_messages', 'projection_cursor')
        IS DISTINCT FROM 'public.agent_messages_projection_cursor_seq' THEN
        RAISE EXCEPTION
            'public.agent_messages.projection_cursor is not backed by agent_messages_projection_cursor_seq';
    END IF;
END
$require_agent_messages_sequence$;

GRANT USAGE ON SCHEMA public TO tenant_projection_writer;
GRANT SELECT, INSERT, UPDATE ON public.agent_messages TO tenant_projection_writer;
GRANT SELECT ON public.agent_message_board TO tenant_projection_writer;
GRANT USAGE ON SEQUENCE public.agent_messages_projection_cursor_seq TO tenant_projection_writer;
