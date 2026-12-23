// SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
// SPDX-License-Identifier: MIT
//
// Copies the Concord database to the backup volume with SQLite's online backup, checks the copy, and keeps the newest
// ones. `once` takes one copy and exits; without it the copy repeats at the declared interval.

import { createRequire } from 'node:module';
import { mkdirSync, readdirSync, renameSync, rmSync } from 'node:fs';
import process from 'node:process';
import { setTimeout as pause } from 'node:timers/promises';

const setting = (name) => {
  const value = process.env[name];
  if (!value) throw new Error(`${name} is not set`);
  return value;
};
const source = setting('CONCORD_BRIDGE_DATABASE');
const directory = setting('CONCORD_BRIDGE_BACKUP_DIR');
const interval = Number(setting('CONCORD_BRIDGE_BACKUP_INTERVAL_SECONDS'));
const keep = Number(setting('CONCORD_BRIDGE_BACKUP_KEEP'));
const Database = createRequire(`${setting('CONCORD_BRIDGE_PACKAGE_DIR')}/package.json`)('better-sqlite3');

async function backup() {
  mkdirSync(directory, { recursive: true });
  const name = `concord-${new Date().toISOString().replace(/[:.]/gu, '-')}.db`;
  const database = new Database(source, { fileMustExist: true });
  try {
    await database.backup(`${directory}/${name}.partial`);
  } finally {
    database.close();
  }
  const copy = new Database(`${directory}/${name}.partial`, { fileMustExist: true });
  const verdict = copy.pragma('integrity_check', { simple: true });
  const messages = copy.prepare('SELECT COUNT(*) AS n FROM agent_messages').get().n;
  copy.pragma('journal_mode = DELETE');
  copy.close();
  if (verdict !== 'ok') throw new Error(`the copy failed its integrity check: ${verdict}`);
  renameSync(`${directory}/${name}.partial`, `${directory}/${name}`);
  const copies = readdirSync(directory).filter((file) => file.endsWith('.db')).sort();
  for (const old of copies.slice(0, -keep)) rmSync(`${directory}/${old}`);
  process.stdout.write(`backup ${name} integrity=${verdict} messages=${messages} kept=${Math.min(copies.length, keep)}\n`);
}

if (process.argv[2] === 'once') {
  await backup();
} else {
  for (;;) {
    try {
      await backup();
    } catch (error) {
      process.stderr.write(`backup failed: ${error.message}\n`);
    }
    await pause(interval * 1000);
  }
}
