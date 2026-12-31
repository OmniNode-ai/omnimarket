-- SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
-- SPDX-License-Identifier: MIT
-- OMN-26688 AC3: the revision of delegation_model_routing_view_v9.sql. One change, nothing else: a run whose
-- price_source is 'other_model_answered' has no price, on any model. Its cost was worked out at the price of the model
-- that was asked, and the provider answered with another one and stated no charge. priced_spend has the same rule. It
-- comes first, before the rules for a free route and a free model: a zero is another model's too. The
-- two free_local tiers are named here; tests/unit/projection/test_free_tiers_match_registry_omn27474.py fails when
-- routing_tiers.yaml declares a different set. Every other rule, and every served field, is unchanged.
--
-- Applied once per local store by SqliteDatabaseAdapter as the store step omn26688_model_routing_other_model_answered;
-- a revision is a new step, never an edit here.
CREATE VIEW projection_delegation_model_routing AS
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
events AS (
    SELECT
        de.*,
        COALESCE(de.cost_tier_name, '') AS tier_name,
        COALESCE(NULLIF(de.model_name, ''), de.delegated_to) AS resolved_model,
        CASE WHEN de.price_source = 'other_model_answered' THEN NULL
            WHEN (((lower(trim(COALESCE(de.cost_tier_type, ''))) = 'free_local' OR (trim(COALESCE(de.cost_tier_type, '')) = '' AND lower(trim(COALESCE(de.cost_tier_name, ''))) IN ('cheap_frontier', 'local')))
                    AND COALESCE(de.cost_usd, 0) = 0)
                OR (lower(trim(COALESCE(NULLIF(de.model_name, ''), NULLIF(de.delegated_to, ''), ''))) LIKE '%:free'
                    AND de.cost_usd IS NOT NULL AND de.cost_usd = 0))
                AND (CAST(COALESCE(de.tokens_input, 0) AS INTEGER) <> 0
                    OR CAST(COALESCE(de.tokens_output, 0) AS INTEGER) <> 0) THEN 0.0
            -- OMN-26688 AC3: a recorded price on a model the built-in list does not name.
            WHEN COALESCE(pm_exact.free, pm_lower.free) IS NULL AND de.cost_usd > 0
                AND COALESCE(de.price_source, '') <> ''
                AND lower(trim(COALESCE(NULLIF(de.model_name, ''), NULLIF(de.delegated_to, ''), ''))) NOT LIKE '%:free'
                THEN de.cost_usd
            WHEN COALESCE(pm_exact.free, pm_lower.free) IS NULL
            OR (de.cost_usd > 0 AND COALESCE(pm_exact.free, pm_lower.free) = 1)
            -- OMN-27474 F30: a stored zero on a model the manifest prices above zero.
            OR (de.cost_usd = 0 AND COALESCE(pm_exact.free, pm_lower.free) = 0)
            -- OMN-27474 AC38: any other cost on a ":free" id (the rule above prices its 0 with tokens).
            OR lower(trim(COALESCE(NULLIF(de.model_name, ''), NULLIF(de.delegated_to, ''), ''))) LIKE '%:free' THEN NULL
            ELSE de.cost_usd END AS priced_cost_usd,
        CASE WHEN (de.data_source IS NOT 'experiment')
            AND (de.data_source IS NOT 'fixture')
            AND (de.terminal_failure_cause IS NOT 'returned_to_caller')
            AND (CAST(COALESCE(de.tokens_input, 0) AS INTEGER) <> 0 OR CAST(COALESCE(de.tokens_output, 0) AS INTEGER) <> 0)
            AND (COALESCE(call_usage.usage_source, CASE WHEN store_calls.any_call THEN 'unrecorded' ELSE 'measured' END) = 'measured')
            THEN 1 ELSE 0 END AS headline_run
    FROM delegation_events AS de
    LEFT JOIN local_priced_models AS pm_exact ON pm_exact.model_key = COALESCE(NULLIF(de.model_name, ''), NULLIF(de.delegated_to, ''), '')
    LEFT JOIN local_priced_models AS pm_lower ON pm_lower.model_key = lower(COALESCE(NULLIF(de.model_name, ''), NULLIF(de.delegated_to, ''), ''))
    LEFT JOIN call_usage ON call_usage.correlation_id = de.correlation_id
    CROSS JOIN store_calls
    WHERE de.data_source IS NOT 'experiment'
),
backend_runs AS (
    SELECT DISTINCT
        tenant_id,
        CASE WHEN tier_name = '' THEN 'not_tier_routed' ELSE tier_name END AS cost_tier_name,
        resolved_model AS model_alias,
        delegated_to AS backend
    FROM events
    WHERE COALESCE(delegated_to, '') <> '' AND delegated_to IS NOT resolved_model
),
model_backends AS (
    SELECT tenant_id, model_alias, json_group_array(backend) AS backends
    FROM (
        SELECT DISTINCT tenant_id, model_alias, backend FROM backend_runs
        ORDER BY tenant_id, model_alias, backend
    )
    GROUP BY tenant_id, model_alias
),
tier_model_backends AS (
    SELECT tenant_id, cost_tier_name, model_alias, json_group_array(backend) AS backends
    FROM (
        SELECT tenant_id, cost_tier_name, model_alias, backend FROM backend_runs
        ORDER BY tenant_id, cost_tier_name, model_alias, backend
    )
    GROUP BY tenant_id, cost_tier_name, model_alias
),
grouped AS (
    SELECT
        tenant_id,
        resolved_model AS model_alias,
        resolved_model AS model_name,
        task_type,
        COUNT(*) AS event_count,
        COALESCE(SUM(CASE WHEN quality_gates_checked IS NOT 0 AND quality_gate_passed = 1 THEN 1 ELSE 0 END), 0)
            AS quality_passed,
        COALESCE(SUM(CASE WHEN quality_gates_checked IS NOT 0 AND quality_gate_passed IS NOT NULL
            THEN 1 ELSE 0 END), 0) AS quality_checks,
        COALESCE(AVG(COALESCE(latency_ms, delegation_latency_ms)), 0.0) AS avg_latency_ms
    FROM events
    GROUP BY tenant_id, resolved_model, task_type
),
totals AS (
    SELECT
        tenant_id,
        COUNT(*) AS total_delegations,
        MAX(created_at) AS latest_projection_updated_at
    FROM events
    GROUP BY tenant_id
),
model_totals AS (
    SELECT
        tenant_id,
        model_alias,
        SUM(event_count) AS total_count,
        SUM(quality_passed) AS quality_passed,
        SUM(quality_checks) AS quality_checks,
        CASE WHEN SUM(event_count) > 0
            THEN SUM(avg_latency_ms * event_count) / SUM(event_count)
            ELSE 0.0
        END AS avg_latency_ms
    FROM grouped
    GROUP BY tenant_id, model_alias
),
model_task_types AS (
    SELECT
        tenant_id,
        model_alias,
        json_group_array(task_type) AS task_types
    FROM (
        SELECT tenant_id, model_alias, task_type
        FROM grouped
        ORDER BY tenant_id, model_alias, task_type
    )
    GROUP BY tenant_id, model_alias
),
model_top_task AS (
    SELECT tenant_id, model_alias, task_type AS top_task_type
    FROM (
        SELECT
            tenant_id,
            model_alias,
            task_type,
            row_number() OVER (
                PARTITION BY tenant_id, model_alias
                ORDER BY event_count DESC, task_type
            ) AS rank
        FROM grouped
    )
    WHERE rank = 1
),
by_model AS (
    SELECT tenant_id, json_group_array(json(entry)) AS rows
    FROM (
        SELECT
            model_totals.tenant_id,
            json_object(
                'model_name', model_totals.model_alias,
                'total_count', model_totals.total_count,
                'pct_of_total', CASE WHEN totals.total_delegations > 0
                    THEN CAST(model_totals.total_count AS REAL) / totals.total_delegations
                    ELSE 0.0 END,
                'top_task_type', model_top_task.top_task_type,
                'avg_latency_ms', model_totals.avg_latency_ms,
                'qg_pass_rate', CASE WHEN model_totals.quality_checks > 0
                    THEN CAST(model_totals.quality_passed AS REAL) / model_totals.quality_checks
                    ELSE 0.0 END,
                'task_types', json(model_task_types.task_types),
                'backends', json(COALESCE(model_backends.backends, '[]'))
            ) AS entry
        FROM model_totals
        JOIN totals ON totals.tenant_id IS model_totals.tenant_id
        JOIN model_task_types
            ON model_task_types.tenant_id IS model_totals.tenant_id
            AND model_task_types.model_alias IS model_totals.model_alias
        JOIN model_top_task
            ON model_top_task.tenant_id IS model_totals.tenant_id
            AND model_top_task.model_alias IS model_totals.model_alias
        LEFT JOIN model_backends
            ON model_backends.tenant_id IS model_totals.tenant_id
            AND model_backends.model_alias IS model_totals.model_alias
        ORDER BY model_totals.tenant_id, model_totals.total_count DESC
    )
    GROUP BY tenant_id
),
routing_rows AS (
    SELECT tenant_id, json_group_array(json(entry)) AS rows
    FROM (
        SELECT
            grouped.tenant_id,
            json_object(
                'model_name', grouped.model_alias,
                'task_type', grouped.task_type,
                'count', grouped.event_count,
                'pct_of_model', CASE WHEN model_totals.total_count > 0
                    THEN CAST(grouped.event_count AS REAL) / model_totals.total_count
                    ELSE 0.0 END,
                'pct_of_total', CASE WHEN totals.total_delegations > 0
                    THEN CAST(grouped.event_count AS REAL) / totals.total_delegations
                    ELSE 0.0 END,
                'backends', json(COALESCE(model_backends.backends, '[]'))
            ) AS entry
        FROM grouped
        JOIN model_totals
            ON model_totals.tenant_id IS grouped.tenant_id
            AND model_totals.model_alias IS grouped.model_alias
        JOIN totals ON totals.tenant_id IS grouped.tenant_id
        LEFT JOIN model_backends
            ON model_backends.tenant_id IS grouped.tenant_id
            AND model_backends.model_alias IS grouped.model_alias
        ORDER BY grouped.tenant_id, grouped.event_count DESC
    )
    GROUP BY tenant_id
),
decision_traces AS (
    SELECT tenant_id, json_group_array(json(entry)) AS rows
    FROM (
        SELECT
            tenant_id,
            created_at,
            json_object(
                'id', id,
                'correlation_id', correlation_id,
                'task_type', task_type,
                'model_name', resolved_model,
                'delegated_to', delegated_to,
                'routing_rule', NULL,
                'routing_confidence', NULL,
                'routing_candidates', NULL,
                'latency_ms', COALESCE(latency_ms, delegation_latency_ms),
                'quality_gate_passed', CASE quality_gate_passed
                    WHEN 1 THEN json('true')
                    WHEN 0 THEN json('false')
                END,
                'created_at', round((julianday(created_at) - 2440587.5) * 86400.0, 3)
            ) AS entry
        FROM (
            SELECT
                events.*,
                row_number() OVER (
                    PARTITION BY tenant_id ORDER BY created_at DESC
                ) AS id
            FROM events
        )
        WHERE id <= 20
        ORDER BY tenant_id, created_at DESC
    )
    GROUP BY tenant_id
),
tier_totals AS (
    SELECT
        tenant_id,
        COUNT(*) AS total_tasks,
        COALESCE(SUM(CASE WHEN tier_name <> '' THEN 1 ELSE 0 END), 0) AS tier_routed_total,
        COALESCE(SUM(CASE WHEN tier_name = '' THEN 1 ELSE 0 END), 0) AS not_tier_routed_count,
        COALESCE(SUM(CASE WHEN tier_name = 'local' THEN 1 ELSE 0 END), 0) AS local_call_count
    FROM events
    GROUP BY tenant_id
),
tier_rows AS (
    SELECT
        tenant_id,
        CASE WHEN tier_name = '' THEN 'not_tier_routed' ELSE tier_name END AS cost_tier_name,
        CASE WHEN tier_name <> '' THEN 1 ELSE 0 END AS tier_routed,
        COUNT(*) AS count
    FROM events
    GROUP BY tenant_id, 2, 3
),
tier_model_rows AS (
    SELECT
        tenant_id,
        CASE WHEN tier_name = '' THEN 'not_tier_routed' ELSE tier_name END AS cost_tier_name,
        CASE WHEN tier_name <> '' THEN 1 ELSE 0 END AS tier_routed,
        resolved_model AS model_alias,
        COUNT(*) AS count,
        SUM(priced_cost_usd) AS cost_usd,
        COALESCE(SUM(CASE WHEN priced_cost_usd IS NULL AND headline_run = 1 THEN 1 ELSE 0 END), 0) AS unmeasured_cost_count
    FROM events
    GROUP BY tenant_id, 2, 3, 4
),
tier_models AS (
    SELECT tenant_id, cost_tier_name, json_group_array(json(entry)) AS models
    FROM (
        SELECT
            tier_model_rows.tenant_id,
            tier_model_rows.cost_tier_name,
            json_object(
                'model_name', tier_model_rows.model_alias,
                'count', tier_model_rows.count,
                'pct_of_tier_routed', CASE
                    WHEN tier_model_rows.tier_routed = 1 AND tier_totals.tier_routed_total > 0
                        THEN CAST(tier_model_rows.count AS REAL) / tier_totals.tier_routed_total
                    ELSE 0.0
                END,
                'cost_usd', tier_model_rows.cost_usd,
                'unmeasured_cost_count', tier_model_rows.unmeasured_cost_count,
                'backends', json(COALESCE(tier_model_backends.backends, '[]'))
            ) AS entry
        FROM tier_model_rows
        JOIN tier_totals ON tier_totals.tenant_id IS tier_model_rows.tenant_id
        LEFT JOIN tier_model_backends
            ON tier_model_backends.tenant_id IS tier_model_rows.tenant_id
            AND tier_model_backends.cost_tier_name = tier_model_rows.cost_tier_name
            AND tier_model_backends.model_alias IS tier_model_rows.model_alias
        ORDER BY tier_model_rows.tenant_id, tier_model_rows.cost_tier_name,
                 tier_model_rows.count DESC, tier_model_rows.model_alias
    )
    GROUP BY tenant_id, cost_tier_name
),
tier_list AS (
    SELECT tenant_id, json_group_array(json(entry)) AS tiers
    FROM (
        SELECT
            tier_rows.tenant_id,
            json_object(
                'cost_tier_name', tier_rows.cost_tier_name,
                'count', tier_rows.count,
                'tier_routed', CASE tier_rows.tier_routed
                    WHEN 1 THEN json('true') ELSE json('false') END,
                'pct_of_tier_routed', CASE
                    WHEN tier_rows.tier_routed = 1 AND tier_totals.tier_routed_total > 0
                        THEN CAST(tier_rows.count AS REAL) / tier_totals.tier_routed_total
                    ELSE 0.0
                END,
                'models', json(COALESCE(tier_models.models, '[]'))
            ) AS entry
        FROM tier_rows
        JOIN tier_totals ON tier_totals.tenant_id IS tier_rows.tenant_id
        LEFT JOIN tier_models
            ON tier_models.tenant_id IS tier_rows.tenant_id
            AND tier_models.cost_tier_name = tier_rows.cost_tier_name
        ORDER BY tier_rows.tenant_id, tier_rows.tier_routed DESC, tier_rows.count DESC,
                 tier_rows.cost_tier_name
    )
    GROUP BY tenant_id
),
by_tier AS (
    SELECT
        tier_totals.tenant_id,
        json_object(
            'total_tasks', tier_totals.total_tasks,
            'tier_routed_total', tier_totals.tier_routed_total,
            'not_tier_routed_count', tier_totals.not_tier_routed_count,
            'local_call_count', tier_totals.local_call_count,
            'total_call_count', tier_totals.total_tasks,
            'local_call_share', CAST(tier_totals.local_call_count AS REAL)
                / NULLIF(tier_totals.total_tasks, 0),
            'tiers', json(COALESCE(tier_list.tiers, '[]'))
        ) AS summary
    FROM tier_totals
    LEFT JOIN tier_list ON tier_list.tenant_id IS tier_totals.tenant_id
)
SELECT
    totals.tenant_id AS tenant_id,
    totals.total_delegations AS total_delegations,
    COALESCE(routing_rows.rows, '[]') AS rows,
    COALESCE(by_model.rows, '[]') AS by_model,
    COALESCE(decision_traces.rows, '[]') AS decision_traces,
    COALESCE(totals.latest_projection_updated_at, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        AS captured_at,
    1 AS provisioned,
    totals.latest_projection_updated_at AS latest_projection_updated_at,
    by_tier.summary AS by_tier
FROM totals
LEFT JOIN routing_rows ON routing_rows.tenant_id IS totals.tenant_id
LEFT JOIN by_model ON by_model.tenant_id IS totals.tenant_id
LEFT JOIN decision_traces ON decision_traces.tenant_id IS totals.tenant_id
LEFT JOIN by_tier ON by_tier.tenant_id IS totals.tenant_id;
