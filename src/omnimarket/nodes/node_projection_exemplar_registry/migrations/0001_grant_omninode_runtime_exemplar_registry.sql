-- SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
-- SPDX-License-Identifier: MIT
-- OMN-21128: omninode_runtime grants for omninode_internal.exemplar_registry.
-- A declared grant is not an issued one (OMN-17377), so the owning node issues it.
GRANT USAGE ON SCHEMA omninode_internal TO omninode_runtime;

GRANT SELECT, INSERT, UPDATE
    ON omninode_internal.exemplar_registry
    TO omninode_runtime;
