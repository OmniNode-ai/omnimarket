-- =============================================================================
-- MIGRATION: the providers' own price lists
-- =============================================================================
-- Ticket:  OMN-26688 (AC20)
-- Owner:   omnimarket.nodes.node_provider_price_refresh_effect
--
-- WHAT THIS HOLDS
--   One row for each provider and model, as the provider's public model list
--   states it: the two prices in USD for one million tokens, the two sizes, and
--   when the list was read. Public data only: no key, no tenant, no run.
--
-- WHY A PRICE MAY BE EMPTY
--   Some lists name a model without a price. Empty means "not stated" and the
--   run is priced from another source; a stored 0 would make it look free.
--   A price below 0, NaN (which Postgres sorts above Infinity) and Infinity are
--   refused: no run can be counted at them.
--
-- WHY A MODEL KEEPS ITS ROW
--   A model that leaves the list, or a list that cannot be read, leaves the row
--   with its old read_at, and what is priced from it is named with that date.
--
-- Idempotency: CREATE TABLE IF NOT EXISTS, then ADD COLUMN IF NOT EXISTS for each
-- column, so a table of another shape gets the columns that are missing.
-- =============================================================================

CREATE TABLE IF NOT EXISTS omninode_internal.provider_price_lists (
    provider                TEXT         NOT NULL,
    model_id                TEXT         NOT NULL,
    input_usd_per_million   NUMERIC      CHECK (input_usd_per_million >= 0 AND input_usd_per_million < 'Infinity'),
    output_usd_per_million  NUMERIC      CHECK (output_usd_per_million >= 0 AND output_usd_per_million < 'Infinity'),
    context_tokens          BIGINT,
    max_output_tokens       BIGINT,
    read_at                 TIMESTAMPTZ  NOT NULL,
    PRIMARY KEY (provider, model_id)
);

ALTER TABLE omninode_internal.provider_price_lists ADD COLUMN IF NOT EXISTS provider TEXT;
ALTER TABLE omninode_internal.provider_price_lists ADD COLUMN IF NOT EXISTS model_id TEXT;
ALTER TABLE omninode_internal.provider_price_lists ADD COLUMN IF NOT EXISTS input_usd_per_million NUMERIC;
ALTER TABLE omninode_internal.provider_price_lists ADD COLUMN IF NOT EXISTS output_usd_per_million NUMERIC;
ALTER TABLE omninode_internal.provider_price_lists ADD COLUMN IF NOT EXISTS context_tokens BIGINT;
ALTER TABLE omninode_internal.provider_price_lists ADD COLUMN IF NOT EXISTS max_output_tokens BIGINT;
ALTER TABLE omninode_internal.provider_price_lists ADD COLUMN IF NOT EXISTS read_at TIMESTAMPTZ;
