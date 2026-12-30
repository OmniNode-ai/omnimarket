-- OMN-26992 AC16: a credential row names the key slot it fills and the
-- revision the credential writer committed for that slot.
--
-- Jonah's ruling on OMN-26992 (2026-12-14T12:16Z): the writer keys its
-- revision by key slot (tenant or sub-tenant, member, provider, key name) and
-- the selector uses the newest revision of each slot, still pooling across
-- slots. The sub-tenant is the existing workspace_id. For the beta each company
-- holds one slot per provider.
--
-- Nullable with no default and no backfill: a row saved before this migration,
-- or by a writer that sends no revision, is chosen exactly as before.
ALTER TABLE tenant_inference_credentials ADD COLUMN IF NOT EXISTS key_slot TEXT;
ALTER TABLE tenant_inference_credentials ADD COLUMN IF NOT EXISTS member_id TEXT;
ALTER TABLE tenant_inference_credentials ADD COLUMN IF NOT EXISTS winner_revision BIGINT;
