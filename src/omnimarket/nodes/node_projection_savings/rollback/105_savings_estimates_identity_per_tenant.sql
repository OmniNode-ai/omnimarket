-- OMN-28636 rollback: return the identity to the four columns without tenant_id.
--
-- Fails, and changes nothing, unless each identity is on one row. Roll the
-- writer back before running this.
--
-- Manual execution only. rollback/ is read by no runner, and this does not
-- remove 105's ledger row.

BEGIN;

DROP INDEX IF EXISTS public.ux_savings_estimates_identity;
CREATE UNIQUE INDEX ux_savings_estimates_identity
    ON public.savings_estimates (
        session_id,
        event_timestamp,
        model_local,
        model_cloud_baseline
    );

COMMIT;
