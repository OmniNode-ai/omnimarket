-- SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
-- SPDX-License-Identifier: MIT
-- OMN-27474 AC7: the revision after delegation_savings_view_one_unpriced_population.sql (OMN-26413). One change,
-- nothing else: a run on a free model or a free route with a cost of 0 or none and tokens recorded is priced at 0, as priced_spend
-- prices it (operator rulings 2026-12-17, "yes free = $0" and "yes local models also $0"). A run is free when a
-- model id it records ends in ":free", the pricing manifest lists its model as free, it records the free_local tier
-- type, or, recording no tier type, its tier is one the routing registry declares free_local; a model the manifest
-- lists as free with no stored cost is priced at 0 too (a stored 0 on it was already a price). The two free_local
-- tiers are named here; tests/unit/projection/test_free_tiers_match_registry_omn27474.py fails when
-- routing_tiers.yaml declares a different set, and a new set is a new revision. A positive cost on a free run is
-- still no price. Every served field keeps its name and type, so the headline, this view and model-routing serve
-- the same unpriced count.
--
-- Applied as the store step omn27474_delegation_savings_free_runs_zero after
-- omn26413_delegation_savings_one_unpriced_population; a later revision is a new step.
CREATE VIEW projection_delegation_savings AS
WITH call_usage AS (
    SELECT
        correlation_id,
        CASE
            WHEN SUM(CASE WHEN usage_source IN ('measured', 'estimated')
                THEN 0 ELSE 1 END) > 0 THEN 'unknown'
            WHEN SUM(CASE WHEN usage_source = 'measured' THEN 1 ELSE 0 END)
                = COUNT(*) THEN 'measured'
            ELSE 'estimated'
        END AS usage_source
    FROM llm_call_metrics
    GROUP BY correlation_id
),
store_calls AS (
    SELECT EXISTS (SELECT 1 FROM llm_call_metrics) AS any_call
),
event_sessions AS (
    SELECT
        events.tenant_id AS tenant_id,
        COALESCE(NULLIF(events.correlation_id, ''), NULLIF(events.session_id, ''),
            CAST(events.id AS TEXT)) AS session_id,
        COALESCE(events.task_type, '') AS task_type,
        COALESCE(NULLIF(events.model_name, ''), NULLIF(events.delegated_to, ''), 'local')
            AS model_name,
        CAST(CASE WHEN (lower(trim(COALESCE(events.model_name, ''))) LIKE '%:free' OR lower(trim(COALESCE(events.delegated_to, ''))) LIKE '%:free' OR lower(trim(COALESCE(events.routed_model, ''))) LIKE '%:free' OR lower(trim(COALESCE(events.cost_tier_type, ''))) = 'free_local' OR (trim(COALESCE(events.cost_tier_type, '')) = '' AND lower(trim(COALESCE(events.cost_tier_name, ''))) IN ('cheap_frontier', 'local'))) AND COALESCE(events.cost_usd, 0) = 0 AND (CAST(COALESCE(events.tokens_input, 0) AS INTEGER) <> 0 OR CAST(COALESCE(events.tokens_output, 0) AS INTEGER) <> 0) THEN 0.0 WHEN COALESCE(pm_exact.free, pm_lower.free) = 1 AND events.cost_usd IS NULL AND (CAST(COALESCE(events.tokens_input, 0) AS INTEGER) <> 0 OR CAST(COALESCE(events.tokens_output, 0) AS INTEGER) <> 0) THEN 0.0 WHEN COALESCE(pm_exact.free, pm_lower.free) IS NULL OR (events.cost_usd > 0 AND COALESCE(pm_exact.free, pm_lower.free) = 1) THEN NULL ELSE events.cost_usd END AS REAL) AS local_cost_usd,
        CAST(COALESCE(CASE WHEN (lower(trim(COALESCE(events.model_name, ''))) LIKE '%:free' OR lower(trim(COALESCE(events.delegated_to, ''))) LIKE '%:free' OR lower(trim(COALESCE(events.routed_model, ''))) LIKE '%:free' OR lower(trim(COALESCE(events.cost_tier_type, ''))) = 'free_local' OR (trim(COALESCE(events.cost_tier_type, '')) = '' AND lower(trim(COALESCE(events.cost_tier_name, ''))) IN ('cheap_frontier', 'local'))) AND COALESCE(events.cost_usd, 0) = 0 AND (CAST(COALESCE(events.tokens_input, 0) AS INTEGER) <> 0 OR CAST(COALESCE(events.tokens_output, 0) AS INTEGER) <> 0) THEN 0.0 WHEN COALESCE(pm_exact.free, pm_lower.free) = 1 AND events.cost_usd IS NULL AND (CAST(COALESCE(events.tokens_input, 0) AS INTEGER) <> 0 OR CAST(COALESCE(events.tokens_output, 0) AS INTEGER) <> 0) THEN 0.0 WHEN COALESCE(pm_exact.free, pm_lower.free) IS NULL OR (events.cost_usd > 0 AND COALESCE(pm_exact.free, pm_lower.free) = 1) THEN NULL ELSE events.cost_usd END, 0) + COALESCE(CASE WHEN COALESCE(events.terminal_failure_cause, '') <> '' THEN 0.0
            ELSE CAST(events.modelled_savings_usd AS REAL) END, 0) AS REAL)
            AS cloud_cost_usd,
        CAST(COALESCE(CASE WHEN (lower(trim(COALESCE(events.model_name, ''))) LIKE '%:free' OR lower(trim(COALESCE(events.delegated_to, ''))) LIKE '%:free' OR lower(trim(COALESCE(events.routed_model, ''))) LIKE '%:free' OR lower(trim(COALESCE(events.cost_tier_type, ''))) = 'free_local' OR (trim(COALESCE(events.cost_tier_type, '')) = '' AND lower(trim(COALESCE(events.cost_tier_name, ''))) IN ('cheap_frontier', 'local'))) AND COALESCE(events.cost_usd, 0) = 0 AND (CAST(COALESCE(events.tokens_input, 0) AS INTEGER) <> 0 OR CAST(COALESCE(events.tokens_output, 0) AS INTEGER) <> 0) THEN 0.0 WHEN COALESCE(pm_exact.free, pm_lower.free) = 1 AND events.cost_usd IS NULL AND (CAST(COALESCE(events.tokens_input, 0) AS INTEGER) <> 0 OR CAST(COALESCE(events.tokens_output, 0) AS INTEGER) <> 0) THEN 0.0 WHEN COALESCE(pm_exact.free, pm_lower.free) IS NULL OR (events.cost_usd > 0 AND COALESCE(pm_exact.free, pm_lower.free) = 1) THEN NULL ELSE events.cost_usd END, 0) + COALESCE(CASE WHEN COALESCE(events.terminal_failure_cause, '') <> '' THEN 0.0
            ELSE CAST(events.modelled_savings_usd AS REAL) END, 0) AS REAL)
            AS counterfactual_baseline_usd,
        CASE WHEN COALESCE(events.terminal_failure_cause, '') <> '' THEN 0.0
            ELSE CAST(events.modelled_savings_usd AS REAL) END AS savings_usd,
        CAST(events.savings_baseline_model AS TEXT) AS baseline_model,
        CAST(COALESCE(events.savings_pricing_manifest_version, events.pricing_manifest_version)
            AS TEXT) AS pricing_manifest_version,
        CASE WHEN COALESCE(call_usage.usage_source, CASE WHEN store_calls.any_call THEN 'unknown' ELSE 'measured' END) = 'measured'
            THEN 'measured' ELSE 'estimated' END AS savings_method,
        COALESCE(call_usage.usage_source, CASE WHEN store_calls.any_call THEN 'unknown' ELSE 'measured' END) AS usage_source,
        CAST(COALESCE(events.tokens_input, 0) AS INTEGER) AS prompt_tokens,
        CAST(COALESCE(events.tokens_output, 0) AS INTEGER) AS completion_tokens,
        CAST(NULLIF(events.tokens_to_compliance, 0) AS INTEGER) AS tokens_to_compliance,
        CAST(COALESCE(events.delegation_latency_ms, events.latency_ms) AS INTEGER)
            AS latency_ms,
        COALESCE(events.created_at, events.timestamp) AS created_at,
        CASE WHEN (CASE WHEN (lower(trim(COALESCE(events.model_name, ''))) LIKE '%:free' OR lower(trim(COALESCE(events.delegated_to, ''))) LIKE '%:free' OR lower(trim(COALESCE(events.routed_model, ''))) LIKE '%:free' OR lower(trim(COALESCE(events.cost_tier_type, ''))) = 'free_local' OR (trim(COALESCE(events.cost_tier_type, '')) = '' AND lower(trim(COALESCE(events.cost_tier_name, ''))) IN ('cheap_frontier', 'local'))) AND COALESCE(events.cost_usd, 0) = 0 AND (CAST(COALESCE(events.tokens_input, 0) AS INTEGER) <> 0 OR CAST(COALESCE(events.tokens_output, 0) AS INTEGER) <> 0) THEN 0.0 WHEN COALESCE(pm_exact.free, pm_lower.free) = 1 AND events.cost_usd IS NULL AND (CAST(COALESCE(events.tokens_input, 0) AS INTEGER) <> 0 OR CAST(COALESCE(events.tokens_output, 0) AS INTEGER) <> 0) THEN 0.0 WHEN COALESCE(pm_exact.free, pm_lower.free) IS NULL OR (events.cost_usd > 0 AND COALESCE(pm_exact.free, pm_lower.free) = 1) THEN NULL ELSE events.cost_usd END) IS NULL
            AND (events.data_source IS NOT 'experiment')
            AND (events.data_source IS NOT 'fixture')
            AND (events.terminal_failure_cause IS NOT 'returned_to_caller')
            AND (CAST(COALESCE(events.tokens_input, 0) AS INTEGER) <> 0 OR CAST(COALESCE(events.tokens_output, 0) AS INTEGER) <> 0)
            AND (COALESCE(call_usage.usage_source, CASE WHEN store_calls.any_call THEN 'unrecorded' ELSE 'measured' END) = 'measured')
            THEN 1 ELSE 0 END AS unpriced
    FROM delegation_events AS events
    LEFT JOIN local_priced_models AS pm_exact ON pm_exact.model_key = COALESCE(NULLIF(events.model_name, ''), NULLIF(events.delegated_to, ''), '')
    LEFT JOIN local_priced_models AS pm_lower ON pm_lower.model_key = lower(COALESCE(NULLIF(events.model_name, ''), NULLIF(events.delegated_to, ''), ''))
    LEFT JOIN call_usage ON call_usage.correlation_id = events.correlation_id
    CROSS JOIN store_calls
    WHERE events.tenant_id IS NOT NULL
),
ranked_sessions AS (
    SELECT
        event_sessions.*,
        ROW_NUMBER() OVER (
            PARTITION BY tenant_id ORDER BY created_at DESC
        ) AS tenant_rank
    FROM event_sessions
),
limited_sessions AS (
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
        CAST(COALESCE(SUM(CASE WHEN usage_source = 'measured' THEN savings_usd END), 0) AS REAL) AS cumulative_savings_usd,
        CAST(COALESCE(SUM(CASE WHEN usage_source = 'measured' THEN local_cost_usd END), 0) AS REAL) AS cumulative_local_cost_usd,
        CAST(COALESCE(SUM(CASE WHEN usage_source = 'measured' THEN cloud_cost_usd END), 0) AS REAL) AS cumulative_cloud_cost_usd,
        CAST(COALESCE(SUM(CASE WHEN usage_source = 'measured' THEN counterfactual_baseline_usd END), 0) AS REAL)
            AS cumulative_counterfactual_baseline_usd,
        COUNT(*) AS session_count,
        SUM(CASE WHEN usage_source = 'measured' THEN 1 ELSE 0 END)
            AS measured_run_count,
        SUM(CASE WHEN usage_source = 'estimated' THEN 1 ELSE 0 END)
            AS estimated_run_count,
        SUM(CASE WHEN usage_source = 'unknown' THEN 1 ELSE 0 END)
            AS unknown_run_count,
        SUM(unpriced) AS unpriced_call_count,
        MAX(created_at) AS latest_projection_updated_at
    FROM event_sessions
    GROUP BY tenant_id
),
sessions AS (
    SELECT
        tenant_id,
        json_group_array(json_object(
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
        )) AS rows
    FROM (
        SELECT * FROM limited_sessions ORDER BY created_at DESC
    ) ordered
    GROUP BY tenant_id
),
latest AS (
    -- The newest run that was priced, so an unpriced newest run never blanks
    -- the topic's baseline.
    SELECT tenant_id, baseline_model, pricing_manifest_version
    FROM (
        SELECT tenant_id, baseline_model, pricing_manifest_version,
            ROW_NUMBER() OVER (
                PARTITION BY tenant_id ORDER BY created_at DESC
            ) AS priced_rank
        FROM event_sessions
        WHERE baseline_model IS NOT NULL
    ) AS priced
    WHERE priced_rank = 1
)
SELECT
    totals.cumulative_savings_usd,
    totals.cumulative_local_cost_usd,
    totals.cumulative_cloud_cost_usd,
    latest.baseline_model AS baseline_model,
    COALESCE(latest.pricing_manifest_version, 'runtime-delegation-events')
        AS pricing_manifest_version,
    totals.session_count,
    COALESCE(sessions.rows, '[]') AS sessions,
    COALESCE(totals.latest_projection_updated_at, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        AS captured_at,
    1 AS provisioned,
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
