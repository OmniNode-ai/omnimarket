-- OMN-28279. Owned by omnimarket.nodes.node_projection_delegation_capability_map.
-- One row per ended code job. Content free: identities, sizes and the outcome.
CREATE TABLE IF NOT EXISTS public.delegation_capability_code_jobs (
    tenant_id UUID NOT NULL,
    correlation_id TEXT NOT NULL,
    model_key TEXT NOT NULL,
    backend_id TEXT NOT NULL,
    size_band TEXT NOT NULL,
    outcome TEXT NOT NULL,
    status TEXT NOT NULL,
    size_of_work BIGINT,
    limit_used BIGINT,
    number_of_parts INT NOT NULL,
    observed_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (tenant_id, correlation_id),
    CONSTRAINT delegation_capability_code_jobs_size_band_check CHECK (size_band IN ('S', 'M', 'L', 'unknown')),
    CONSTRAINT delegation_capability_code_jobs_outcome_check CHECK (outcome IN ('passed', 'failed', 'cut_off'))
);

-- ---- BEGIN OMN-15376 shape reconciliation: delegation_capability_code_jobs ----
-- Guarded adds converge drifted tables without inventing required values.
ALTER TABLE public.delegation_capability_code_jobs ADD COLUMN IF NOT EXISTS tenant_id UUID;
ALTER TABLE public.delegation_capability_code_jobs ADD COLUMN IF NOT EXISTS correlation_id TEXT;
ALTER TABLE public.delegation_capability_code_jobs ADD COLUMN IF NOT EXISTS model_key TEXT;
ALTER TABLE public.delegation_capability_code_jobs ADD COLUMN IF NOT EXISTS backend_id TEXT;
ALTER TABLE public.delegation_capability_code_jobs ADD COLUMN IF NOT EXISTS size_band TEXT;
ALTER TABLE public.delegation_capability_code_jobs ADD COLUMN IF NOT EXISTS outcome TEXT;
ALTER TABLE public.delegation_capability_code_jobs ADD COLUMN IF NOT EXISTS status TEXT;
ALTER TABLE public.delegation_capability_code_jobs ADD COLUMN IF NOT EXISTS size_of_work BIGINT;
ALTER TABLE public.delegation_capability_code_jobs ADD COLUMN IF NOT EXISTS limit_used BIGINT;
ALTER TABLE public.delegation_capability_code_jobs ADD COLUMN IF NOT EXISTS number_of_parts INT;
ALTER TABLE public.delegation_capability_code_jobs ADD COLUMN IF NOT EXISTS observed_at TIMESTAMPTZ;

ALTER TABLE public.delegation_capability_code_jobs ALTER COLUMN tenant_id SET NOT NULL;
ALTER TABLE public.delegation_capability_code_jobs ALTER COLUMN correlation_id SET NOT NULL;
ALTER TABLE public.delegation_capability_code_jobs ALTER COLUMN model_key SET NOT NULL;
ALTER TABLE public.delegation_capability_code_jobs ALTER COLUMN backend_id SET NOT NULL;
ALTER TABLE public.delegation_capability_code_jobs ALTER COLUMN size_band SET NOT NULL;
ALTER TABLE public.delegation_capability_code_jobs ALTER COLUMN outcome SET NOT NULL;
ALTER TABLE public.delegation_capability_code_jobs ALTER COLUMN status SET NOT NULL;
ALTER TABLE public.delegation_capability_code_jobs ALTER COLUMN number_of_parts SET NOT NULL;
ALTER TABLE public.delegation_capability_code_jobs ALTER COLUMN observed_at SET NOT NULL;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint
        WHERE conrelid = 'public.delegation_capability_code_jobs'::regclass AND contype = 'p'
    ) THEN
        ALTER TABLE public.delegation_capability_code_jobs
            ADD CONSTRAINT delegation_capability_code_jobs_pkey PRIMARY KEY (tenant_id, correlation_id);
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint
        WHERE conrelid = 'public.delegation_capability_code_jobs'::regclass AND conname = 'delegation_capability_code_jobs_size_band_check'
    ) THEN
        ALTER TABLE public.delegation_capability_code_jobs
            ADD CONSTRAINT delegation_capability_code_jobs_size_band_check CHECK (size_band IN ('S', 'M', 'L', 'unknown'));
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_constraint
        WHERE conrelid = 'public.delegation_capability_code_jobs'::regclass AND conname = 'delegation_capability_code_jobs_outcome_check'
    ) THEN
        ALTER TABLE public.delegation_capability_code_jobs
            ADD CONSTRAINT delegation_capability_code_jobs_outcome_check CHECK (outcome IN ('passed', 'failed', 'cut_off'));
    END IF;
END$$;
-- ---- END OMN-15376 shape reconciliation: delegation_capability_code_jobs ----

CREATE INDEX IF NOT EXISTS idx_delegation_capability_code_jobs_tenant_model_band
    ON public.delegation_capability_code_jobs (tenant_id, model_key, size_band);

ALTER TABLE public.delegation_capability_code_jobs ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON public.delegation_capability_code_jobs;
CREATE POLICY tenant_isolation ON public.delegation_capability_code_jobs
  FOR ALL
  USING (tenant_id = current_setting('app.tenant_id', true)::uuid)
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true)::uuid);
GRANT SELECT ON public.delegation_capability_code_jobs TO app_dashboard;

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
GRANT SELECT, INSERT ON public.delegation_capability_code_jobs TO tenant_projection_writer;
