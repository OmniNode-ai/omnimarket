-- SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
-- SPDX-License-Identifier: MIT
-- OMN-28963: an experiment run is matched by customer and run number.
--
-- 106 and 107 leave the estimate of an experiment run out of the savings views
-- by comparing the run number alone, so one customer's experiment run also
-- removes another customer's estimate under the same number. Each such read now
-- compares the customer as well.
--
-- delegation_events.tenant_id is uuid and savings_estimates.tenant_id is TEXT,
-- where the house customer is the slug 'omninode'. The comparison spells the
-- estimate's customer as the views already do.
--
-- The savings view is the text of 107; the series and overview views are the
-- text of 106. The customer comparison is the one change. Served columns keep
-- their names, types and positions, and each view's security_invoker setting
-- and grants are restated.

BEGIN;

CREATE OR REPLACE VIEW public.projection_delegation_savings AS
WITH raw_savings_sessions AS NOT MATERIALIZED (
    SELECT
        id,
        COALESCE(updated_at, created_at, event_timestamp)::timestamptz
            AS projected_at,
        -- OMN-17426: the house tenant is spelled differently by the two
        -- sources and this is where they are reconciled.
        -- `savings_estimates.tenant_id` is TEXT and stores the house SLUG
        -- 'omninode'; `delegation_events.tenant_id` is uuid (that node's
        -- migration 0034) and stores the house UUID. Left alone, one
        -- logical tenant becomes TWO groups in this view, the writer can
        -- only ever republish one of them, and the other silently never
        -- reaches the page. Worse, the writer's re-read binds the slug as
        -- `app.tenant_id` and `delegation_events`' policy casts that GUC to
        -- uuid, so the read does not return the wrong rows -- it ABORTS
        -- with `invalid input syntax for type uuid: "omninode"`, which is
        -- the same failure node_projection_delegation hit under OMN-18139.
        --
        -- The UUID is not invented here: it is the platform's own
        -- `HOUSE_TENANT_UUID`, the value `_house_tenant_interim_default`
        -- already stamps for uuid-converted tables, and the same rekey
        -- node_projection_delegation/0030 performed for delegation_budget_state.
        -- Every other tenant value is already a UUID in both columns and
        -- passes through untouched.
        CASE WHEN tenant_id = 'omninode' THEN '820272f9-4aaf-5add-a2df-0af942852ab2'
             ELSE tenant_id::text END AS tenant_id,
        session_id,
        COALESCE(task_type, '') AS task_type,
        model_local AS model_name,
        local_cost_usd::float AS local_cost_usd,
        cloud_cost_usd::float AS cloud_cost_usd,
        cloud_cost_usd::float AS counterfactual_baseline_usd,
        savings_usd::float AS savings_usd,
        model_cloud_baseline AS baseline_model,
        COALESCE(pricing_manifest_version, 'savings-estimated')
            AS pricing_manifest_version,
        COALESCE(savings_method, 'estimated') AS savings_method,
        COALESCE(usage_source, 'unknown') AS usage_source,
        prompt_tokens::int AS prompt_tokens,
        completion_tokens::int AS completion_tokens,
        NULL::int AS tokens_to_compliance,
        NULL::int AS latency_ms,
        created_at::timestamptz AS created_at,
        NULL::text AS prompt_text,
        NULL::text AS response_text
    FROM public.savings_estimates
    WHERE NOT EXISTS (
        SELECT 1 FROM public.delegation_events AS excluded
        WHERE excluded.correlation_id = savings_estimates.session_id
          AND excluded.tenant_id::text =
              CASE WHEN savings_estimates.tenant_id = 'omninode'
                   THEN '820272f9-4aaf-5add-a2df-0af942852ab2'
                   ELSE savings_estimates.tenant_id::text END
          AND excluded.data_source = 'experiment'
    )
      AND tenant_id IS NOT NULL
      AND session_id IS NOT NULL
),
savings_sessions AS NOT MATERIALIZED (
    -- The newest estimate of each run. DISTINCT ON lets a caller's tenant
    -- predicate reach the base table, and keeps the planner's row estimate
    -- close enough to join by hash.
    SELECT DISTINCT ON (tenant_id, session_id)
        tenant_id, session_id, task_type, model_name, local_cost_usd,
        cloud_cost_usd, counterfactual_baseline_usd, savings_usd,
        baseline_model, pricing_manifest_version, savings_method, usage_source,
        prompt_tokens, completion_tokens, tokens_to_compliance, latency_ms,
        created_at, prompt_text, response_text
    FROM raw_savings_sessions
    ORDER BY tenant_id, session_id, projected_at DESC, id DESC
),
event_sessions AS NOT MATERIALIZED (
    SELECT
        tenant_id::text AS tenant_id,
        COALESCE(NULLIF(correlation_id, ''), NULLIF(session_id, ''), id::text)
            AS session_id,
        COALESCE(task_type, '') AS task_type,
        COALESCE(NULLIF(model_name, ''), NULLIF(delegated_to, ''), 'local')
            AS model_name,
        COALESCE(cost_usd, 0)::float AS local_cost_usd,
        (COALESCE(cost_usd, 0) + COALESCE(cost_savings_usd, 0))::float
            AS cloud_cost_usd,
        (COALESCE(cost_usd, 0) + COALESCE(cost_savings_usd, 0))::float
            AS counterfactual_baseline_usd,
        COALESCE(cost_savings_usd, 0)::float AS savings_usd,
        NULL::text AS baseline_model,
        pricing_manifest_version::text AS pricing_manifest_version,
        CASE WHEN cost_measurement_source IN (
                'metered', 'free_local', 'budgeted_in_budget',
                'budgeted_overage', 'budgeted_split')
            THEN 'measured' ELSE 'estimated' END AS savings_method,
        CASE
            WHEN cost_measurement_source IN (
                'metered', 'free_local', 'budgeted_in_budget',
                'budgeted_overage', 'budgeted_split') THEN 'measured'
            WHEN cost_measurement_source = 'manifest_compute' THEN 'estimated'
            ELSE 'unknown'
        END AS usage_source,
        COALESCE(tokens_input, 0)::int AS prompt_tokens,
        COALESCE(tokens_output, 0)::int AS completion_tokens,
        NULLIF(tokens_to_compliance, 0)::int AS tokens_to_compliance,
        COALESCE(delegation_latency_ms, latency_ms)::int AS latency_ms,
        COALESCE(created_at, timestamp)::timestamptz AS created_at,
        prompt_text,
        response_text,
        (
            -- priced_spend's rule: a stored cost is spend only when a named source
            -- prices the model that ran: the manifest (exact key, else lower case),
            -- else the sources below. A positive cost on a model the manifest lists
            -- as free is not a price.
            (
                cost_usd IS NULL
                -- OMN-27499: the manifest does not name the model, so the backend's
                -- catalogue price decides (a zero price, or a stored 0 on a paid
                -- one, is no price), else a metered cost on the tenant overlay.
                OR (
                    COALESCE(pm_exact.free, pm_lower.free) IS NULL
                    AND CASE
                        WHEN byok_pair.free IS NOT NULL
                            THEN byok_pair.free OR cost_usd = 0
                        ELSE NOT (
                            lower(trim(COALESCE(delegation_events.cost_tier_name, ''))) = 'tenant_overlay'
                            AND lower(trim(COALESCE(delegation_events.cost_measurement_source, ''))) = 'metered'
                            AND cost_usd > 0
                        )
                    END
                )
                OR (cost_usd > 0 AND COALESCE(pm_exact.free, pm_lower.free))
                -- OMN-27474 F30 (review 2026-12-25): a stored zero on a model the
                -- manifest prices above zero is no price; only the free-route
                -- rule below makes it $0.
                OR (cost_usd = 0 AND COALESCE(pm_exact.free, pm_lower.free) IS FALSE)
                -- OMN-27474 AC38: a ":free" id is priced only by the AC38 rule
                -- below (a stored 0 with tokens); a positive cost is no price.
                OR lower(trim(COALESCE(NULLIF(delegation_events.model_name, ''), NULLIF(delegation_events.delegated_to, ''), ''))) LIKE '%:free'
            )
            -- OMN-27474 AC7: a run on a free route with a cost of 0 or none and
            -- tokens recorded is priced at 0, as priced_spend prices it.
            AND NOT (
                (lower(trim(COALESCE(delegation_events.cost_tier_type, ''))) = 'free_local' OR (trim(COALESCE(delegation_events.cost_tier_type, '')) = '' AND lower(trim(COALESCE(delegation_events.cost_tier_name, ''))) IN ('cheap_frontier', 'local')))
                AND COALESCE(cost_usd, 0) = 0
                AND (COALESCE(tokens_input, 0) <> 0 OR COALESCE(tokens_output, 0) <> 0)
            )
            -- OMN-27474 AC38 (operator ruling 2026-12-24): a model id ending
            -- ":free" with a stored cost of exactly 0 and tokens recorded is
            -- priced at 0 on any route, as priced_spend prices it. A missing
            -- cost on one stays unpriced.
            AND NOT (
                lower(trim(COALESCE(NULLIF(delegation_events.model_name, ''), NULLIF(delegation_events.delegated_to, ''), ''))) LIKE '%:free'
                AND delegation_events.cost_usd IS NOT NULL
                AND delegation_events.cost_usd = 0
                AND (COALESCE(tokens_input, 0) <> 0 OR COALESCE(tokens_output, 0) <> 0)
            )
            -- The runs the shared metering refresh folds into runs_unknown_spend:
            -- real data, not returned to the caller, tokens in either direction.
            AND data_source NOT IN ('fixture', 'experiment')
            AND terminal_failure_cause IS DISTINCT FROM 'returned_to_caller'
            AND (COALESCE(tokens_input, 0) <> 0 OR COALESCE(tokens_output, 0) <> 0)
        ) AS unpriced_run
    FROM public.delegation_events
    LEFT JOIN public.savings_priced_models AS pm_exact
      ON pm_exact.model_key
         = COALESCE(NULLIF(model_name, ''), NULLIF(delegated_to, ''), '')
    LEFT JOIN public.savings_priced_models AS pm_lower
      ON pm_lower.model_key
         = lower(COALESCE(NULLIF(model_name, ''), NULLIF(delegated_to, ''), ''))
    LEFT JOIN public.savings_priced_byok_pairs AS byok_pair
      ON byok_pair.backend_id = delegation_events.delegated_to
     AND byok_pair.model_key
         = COALESCE(NULLIF(model_name, ''), NULLIF(delegated_to, ''), '')
    WHERE data_source IS DISTINCT FROM 'experiment'
      AND tenant_id IS NOT NULL
),
combined_sessions AS (
    SELECT
        event_sessions.tenant_id,
        event_sessions.session_id,
        event_sessions.task_type,
        event_sessions.model_name,
        COALESCE(savings_sessions.local_cost_usd, event_sessions.local_cost_usd)
            AS local_cost_usd,
        COALESCE(savings_sessions.cloud_cost_usd, event_sessions.cloud_cost_usd)
            AS cloud_cost_usd,
        COALESCE(
            savings_sessions.counterfactual_baseline_usd,
            event_sessions.counterfactual_baseline_usd
        ) AS counterfactual_baseline_usd,
        COALESCE(savings_sessions.savings_usd, event_sessions.savings_usd)
            AS savings_usd,
        COALESCE(savings_sessions.baseline_model, event_sessions.baseline_model)
            AS baseline_model,
        COALESCE(
            savings_sessions.pricing_manifest_version,
            event_sessions.pricing_manifest_version
        ) AS pricing_manifest_version,
        COALESCE(savings_sessions.savings_method, event_sessions.savings_method)
            AS savings_method,
        COALESCE(savings_sessions.usage_source, event_sessions.usage_source)
            AS usage_source,
        event_sessions.prompt_tokens,
        event_sessions.completion_tokens,
        event_sessions.tokens_to_compliance,
        event_sessions.latency_ms,
        COALESCE(
            GREATEST(event_sessions.created_at, savings_sessions.created_at),
            event_sessions.created_at,
            savings_sessions.created_at
        ) AS created_at,
        event_sessions.prompt_text,
        event_sessions.response_text,
        event_sessions.unpriced_run
    FROM event_sessions
    LEFT JOIN savings_sessions
      ON savings_sessions.session_id = event_sessions.session_id
     AND savings_sessions.tenant_id = event_sessions.tenant_id
    UNION ALL
    SELECT
        savings_sessions.*,
        FALSE AS unpriced_run
    FROM savings_sessions
    WHERE NOT EXISTS (
        SELECT 1
        FROM event_sessions
        WHERE event_sessions.session_id = savings_sessions.session_id
          AND event_sessions.tenant_id = savings_sessions.tenant_id
    )
),
ranked_sessions AS (
    SELECT
        combined_sessions.*,
        ROW_NUMBER() OVER (
            PARTITION BY tenant_id ORDER BY created_at DESC
        ) AS tenant_rank
    FROM combined_sessions
),
limited_sessions AS (
    -- OMN-18851: `prompt_text` and `response_text` are DELIBERATELY ABSENT
    -- from this select list, and this CTE is the only input to the `sessions`
    -- aggregate below; the FILTER there keeps the newest 500. The two fields
    -- stay on delegation_events. An inlined CTE never computes them.
    SELECT
        tenant_id, session_id, task_type, model_name, local_cost_usd,
        cloud_cost_usd, counterfactual_baseline_usd, savings_usd,
        baseline_model, pricing_manifest_version, savings_method, usage_source,
        prompt_tokens, completion_tokens, tokens_to_compliance, latency_ms,
        created_at, unpriced_run, tenant_rank
    FROM ranked_sessions
),
per_tenant AS (
    -- One pass over the tenant's runs gives the totals, the newest run's
    -- labels and the newest 500 sessions. Every step above is referenced so
    -- that a predicate on tenant_id reaches the base tables.
    SELECT
        tenant_id,
        COALESCE(SUM(savings_usd) FILTER (WHERE usage_source = 'measured'), 0)::float AS cumulative_savings_usd,
        COALESCE(SUM(local_cost_usd) FILTER (WHERE usage_source = 'measured'), 0)::float AS cumulative_local_cost_usd,
        COALESCE(SUM(cloud_cost_usd) FILTER (WHERE usage_source = 'measured'), 0)::float AS cumulative_cloud_cost_usd,
        COALESCE(SUM(counterfactual_baseline_usd) FILTER (WHERE usage_source = 'measured'), 0)::float
            AS cumulative_counterfactual_baseline_usd,
        COUNT(*)::int AS session_count,
        COUNT(*) FILTER (WHERE usage_source = 'measured')::int
            AS measured_run_count,
        COUNT(*) FILTER (WHERE usage_source = 'estimated')::int
            AS estimated_run_count,
        COUNT(*) FILTER (WHERE usage_source = 'unknown')::int
            AS unknown_run_count,
        MAX(created_at) AS latest_projection_updated_at,
        COUNT(*) FILTER (WHERE unpriced_run)::int AS unpriced_call_count,
        MAX(baseline_model) FILTER (WHERE tenant_rank = 1) AS baseline_model,
        MAX(pricing_manifest_version) FILTER (WHERE tenant_rank = 1)
            AS pricing_manifest_version,
        jsonb_agg(
            jsonb_build_object(
                'session_id', session_id,
                'task_type', task_type,
                'model_name', model_name,
                'local_cost_usd', local_cost_usd,
                'cloud_cost_usd', cloud_cost_usd,
                'counterfactual_baseline_usd', counterfactual_baseline_usd,
                'savings_usd', savings_usd,
                'baseline_model', baseline_model,
                'pricing_manifest_version', pricing_manifest_version,
                'savings_method', savings_method,
                'usage_source', usage_source,
                'prompt_tokens', prompt_tokens,
                'completion_tokens', completion_tokens,
                'tokens_to_compliance', tokens_to_compliance,
                'latency_ms', latency_ms,
                'created_at', created_at
            ) ORDER BY created_at DESC
        ) FILTER (WHERE tenant_rank <= 500) AS sessions
    FROM limited_sessions
    GROUP BY tenant_id
)
SELECT
    cumulative_savings_usd,
    cumulative_local_cost_usd,
    cumulative_cloud_cost_usd,
    baseline_model,
    COALESCE(pricing_manifest_version, 'runtime-delegation-events')
        AS pricing_manifest_version,
    session_count,
    COALESCE(sessions, '[]'::jsonb) AS sessions,
    COALESCE(latest_projection_updated_at, NOW()) AS captured_at,
    TRUE AS provisioned,
    latest_projection_updated_at,
    cumulative_counterfactual_baseline_usd,
    tenant_id,
    unpriced_call_count,
    measured_run_count,
    estimated_run_count,
    unknown_run_count
FROM per_tenant;

ALTER VIEW public.projection_delegation_savings SET (security_invoker = true);

-- From 093_savings_series_recorded_model.sql.
CREATE OR REPLACE VIEW public.projection_delegation_savings_series AS
WITH savings_sessions AS (
    SELECT
        CASE WHEN tenant_id = 'omninode'
            THEN '820272f9-4aaf-5add-a2df-0af942852ab2'
            ELSE tenant_id::text
        END AS tenant_id,
        session_id,
        COALESCE(task_type, '') AS task_type,
        model_local AS model_name,
        local_cost_usd::float AS local_cost_usd,
        cloud_cost_usd::float AS cloud_cost_usd,
        savings_usd::float AS savings_usd,
        model_cloud_baseline AS baseline_model,
        COALESCE(pricing_manifest_version, 'savings-estimated')
            AS pricing_manifest_version,
        COALESCE(savings_method, 'estimated') AS savings_method,
        COALESCE(usage_source, 'unknown') AS usage_source,
        prompt_tokens::int AS prompt_tokens,
        completion_tokens::int AS completion_tokens,
        NULL::int AS tokens_to_compliance,
        NULL::int AS latency_ms,
        created_at,
        NULL::text AS prompt_text,
        NULL::text AS response_text,
        NULL::text AS cost_tier_name
    FROM public.savings_estimates
    WHERE tenant_id IS NOT NULL
      AND NOT EXISTS (
        SELECT 1 FROM public.delegation_events AS excluded
        WHERE excluded.correlation_id = savings_estimates.session_id
          AND excluded.tenant_id::text =
              CASE WHEN savings_estimates.tenant_id = 'omninode'
                   THEN '820272f9-4aaf-5add-a2df-0af942852ab2'
                   ELSE savings_estimates.tenant_id::text END
          AND excluded.data_source = 'experiment'
    )
),
event_sessions AS (
    SELECT
        tenant_id::text AS tenant_id,
        COALESCE(NULLIF(session_id, ''), NULLIF(correlation_id, ''), id::text)
            AS session_id,
        COALESCE(task_type, '') AS task_type,
        COALESCE(NULLIF(model_name, ''), NULLIF(delegated_to, ''), 'local')
            AS model_name,
        COALESCE(cost_usd, 0)::float AS local_cost_usd,
        (COALESCE(cost_usd, 0) + COALESCE(cost_savings_usd, 0))::float
            AS cloud_cost_usd,
        COALESCE(cost_savings_usd, 0)::float AS savings_usd,
        NULL::text AS baseline_model,
        pricing_manifest_version::text AS pricing_manifest_version,
        CASE WHEN cost_measurement_source IN (
                'metered', 'free_local', 'budgeted_in_budget',
                'budgeted_overage', 'budgeted_split')
            THEN 'measured' ELSE 'estimated' END AS savings_method,
        CASE
            WHEN cost_measurement_source IN (
                'metered', 'free_local', 'budgeted_in_budget',
                'budgeted_overage', 'budgeted_split') THEN 'measured'
            WHEN cost_measurement_source = 'manifest_compute' THEN 'estimated'
            ELSE 'unknown'
        END AS usage_source,
        COALESCE(tokens_input, 0)::int AS prompt_tokens,
        COALESCE(tokens_output, 0)::int AS completion_tokens,
        NULLIF(tokens_to_compliance, 0)::int AS tokens_to_compliance,
        COALESCE(delegation_latency_ms, latency_ms)::int AS latency_ms,
        COALESCE(created_at, timestamp) AS created_at,
        prompt_text,
        response_text,
        NULLIF(cost_tier_name, '') AS cost_tier_name
    FROM public.delegation_events
    WHERE tenant_id IS NOT NULL
      AND data_source IS DISTINCT FROM 'experiment'
),
event_tiers AS (
    SELECT
        tenant_id,
        session_id,
        (array_agg(cost_tier_name ORDER BY created_at DESC)
            FILTER (WHERE cost_tier_name IS NOT NULL))[1] AS cost_tier_name
    FROM event_sessions
    GROUP BY tenant_id, session_id
),
combined_sessions AS (
    SELECT
        savings_sessions.tenant_id,
        savings_sessions.session_id,
        savings_sessions.task_type,
        savings_sessions.model_name,
        savings_sessions.local_cost_usd,
        savings_sessions.cloud_cost_usd,
        savings_sessions.savings_usd,
        savings_sessions.baseline_model,
        savings_sessions.pricing_manifest_version,
        savings_sessions.savings_method,
        savings_sessions.usage_source,
        savings_sessions.prompt_tokens,
        savings_sessions.completion_tokens,
        savings_sessions.tokens_to_compliance,
        savings_sessions.latency_ms,
        savings_sessions.created_at,
        savings_sessions.prompt_text,
        savings_sessions.response_text,
        COALESCE(event_tiers.cost_tier_name, savings_sessions.cost_tier_name)
            AS cost_tier_name
    FROM savings_sessions
    LEFT JOIN event_tiers
      ON event_tiers.tenant_id = savings_sessions.tenant_id
     AND event_tiers.session_id = savings_sessions.session_id
    UNION ALL
    SELECT event_sessions.*
    FROM event_sessions
    WHERE NOT EXISTS (
        SELECT 1
        FROM savings_sessions
        WHERE savings_sessions.tenant_id = event_sessions.tenant_id
          AND savings_sessions.session_id = event_sessions.session_id
    )
      AND event_sessions.baseline_model IS NOT NULL
),
classified_sessions AS (
    SELECT
        *,
        CASE
            WHEN cost_tier_name = 'local' THEN 'local'
            WHEN cost_tier_name IN ('cheap_cloud', 'cheap_frontier') THEN 'cheap'
            WHEN cost_tier_name = 'claude' THEN 'premium'
            ELSE NULL
        END AS tier_bucket
    FROM combined_sessions
)
SELECT
    date_trunc('day', created_at) AS bucket,
    COALESCE(SUM(local_cost_usd), 0)::float AS actual_cost_usd,
    COALESCE(SUM(cloud_cost_usd), 0)::float AS baseline_cost_usd,
    COALESCE(SUM(savings_usd), 0)::float AS savings_usd,
    COUNT(*)::int AS task_count,
    COALESCE(
        COUNT(*) FILTER (WHERE tier_bucket = 'local')::float
        / NULLIF(COUNT(*) FILTER (WHERE tier_bucket IS NOT NULL), 0),
        0
    )::float AS local_pct,
    COALESCE(
        COUNT(*) FILTER (WHERE tier_bucket = 'cheap')::float
        / NULLIF(COUNT(*) FILTER (WHERE tier_bucket IS NOT NULL), 0),
        0
    )::float AS cheap_pct,
    COALESCE(
        COUNT(*) FILTER (WHERE tier_bucket = 'premium')::float
        / NULLIF(COUNT(*) FILTER (WHERE tier_bucket IS NOT NULL), 0),
        0
    )::float AS prem_pct,
    tenant_id
FROM classified_sessions
GROUP BY 1, tenant_id
ORDER BY 1, tenant_id;

-- CREATE OR REPLACE VIEW resets omitted view options, so the replacement above has
-- dropped security_invoker (OMN-19808: the same reset after 089 and 090). Without it
-- the view reads with its owner's rights and bypasses the tenant row-level security
-- on savings_estimates and delegation_events. Set it back in the same migration.
ALTER VIEW public.projection_delegation_savings_series SET (security_invoker = true);

CREATE OR REPLACE VIEW public.projection_cost_savings_overview AS
WITH raw_savings_runs AS NOT MATERIALIZED (
    SELECT
        id,
        CASE WHEN tenant_id = 'omninode' THEN '820272f9-4aaf-5add-a2df-0af942852ab2'
             ELSE tenant_id::text END AS tenant_id,
        session_id AS correlation_id,
        session_id,
        COALESCE(NULLIF(task_type, ''), 'savings-estimated') AS task_type,
        COALESCE(NULLIF(model_local, ''), 'local') AS model_id,
        COALESCE(NULLIF(model_local, ''), 'Local model') AS display_name,
        local_cost_usd::float AS cost_usd,
        cloud_cost_usd::float AS baseline_cost_usd,
        savings_usd::float AS savings_usd,
        COALESCE(prompt_tokens, 0)::int AS prompt_tokens,
        COALESCE(completion_tokens, 0)::int AS completion_tokens,
        NULL::int AS tokens_to_compliance,
        NULL::int AS latency_ms,
        NULL::boolean AS quality_gate_passed,
        NULL::text AS cost_tier_name,
        COALESCE(usage_source, 'unknown') AS token_provenance,
        COALESCE(updated_at, created_at, event_timestamp)::timestamptz
            AS projected_at
    FROM public.savings_estimates
    WHERE NOT EXISTS (
        SELECT 1 FROM public.delegation_events AS excluded
        WHERE excluded.correlation_id = savings_estimates.session_id
          AND excluded.tenant_id::text =
              CASE WHEN savings_estimates.tenant_id = 'omninode'
                   THEN '820272f9-4aaf-5add-a2df-0af942852ab2'
                   ELSE savings_estimates.tenant_id::text END
          AND excluded.data_source = 'experiment'
    )
      AND tenant_id IS NOT NULL
      AND session_id IS NOT NULL
),
savings_runs AS NOT MATERIALIZED (
    SELECT DISTINCT ON (tenant_id, correlation_id)
        tenant_id, correlation_id, session_id, task_type, model_id, display_name,
        cost_usd, baseline_cost_usd, savings_usd, prompt_tokens,
        completion_tokens, tokens_to_compliance, latency_ms, quality_gate_passed,
        cost_tier_name, token_provenance, projected_at
    FROM raw_savings_runs
    ORDER BY tenant_id, correlation_id, projected_at DESC, id DESC
),
event_runs AS NOT MATERIALIZED (
    SELECT
        tenant_id::text AS tenant_id,
        COALESCE(NULLIF(correlation_id, ''), NULLIF(session_id, ''), id::text)
            AS correlation_id,
        COALESCE(NULLIF(session_id, ''), NULLIF(correlation_id, ''), id::text)
            AS session_id,
        COALESCE(NULLIF(task_type, ''), 'delegation') AS task_type,
        COALESCE(NULLIF(model_name, ''), NULLIF(delegated_to, ''), 'local')
            AS model_id,
        COALESCE(NULLIF(model_name, ''), NULLIF(delegated_to, ''), 'Local model')
            AS display_name,
        COALESCE(cost_usd, 0)::float AS cost_usd,
        (COALESCE(cost_usd, 0) + COALESCE(cost_savings_usd, 0))::float
            AS baseline_cost_usd,
        COALESCE(cost_savings_usd, 0)::float AS savings_usd,
        COALESCE(tokens_input, 0)::int AS prompt_tokens,
        COALESCE(tokens_output, 0)::int AS completion_tokens,
        NULLIF(tokens_to_compliance, 0)::int AS tokens_to_compliance,
        COALESCE(delegation_latency_ms, latency_ms)::int AS latency_ms,
        quality_gate_passed,
        cost_tier_name::text AS cost_tier_name,
        CASE
            WHEN cost_measurement_source IN (
                'metered', 'free_local', 'budgeted_in_budget',
                'budgeted_overage', 'budgeted_split') THEN 'measured'
            WHEN cost_measurement_source = 'manifest_compute' THEN 'estimated'
            ELSE 'unknown'
        END AS token_provenance,
        COALESCE(created_at, timestamp)::timestamptz AS projected_at
    FROM public.delegation_events
    WHERE data_source IS DISTINCT FROM 'experiment'
      AND tenant_id IS NOT NULL
),
combined_runs AS (
    SELECT
        event_runs.tenant_id,
        event_runs.correlation_id,
        event_runs.session_id,
        event_runs.task_type,
        event_runs.model_id,
        event_runs.display_name,
        COALESCE(savings_runs.cost_usd, event_runs.cost_usd) AS cost_usd,
        COALESCE(savings_runs.baseline_cost_usd, event_runs.baseline_cost_usd)
            AS baseline_cost_usd,
        COALESCE(savings_runs.savings_usd, event_runs.savings_usd)
            AS savings_usd,
        event_runs.prompt_tokens,
        event_runs.completion_tokens,
        event_runs.tokens_to_compliance,
        event_runs.latency_ms,
        event_runs.quality_gate_passed,
        event_runs.cost_tier_name,
        CASE WHEN savings_runs.correlation_id IS NOT NULL
            THEN savings_runs.token_provenance
            ELSE event_runs.token_provenance
        END AS token_provenance,
        COALESCE(
            GREATEST(event_runs.projected_at, savings_runs.projected_at),
            event_runs.projected_at,
            savings_runs.projected_at
        )
            AS projected_at
    FROM event_runs
    LEFT JOIN savings_runs
      ON savings_runs.correlation_id = event_runs.correlation_id
     AND savings_runs.tenant_id = event_runs.tenant_id
    UNION ALL
    SELECT savings_runs.*
    FROM savings_runs
    WHERE NOT EXISTS (
        SELECT 1
        FROM event_runs
        WHERE event_runs.correlation_id = savings_runs.correlation_id
          AND event_runs.tenant_id = savings_runs.tenant_id
    )
),
ranked_runs AS (
    SELECT
        combined_runs.*,
        ROW_NUMBER() OVER (
            PARTITION BY tenant_id
            ORDER BY projected_at DESC, correlation_id DESC, session_id DESC
        ) AS tenant_rank
    FROM combined_runs
),
per_model AS (
    -- One pass over the tenant's runs: a partial total per model, and the
    -- recent runs that fall in it. totals adds the partials up. Every step
    -- is referenced once, so a predicate on tenant_id reaches the base tables.
    SELECT
        tenant_id,
        model_id,
        display_name,
        COUNT(*)::int AS task_count,
        SUM(prompt_tokens + completion_tokens) AS model_tokens,
        SUM(prompt_tokens) AS model_tokens_input,
        SUM(completion_tokens) AS model_tokens_output,
        (SUM(cost_usd) FILTER (WHERE token_provenance = 'measured'))::float AS cost_usd,
        (SUM(baseline_cost_usd) FILTER (WHERE token_provenance = 'measured'))::float AS baseline_cost_usd,
        (SUM(savings_usd) FILTER (WHERE token_provenance = 'measured'))::float AS savings_usd,
        SUM(COALESCE(tokens_to_compliance, 0)) FILTER (WHERE token_provenance = 'measured')
            AS compliance_tokens,
        COUNT(*) FILTER (WHERE token_provenance = 'measured') AS measured_runs,
        COUNT(*) FILTER (WHERE token_provenance = 'estimated') AS estimated_runs,
        COUNT(*) FILTER (WHERE token_provenance = 'unknown') AS unknown_runs,
        COUNT(*) FILTER (WHERE prompt_tokens + completion_tokens = 0) AS zero_token_runs,
        SUM(prompt_tokens + completion_tokens) FILTER (
            WHERE token_provenance = 'measured' AND cost_tier_name = 'local'
        ) AS local_tokens,
        SUM(prompt_tokens + completion_tokens) FILTER (
            WHERE token_provenance = 'measured' AND cost_tier_name IN (
                'local', 'cheap_cloud', 'cheap_frontier', 'claude'
            )
        ) AS tier_tokens,
        MAX(projected_at) AS latest_at,
        jsonb_agg(
            jsonb_build_object(
                'rank', tenant_rank,
                'run', jsonb_build_object(
                    'session_id', session_id,
                    'task_type', task_type,
                    'model_name', display_name,
                    'prompt_tokens', prompt_tokens,
                    'completion_tokens', completion_tokens,
                    'total_tokens', prompt_tokens + completion_tokens,
                    'savings_usd', savings_usd,
                    'latency_ms', latency_ms,
                    'created_at', projected_at,
                    'token_provenance', token_provenance,
                    'correlation_id', correlation_id,
                    'cost_usd', cost_usd,
                    'cost_savings_usd', savings_usd,
                    'quality_gate_passed', quality_gate_passed,
                    'tokens_to_compliance', tokens_to_compliance,
                    'cost_tier_name', cost_tier_name
                )
            )
        ) FILTER (WHERE tenant_rank <= 20) AS recent
    FROM ranked_runs
    GROUP BY tenant_id, model_id, display_name
),
totals AS (
    SELECT
        tenant_id,
        SUM(cost_usd)::float AS total_cost_usd,
        SUM(baseline_cost_usd)::float AS total_baseline_cost_usd,
        SUM(savings_usd)::float AS total_savings_usd,
        COALESCE(SUM(model_tokens), 0)::int AS tokens_total,
        COALESCE(SUM(model_tokens_input), 0)::int AS tokens_input_total,
        COALESCE(SUM(model_tokens_output), 0)::int AS tokens_output_total,
        COALESCE(SUM(compliance_tokens), 0)::int AS tokens_to_compliance,
        SUM(measured_runs)::int AS measured_run_count,
        SUM(estimated_runs)::int AS estimated_run_count,
        SUM(unknown_runs)::int AS unknown_run_count,
        SUM(zero_token_runs)::int AS zero_token_run_count,
        SUM(task_count)::int AS run_count,
        COALESCE(SUM(local_tokens), 0)::float AS local_tier_tokens,
        COALESCE(SUM(tier_tokens), 0)::float AS tiered_tokens,
        MAX(latest_at) AS latest_projection_updated_at,
        jsonb_agg(
            jsonb_build_object(
                'model_id', model_id,
                'display_name', display_name,
                'execution_mode', 'delegated',
                'task_count', task_count,
                'tokens_total', COALESCE(model_tokens, 0)::int,
                'cost_usd', cost_usd,
                'baseline_cost_usd', baseline_cost_usd,
                'savings_usd', savings_usd,
                'savings_pct', CASE WHEN baseline_cost_usd IS NULL THEN NULL
                    WHEN baseline_cost_usd > 0
                    THEN savings_usd / baseline_cost_usd ELSE 0 END,
                'runtime_address', NULL,
                'evidence_ref', NULL
            )
            ORDER BY savings_usd DESC, display_name
        ) AS model_rows,
        jsonb_path_query_array(
            COALESCE(jsonb_agg(recent) FILTER (WHERE recent IS NOT NULL), '[]'::jsonb),
            '$[*][*]'
        ) AS recent_candidates
    FROM per_model
    GROUP BY tenant_id
)
SELECT
    'all'::text AS "window",
    totals.total_cost_usd,
    totals.total_baseline_cost_usd,
    totals.total_savings_usd,
    CASE WHEN totals.total_baseline_cost_usd IS NULL THEN NULL
        WHEN totals.total_baseline_cost_usd > 0
        THEN totals.total_savings_usd / totals.total_baseline_cost_usd
        ELSE 0
    END AS savings_rate,
    totals.tokens_total,
    totals.tokens_to_compliance,
    COALESCE(totals.local_tier_tokens / NULLIF(totals.tiered_tokens, 0), 0)::float
        AS local_token_pct,
    COALESCE(totals.latest_projection_updated_at, NOW()) AS captured_at,
    COALESCE(totals.model_rows, '[]'::jsonb) AS rows,
    COALESCE(
        (
            SELECT jsonb_agg(c.item -> 'run' ORDER BY (c.item ->> 'rank')::int)
            FROM jsonb_array_elements(totals.recent_candidates) AS c(item)
        ),
        '[]'::jsonb
    ) AS recent_runs,
    (totals.measured_run_count) AS measured_run_count,
    (totals.zero_token_run_count) AS zero_token_run_count,
    CASE WHEN totals.estimated_run_count + totals.unknown_run_count > 0
        THEN jsonb_build_array(
            totals.estimated_run_count || ' estimated and ' || totals.unknown_run_count
            || ' unknown run(s) excluded; monetary totals use measured runs;'
            || ' tokens and run counts include every run'
        ) ELSE '[]'::jsonb END
    || CASE WHEN totals.zero_token_run_count > 0 THEN jsonb_build_array(
        totals.zero_token_run_count || ' run(s) carry no served-token counts;'
        || ' measured totals follow stored provenance, not token presence'
    ) ELSE '[]'::jsonb END
    || CASE WHEN totals.tokens_total > 0 AND totals.tiered_tokens = 0 THEN jsonb_build_array(
        'No measured run carries a serving tier; local_token_pct is'
        || ' unmeasured and reported as zero'
    ) ELSE '[]'::jsonb END AS warnings,
    (totals.run_count > 0) AS provisioned,
    totals.latest_projection_updated_at,
    totals.tenant_id,
    totals.estimated_run_count,
    totals.unknown_run_count,
    totals.run_count,
    totals.tokens_input_total,
    totals.tokens_output_total
FROM totals
;

ALTER VIEW public.projection_cost_savings_overview SET (security_invoker = true);
GRANT SELECT ON public.projection_cost_savings_overview TO app_dashboard;
GRANT SELECT ON public.projection_cost_savings_overview TO tenant_projection_writer;

COMMIT;
