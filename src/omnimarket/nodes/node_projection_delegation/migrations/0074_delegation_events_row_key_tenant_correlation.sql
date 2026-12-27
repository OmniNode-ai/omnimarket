-- OMN-28615: add the unique index on (tenant_id, correlation_id), the pair the
-- delegation writers upsert on.
--
-- This step only adds. The present unique key on correlation_id stays, so a
-- writer that upserts on correlation_id and a writer that upserts on the pair
-- both store their rows, and no writer is paused. Apply this file before the
-- writer that upserts on the pair starts: without the index that writer gets
-- SQLSTATE 42P10 and stores nothing. A later schema step takes the key on
-- correlation_id away, once every writer upserts on the pair.
-- It is safe to run again. Vendored into omnibase_infra byte for byte.
--
-- WAY BACK. Start the writer that upserts on correlation_id, then run rollback/
-- with this file's name, which drops the index.

CREATE UNIQUE INDEX IF NOT EXISTS ux_delegation_events_tenant_correlation
    ON public.delegation_events (tenant_id, correlation_id);
