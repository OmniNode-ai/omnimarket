-- SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
-- SPDX-License-Identifier: MIT
--
-- OMN-24286: switch row level security on for the experiment arm results table. The released
-- 0000 never enabled it, so the tenant_isolation policy of 0002 and its FORCE were inert.
-- A forward step, because a released migration is never edited.

ALTER TABLE public.experiment_arm_results ENABLE ROW LEVEL SECURITY;
