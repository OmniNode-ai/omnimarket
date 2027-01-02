-- OMN-26688 (AC20): omninode_runtime grants for the providers' price lists.
-- Node: node_provider_price_refresh_effect
--
-- The node that reads the lists writes them as omninode_runtime, and the writers of a
-- run's cost and saving read them as the same role. It gets no DELETE: a model that left
-- a list is still priced, with the date of its last read.
--
-- Idempotency: GRANT is idempotent. Nothing here touches RLS, ownership, or any role attribute.

GRANT USAGE ON SCHEMA omninode_internal TO omninode_runtime;

GRANT SELECT, INSERT, UPDATE
    ON omninode_internal.provider_price_lists
    TO omninode_runtime;
