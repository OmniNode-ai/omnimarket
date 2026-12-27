-- SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
-- SPDX-License-Identifier: MIT
-- The columns of a Hermes session store that turn capture reads. Every row is invented.
CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT NOT NULL, model TEXT);
CREATE TABLE messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT,
    tool_call_id TEXT,
    tool_calls TEXT,
    tool_name TEXT,
    timestamp REAL NOT NULL
);
INSERT INTO sessions VALUES ('s-one', 'cli', 'example-model-a');
INSERT INTO sessions VALUES ('s-two', 'chat', 'example-model-b');
INSERT INTO messages VALUES (1, 's-one', 'user', 'list the files', NULL, NULL, NULL, 1000.0);
INSERT INTO messages VALUES (2, 's-one', 'assistant', NULL, NULL,
    '[{"id":"call-1","type":"function","function":{"name":"terminal","arguments":"{\"command\":\"ls\"}"}}]', NULL, 1001.0);
INSERT INTO messages VALUES (3, 's-two', 'user', 'still thinking', NULL, NULL, NULL, 1002.0);
INSERT INTO messages VALUES (4, 's-one', 'tool', 'a.txt', 'call-1', NULL, 'terminal', 1003.0);
INSERT INTO messages VALUES (5, 's-one', 'assistant', 'one file: a.txt', NULL, NULL, NULL, 1004.0);
