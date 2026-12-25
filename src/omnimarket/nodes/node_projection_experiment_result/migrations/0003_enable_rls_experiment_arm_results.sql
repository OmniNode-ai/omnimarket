-- SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
-- SPDX-License-Identifier: MIT
--
-- OMN-24286: switch row level security on for the experiment arm results table. The released
-- 0000 never enabled it, so the tenant_isolation policy of 0002 and its FORCE were inert.
-- A forward step, because a released migration is never edited.
--
-- The policy is created again here, at the top level and with the predicate of 0002, so this
-- file holds its own admitting rule: the sibling vendors each migration alone and refuses a
-- file that enables row level security without a policy of its own. The policy is dropped
-- and created before the ENABLE, so no committed state has enforcement on and no policy.

DROP POLICY IF EXISTS tenant_isolation ON public.experiment_arm_results;
CREATE POLICY tenant_isolation ON public.experiment_arm_results
  FOR ALL
  USING (tenant_id = current_setting('app.tenant_id', true)::uuid)
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true)::uuid);
ALTER TABLE public.experiment_arm_results ENABLE ROW LEVEL SECURITY;
GRANT SELECT ON public.experiment_arm_results TO app_dashboard;
