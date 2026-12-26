-- OMN-28551: the ordered ids of an rsd try's model calls.
--
-- NULL means the ids are not known; an empty array means no model was asked. A weekly try
-- leaves it NULL. Apply this before the projection that writes the column is deployed.
ALTER TABLE public.eval_item_scores ADD COLUMN IF NOT EXISTS model_call_ids jsonb;
