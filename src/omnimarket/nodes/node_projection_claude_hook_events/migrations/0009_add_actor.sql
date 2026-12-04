-- OMN-26658: preserve the wire tool identity for per-install emission reads.
-- Legacy events stay NULL; only a replay of their original wire event can
-- supply an identity. Static, replayable DDL follows migration 0002's shape.

ALTER TABLE omninode_internal.claude_hook_events
    ADD COLUMN IF NOT EXISTS actor TEXT;

ALTER TABLE omninode_internal.claude_hook_events
    DROP CONSTRAINT IF EXISTS ck_claude_hook_events_actor;

ALTER TABLE omninode_internal.claude_hook_events
    ADD CONSTRAINT ck_claude_hook_events_actor
    CHECK (actor IS NULL OR actor IN ('claude', 'codex', 'unknown'));

SELECT 1 / count(*) AS claude_hook_events_actor_shape_assertion
  FROM information_schema.columns
 WHERE table_schema = 'omninode_internal'
   AND table_name = 'claude_hook_events'
   AND column_name = 'actor'
   AND data_type = 'text'
   AND is_nullable = 'YES';

SELECT 1 / count(*) AS claude_hook_events_actor_constraint_assertion
  FROM pg_catalog.pg_constraint c
  JOIN pg_catalog.pg_namespace n ON n.oid = c.connamespace
  JOIN pg_catalog.pg_class t ON t.oid = c.conrelid
 WHERE n.nspname = 'omninode_internal'
   AND t.relname = 'claude_hook_events'
   AND c.conname = 'ck_claude_hook_events_actor'
   AND c.contype = 'c'
   AND c.convalidated;
