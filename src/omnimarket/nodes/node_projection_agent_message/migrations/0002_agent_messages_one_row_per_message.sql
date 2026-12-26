-- One row per message (OMN-28236). A message sent twice is two records at two offsets carrying one message id, so the
-- primary key on partition and offset alone keeps both. A readable row is unique by its sender and message id; the writer's
-- INSERT ... ON CONFLICT DO NOTHING keeps the first. Rows with no message id, and refused rows, stay one per record.
CREATE UNIQUE INDEX IF NOT EXISTS uq_agent_messages_sender_message_id
    ON public.agent_messages (from_agent, message_id)
    WHERE status = 'ok' AND message_id IS NOT NULL;
