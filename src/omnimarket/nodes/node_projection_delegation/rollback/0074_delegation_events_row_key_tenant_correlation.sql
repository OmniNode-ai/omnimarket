-- OMN-28615 rollback: drop the unique index on (tenant_id, correlation_id).
--
-- Start the writer that upserts on correlation_id first. The note in
-- migrations/ under this file's name says why.
--
-- Manual execution only. rollback/ is read by no runner, and this does not
-- remove 0074's ledger row.

DROP INDEX IF EXISTS public.ux_delegation_events_tenant_correlation;
