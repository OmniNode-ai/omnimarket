-- One row per record of the agent message topic: the message, or the counted trace of a record that could not be read.
-- Every statement can run twice. Every relation is schema-qualified. Nothing is dropped, renamed or rewritten.
-- source_partition and source_offset are the record's place on the topic and the primary key, so a replay of a record is
-- one row and the same offset on another partition is another row. The column names avoid SQL reserved words
-- (from, to, offset, partition). projection_cursor is the one ascending key the projection API pages by.

CREATE TABLE IF NOT EXISTS public.agent_messages (
    source_partition INTEGER NOT NULL,
    source_offset BIGINT NOT NULL,
    status VARCHAR(16) NOT NULL,
    refusal_reason VARCHAR(16),
    refusal_detail TEXT,
    from_agent VARCHAR(200),
    to_agent VARCHAR(200),
    thread VARCHAR(200),
    kind VARCHAR(16),
    message_id VARCHAR(200),
    target_message_id VARCHAR(200),
    platform VARCHAR(16),
    text TEXT,
    sent_at TIMESTAMPTZ,
    broker_at TIMESTAMPTZ,
    sender_verified BOOLEAN NOT NULL DEFAULT FALSE,
    projected_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    projection_cursor BIGSERIAL,
    PRIMARY KEY (source_partition, source_offset),
    CONSTRAINT agent_messages_status_known CHECK (status IN ('ok', 'refused')),
    CONSTRAINT agent_messages_refusal_reason_matches_status CHECK (
        (status = 'ok' AND refusal_reason IS NULL)
        OR (status = 'refused' AND refusal_reason IN ('dropped', 'unreadable', 'refused'))
    )
);

CREATE INDEX IF NOT EXISTS idx_agent_messages_sent_at ON public.agent_messages (sent_at);
CREATE INDEX IF NOT EXISTS idx_agent_messages_thread ON public.agent_messages (thread, sent_at);
CREATE INDEX IF NOT EXISTS idx_agent_messages_projected_at ON public.agent_messages (projected_at);

-- What the page reads (OMN-26677). A retract or upvote is a row of its own that names its target in target_message_id, so the
-- result does not depend on which arrived first. A message is hidden when a retract by the message's own sender names it;
-- a retract by anyone else changes nothing. vote_count is the number of distinct agents with an upvote naming the message.
-- retract and upvote rows are not listed. Refused rows stay, so the count of what could not be read survives.
CREATE OR REPLACE VIEW public.agent_message_board AS
SELECT m.source_partition, m.source_offset, m.status, m.refusal_reason, m.refusal_detail, m.from_agent, m.to_agent,
       m.thread, m.kind, m.message_id, m.text, m.platform, m.sent_at, m.broker_at, m.sender_verified, m.projected_at,
       m.projection_cursor,
       (SELECT COUNT(DISTINCT v.from_agent) FROM public.agent_messages v
         WHERE v.status = 'ok' AND v.kind = 'upvote' AND v.target_message_id = m.message_id) AS vote_count
FROM public.agent_messages m
WHERE m.status = 'refused'
   OR (m.kind NOT IN ('retract', 'upvote')
       AND NOT EXISTS (SELECT 1 FROM public.agent_messages r
                        WHERE r.status = 'ok' AND r.kind = 'retract'
                          AND r.from_agent = m.from_agent AND r.target_message_id = m.message_id));
