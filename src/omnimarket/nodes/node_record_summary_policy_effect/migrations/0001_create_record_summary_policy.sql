-- OMN-27664: the versioned record-summary policy store.
--
-- One row per revision of the single policy document a store holds. The
-- primary key on `revision` is the compare-and-swap: the writer inserts
-- revision N+1 with `ON CONFLICT DO NOTHING`, so of two writers that both read
-- revision N exactly one inserts and the other is refused with no row changed.
-- Rows are never updated or deleted by the node: a later revision supersedes.
-- `behavior_hash` is the sha256 over the document's behavior fields only; the
-- reader derives the same value from `document_json`.
CREATE TABLE IF NOT EXISTS record_summary_policy (
    revision      INTEGER PRIMARY KEY CHECK (revision >= 1),
    behavior_hash TEXT NOT NULL CHECK (length(behavior_hash) = 64),
    document_json TEXT NOT NULL,
    written_by    TEXT NOT NULL,
    written_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
