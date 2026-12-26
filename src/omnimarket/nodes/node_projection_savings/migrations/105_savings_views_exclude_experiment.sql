-- OMN-23169: leave synthetic runs (delegation_events.data_source 'experiment') out of the
-- delegation savings and savings series views.
--
-- Each view below is the latest definition of its source migration with one change: every
-- read of delegation_events skips experiment rows, and every read of savings_estimates
-- skips the estimate of an experiment run, the rule the tenant totals reader applies.
-- IS DISTINCT FROM keeps a row whose data_source is NULL. CREATE OR REPLACE VIEW cannot
-- drop a column, so the series view keeps the shape a shipped database holds: the eight
-- earlier columns and tenant_id, one row per day and tenant (OMN-17882). Each source's
-- security_invoker setting is restated.

BEGIN;

-- From 104_delegation_savings_free_model_zero.sql (OMN-27474), which omnibase_infra dev
-- already vendors: replacing the view from 103 would drop its ":free" pricing rule.
CREATE OR REPLACE VIEW public.projection_delegation_savings AS
WITH raw_savings_sessions AS (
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
          AND excluded.data_source = 'experiment'
    )
      AND tenant_id IS NOT NULL
      AND session_id IS NOT NULL
),
savings_sessions AS (
    SELECT
        tenant_id, session_id, task_type, model_name, local_cost_usd,
        cloud_cost_usd, counterfactual_baseline_usd, savings_usd,
        baseline_model, pricing_manifest_version, savings_method, usage_source,
        prompt_tokens, completion_tokens, tokens_to_compliance, latency_ms,
        created_at, prompt_text, response_text
    FROM (
        SELECT
            raw_savings_sessions.*,
            ROW_NUMBER() OVER (
                PARTITION BY tenant_id, session_id
                ORDER BY projected_at DESC, id DESC
            ) AS tenant_session_rank
        FROM raw_savings_sessions
    ) ranked
    WHERE tenant_session_rank = 1
),
event_sessions AS (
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
            -- priced_spend's rule: a stored cost is spend only when the manifest
            -- names the model that ran (exact key, else lower case), and a positive
            -- cost on a model it lists as free is not a price.
            (
                cost_usd IS NULL
                OR COALESCE(pm_exact.free, pm_lower.free) IS NULL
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
    -- aggregate below. They are still carried by `combined_sessions` and
    -- `ranked_sessions`, which no aggregate reads; dropping them HERE is what
    -- keeps them out of `to_jsonb(limited_sessions)`. Migration 090 records
    -- the measured snapshot size that made this necessary.
    --
    -- The two fields are not lost. They stay on `delegation_events` and are
    -- served per correlation by the projection API's `?correlation_id=`
    -- route, which is the canonical render surface for them; no dashboard
    -- component reads either field off this sessions array. An unbounded
    -- artifact belongs behind a reference, not inside a snapshot that is
    -- republished on every event -- the same call
    -- `sqlite_metering_reader.py` already makes for the same two columns.
    SELECT
        tenant_id, session_id, task_type, model_name, local_cost_usd,
        cloud_cost_usd, counterfactual_baseline_usd, savings_usd,
        baseline_model, pricing_manifest_version, savings_method, usage_source,
        prompt_tokens, completion_tokens, tokens_to_compliance, latency_ms,
        created_at
    FROM ranked_sessions
    WHERE tenant_rank <= 500
),
totals AS (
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
        COUNT(*) FILTER (WHERE unpriced_run)::int AS unpriced_call_count
    FROM combined_sessions
    GROUP BY tenant_id
),
sessions AS (
    -- `- 'tenant_id'` keeps the element shape byte-identical to what consumers
    -- read today: the tenant is the ROW's identity, not a field of each
    -- session, and every element of this array belongs to the row's tenant by
    -- construction.
    SELECT
        tenant_id,
        COALESCE(
            jsonb_agg(
                to_jsonb(limited_sessions) - 'tenant_id' ORDER BY created_at DESC
            ),
            '[]'::jsonb
        ) AS rows
    FROM limited_sessions
    GROUP BY tenant_id
),
latest AS (
    SELECT tenant_id, baseline_model, pricing_manifest_version
    FROM (
        SELECT
            tenant_id,
            baseline_model,
            pricing_manifest_version,
            ROW_NUMBER() OVER (
                PARTITION BY tenant_id ORDER BY created_at DESC
            ) AS tenant_rank
        FROM combined_sessions
    ) ranked
    WHERE tenant_rank = 1
)
SELECT
    totals.cumulative_savings_usd,
    totals.cumulative_local_cost_usd,
    totals.cumulative_cloud_cost_usd,
    latest.baseline_model AS baseline_model,
    COALESCE(latest.pricing_manifest_version, 'runtime-delegation-events')
        AS pricing_manifest_version,
    totals.session_count,
    COALESCE(sessions.rows, '[]'::jsonb) AS sessions,
    COALESCE(totals.latest_projection_updated_at, NOW()) AS captured_at,
    TRUE AS provisioned,
    totals.latest_projection_updated_at,
    totals.cumulative_counterfactual_baseline_usd,
    totals.tenant_id,
    totals.unpriced_call_count,
    totals.measured_run_count,
    totals.estimated_run_count,
    totals.unknown_run_count
FROM totals
LEFT JOIN sessions ON sessions.tenant_id = totals.tenant_id
LEFT JOIN latest ON latest.tenant_id = totals.tenant_id;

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

COMMIT;
