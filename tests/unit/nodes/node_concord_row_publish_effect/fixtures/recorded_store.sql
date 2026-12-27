-- SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
-- SPDX-License-Identifier: MIT
-- Recorded from a store written by the vendor CLI (@concord-ai/concord-mcp 0.29.1, schema version 22):
-- two claims, two updates, one handoff and one message between two agents. agents.cwd is blanked.
PRAGMA foreign_keys=OFF;
CREATE TABLE agents (
    agent_id   TEXT PRIMARY KEY,
    kind       TEXT NOT NULL,
    owner      TEXT,
    model      TEXT,
    pid        INTEGER,
    cwd        TEXT,
    worktree   TEXT,
    branch     TEXT,
    summary    TEXT,
    status     TEXT NOT NULL DEFAULT 'active',
    first_seen TEXT NOT NULL,
    last_seen  TEXT NOT NULL
  , heartbeat_at TEXT, activity_at TEXT, summary_updated_at TEXT, execution_status TEXT NOT NULL DEFAULT 'not_executing', parent_agent_id TEXT);
INSERT INTO agents (agent_id,kind,owner,model,pid,cwd,worktree,branch,summary,status,first_seen,last_seen,heartbeat_at,activity_at,summary_updated_at,execution_status,parent_agent_id) VALUES('agent-a','claude',NULL,NULL,NULL,NULL,NULL,NULL,'Add the row publisher','active','2026-12-24T05:38:45.051Z','2026-12-24T05:39:22.511Z','2026-12-24T05:39:22.085Z','2026-12-24T05:39:22.511Z','2026-12-24T05:38:45.621Z','executing',NULL);
INSERT INTO agents (agent_id,kind,owner,model,pid,cwd,worktree,branch,summary,status,first_seen,last_seen,heartbeat_at,activity_at,summary_updated_at,execution_status,parent_agent_id) VALUES('agent-b','codex',NULL,NULL,NULL,NULL,NULL,NULL,'Review the row publisher','active','2026-12-24T05:38:46.820Z','2026-12-24T05:38:47.290Z','2026-12-24T05:38:47.255Z','2026-12-24T05:38:47.290Z','2026-12-24T05:38:47.255Z','executing',NULL);
CREATE TABLE "tasks" (
    task_id           TEXT NOT NULL,
    title             TEXT NOT NULL,
    owner             TEXT,
    agent             TEXT,
    branch            TEXT,
    worktree          TEXT,
    expected_files    TEXT NOT NULL DEFAULT '[]',
    modules           TEXT NOT NULL DEFAULT '[]',
    domains           TEXT NOT NULL DEFAULT '[]',
    risk_tags         TEXT NOT NULL DEFAULT '[]',
    notes             TEXT,
    status            TEXT NOT NULL DEFAULT 'active',
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    parent_task_id    TEXT,
    agent_id          TEXT,
    version           INTEGER NOT NULL DEFAULT 1,
    assigned_agent_id TEXT,
    lease_expires_at  TEXT,
    project           TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (project, task_id)
  );
INSERT INTO tasks (task_id,title,owner,agent,branch,worktree,expected_files,modules,domains,risk_tags,notes,status,created_at,updated_at,parent_task_id,agent_id,version,assigned_agent_id,lease_expires_at,project) VALUES('task-recorded-1','Add the row publisher',NULL,'claude',NULL,NULL,'["src/a.py"]','[]','[]','[]',NULL,'active','2026-12-24T05:38:45.624Z','2026-12-24T05:39:22.512Z',NULL,'agent-a',1,NULL,NULL,'');
INSERT INTO tasks (task_id,title,owner,agent,branch,worktree,expected_files,modules,domains,risk_tags,notes,status,created_at,updated_at,parent_task_id,agent_id,version,assigned_agent_id,lease_expires_at,project) VALUES('task-recorded-2','Review the row publisher',NULL,'codex',NULL,NULL,'["src/b.py"]','[]','[]','[]',NULL,'active','2026-12-24T05:38:47.287Z','2026-12-24T05:38:47.287Z',NULL,'agent-b',1,NULL,NULL,'');
CREATE TABLE "task_updates" (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id    TEXT NOT NULL,
    kind       TEXT NOT NULL,
    content    TEXT NOT NULL,
    agent      TEXT,
    created_at TEXT NOT NULL,
    project    TEXT NOT NULL DEFAULT '', superseded_by INTEGER REFERENCES task_updates(id), supersede_reason TEXT, superseded_at TEXT,
    FOREIGN KEY (project, task_id) REFERENCES tasks(project, task_id)
  );
INSERT INTO task_updates (id,task_id,kind,content,agent,created_at,project,superseded_by,supersede_reason,superseded_at) VALUES(1,'task-recorded-1','decision','Publish each row once, keyed by table and row id. Keep the whole text, including line two:
second line of the decision, with a quote " and a unicode mark é.','agent-a','2026-12-24T05:38:48.980Z','',NULL,NULL,NULL);
INSERT INTO task_updates (id,task_id,kind,content,agent,created_at,project,superseded_by,supersede_reason,superseded_at) VALUES(2,'task-recorded-1','question','Which setting names the store?','agent-a','2026-12-24T05:38:50.643Z','',NULL,NULL,NULL);
CREATE TABLE "handoffs" (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id            TEXT NOT NULL,
    status             TEXT NOT NULL,
    changed_files      TEXT NOT NULL DEFAULT '[]',
    what_changed       TEXT NOT NULL,
    tests_run          TEXT NOT NULL DEFAULT '[]',
    known_risks        TEXT NOT NULL DEFAULT '[]',
    assumptions        TEXT NOT NULL DEFAULT '[]',
    decisions          TEXT NOT NULL DEFAULT '[]',
    guardrails_checked TEXT NOT NULL DEFAULT '[]',
    needs_review_from  TEXT NOT NULL DEFAULT '[]',
    next_steps         TEXT NOT NULL DEFAULT '[]',
    created_at         TEXT NOT NULL,
    from_agent_id      TEXT,
    to_agent_id        TEXT,
    delivery_status    TEXT NOT NULL DEFAULT 'recorded',
    expires_at         TEXT,
    resolved_at        TEXT,
    task_version       INTEGER,
    resolution_reason  TEXT,
    reported_outcome   TEXT,
    project            TEXT NOT NULL DEFAULT '',
    FOREIGN KEY (project, task_id) REFERENCES tasks(project, task_id)
  );
INSERT INTO handoffs (id,task_id,status,changed_files,what_changed,tests_run,known_risks,assumptions,decisions,guardrails_checked,needs_review_from,next_steps,created_at,from_agent_id,to_agent_id,delivery_status,expires_at,resolved_at,task_version,resolution_reason,reported_outcome,project) VALUES(1,'task-recorded-1','handoff','[]','Row publisher drafted; the read position survives a restart.','[]','[]','[]','[]','[]','[]','[]','2026-12-24T05:38:53.668Z',NULL,NULL,'recorded',NULL,NULL,NULL,NULL,NULL,'');
CREATE TABLE "reviews" (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id            TEXT NOT NULL,
    plan_summary       TEXT NOT NULL,
    tests_run          TEXT NOT NULL DEFAULT '[]',
    diff_size          TEXT,
    guardrails_checked TEXT NOT NULL DEFAULT '[]',
    assumptions        TEXT NOT NULL DEFAULT '[]',
    open_questions     TEXT NOT NULL DEFAULT '[]',
    provenance         TEXT NOT NULL DEFAULT '[]',
    created_at         TEXT NOT NULL,
    project            TEXT NOT NULL DEFAULT '',
    FOREIGN KEY (project, task_id) REFERENCES tasks(project, task_id)
  );
CREATE TABLE "agent_messages" (
    message_id          TEXT PRIMARY KEY,
    task_id             TEXT,
    sender_agent_id     TEXT NOT NULL REFERENCES agents(agent_id),
    recipient_agent_id  TEXT NOT NULL REFERENCES agents(agent_id),
    reply_to_message_id TEXT REFERENCES agent_messages(message_id),
    content             TEXT NOT NULL,
    delivery_mode       TEXT NOT NULL DEFAULT 'steer',
    status              TEXT NOT NULL DEFAULT 'sent',
    provider            TEXT,
    provider_receipt    TEXT,
    error_code          TEXT,
    error_detail        TEXT,
    idempotency_key     TEXT NOT NULL,
    created_at          TEXT NOT NULL,
    delivered_at        TEXT,
    delivered_session   TEXT,
    delivered_via       TEXT,
    read_at             TEXT,
    replied_at          TEXT,
    failed_at           TEXT,
    expires_at          TEXT,
    project             TEXT NOT NULL DEFAULT '', expects_reply INTEGER NOT NULL DEFAULT 1,
    CHECK (delivery_mode = 'steer'),
    CHECK (status IN ('sent', 'delivered', 'read', 'replied', 'failed')),
    CHECK (delivered_via IS NULL OR delivered_via IN ('monitor', 'hook', 'adapter', 'inspect')),
    UNIQUE (sender_agent_id, idempotency_key),
    FOREIGN KEY (project, task_id) REFERENCES tasks(project, task_id)
  );
INSERT INTO agent_messages (message_id,task_id,sender_agent_id,recipient_agent_id,reply_to_message_id,content,delivery_mode,status,provider,provider_receipt,error_code,error_detail,idempotency_key,created_at,delivered_at,delivered_session,delivered_via,read_at,replied_at,failed_at,expires_at,project,expects_reply) VALUES('8072d522-6701-411c-9dc7-f928bb8418e6','task-recorded-1','agent-a','agent-b',NULL,'Please review the publisher.
Second line: the whole message text must reach the bus.','steer','sent',NULL,NULL,NULL,NULL,'recorded-msg-1','2026-12-24T05:39:22.506Z',NULL,NULL,NULL,NULL,NULL,NULL,'2026-12-25T05:39:22.506Z','',1);
