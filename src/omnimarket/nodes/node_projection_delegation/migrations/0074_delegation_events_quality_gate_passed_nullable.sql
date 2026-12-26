-- SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
-- SPDX-License-Identifier: MIT
--
-- OMN-28293: an accepted code answer that no test was named for is stored as
-- undetermined, so quality_gate_passed is NULL for it. The aggregate views
-- already count only rows whose quality_gate_passed IS NOT NULL.

ALTER TABLE delegation_events ALTER COLUMN quality_gate_passed DROP NOT NULL;
