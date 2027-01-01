-- OMN-28737 AC10: the providers a signed-in computer reports, for the web page.
--
-- One row for each computer of an account. Only names go in: the provider ids
-- in the computer's order, their model ids, the last test (result and time) and
-- a computer name the person chooses. There is no column for a key, an address
-- or a fingerprint. Nothing here selects a key or a route.
--
-- Written only by this node, from
-- onex.evt.omnimarket.computer-providers-reported.v1. A row is replaced only by
-- a newer reported_at. A sign-out empties the row and sets signed_out_at, so a
-- list that arrives late cannot bring the computer back. It never makes a row.
--
-- tenant_projection_writer gets its rights on this table from omnibase_infra, as
-- for tenant_inference_credentials (003_grant_tenant_projection_writer_...).
--
-- tenant_id is TEXT and holds the tenant UUID, as in tenant_inference_credentials.

CREATE TABLE IF NOT EXISTS public.tenant_computer_providers (
    tenant_id TEXT NOT NULL,
    computer_id TEXT NOT NULL,
    computer_name TEXT,
    providers JSONB NOT NULL DEFAULT '[]'::JSONB,
    reported_at TIMESTAMPTZ NOT NULL,
    signed_out_at TIMESTAMPTZ,
    PRIMARY KEY (tenant_id, computer_id)
);

-- ---- BEGIN OMN-15376 shape reconciliation: tenant_computer_providers ----
ALTER TABLE public.tenant_computer_providers ADD COLUMN IF NOT EXISTS tenant_id TEXT;
ALTER TABLE public.tenant_computer_providers ADD COLUMN IF NOT EXISTS computer_id TEXT;
ALTER TABLE public.tenant_computer_providers ADD COLUMN IF NOT EXISTS computer_name TEXT;
ALTER TABLE public.tenant_computer_providers ADD COLUMN IF NOT EXISTS providers JSONB DEFAULT '[]'::JSONB;
ALTER TABLE public.tenant_computer_providers ADD COLUMN IF NOT EXISTS reported_at TIMESTAMPTZ;
ALTER TABLE public.tenant_computer_providers ADD COLUMN IF NOT EXISTS signed_out_at TIMESTAMPTZ;
ALTER TABLE public.tenant_computer_providers ALTER COLUMN tenant_id SET NOT NULL;
ALTER TABLE public.tenant_computer_providers ALTER COLUMN computer_id SET NOT NULL;
ALTER TABLE public.tenant_computer_providers ALTER COLUMN providers SET NOT NULL;
ALTER TABLE public.tenant_computer_providers ALTER COLUMN reported_at SET NOT NULL;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint
        WHERE conrelid = 'public.tenant_computer_providers'::regclass AND contype = 'p'
    ) THEN
        ALTER TABLE public.tenant_computer_providers
            ADD CONSTRAINT tenant_computer_providers_pkey PRIMARY KEY (tenant_id, computer_id);
    END IF;
END$$;
-- ---- END OMN-15376 shape reconciliation: tenant_computer_providers ----

-- One account's rows stay out of another account's reach, as for run_trace. The
-- writer is not the owner, so the rule binds it. An owner is bound only by FORCE,
-- which is a fenced step of its own and not part of this file: where onex-api
-- reads as the owner, its WHERE tenant_id keeps the accounts apart.
ALTER TABLE public.tenant_computer_providers ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON public.tenant_computer_providers;
CREATE POLICY tenant_isolation ON public.tenant_computer_providers
  FOR ALL
  USING (tenant_id = current_setting('app.tenant_id', true))
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
