// SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
// SPDX-License-Identifier: MIT
//
// The only place the bridge touches the Concord package: its own exported functions, imported from the installed
// package and never patched. `peek` reads what waits for a session and renders it with the vendor's renderers without
// changing a message's status. `claim` is the vendor's claim of named messages, run once the session's machine has
// confirmed them. delivery.py holds the order of the two.

import process from 'node:process';
import { pathToFileURL } from 'node:url';

// Node runs this file as it is, stripping the types; the vendor package ships no types this file could import.
interface Request {
  agent?: string;
  provider: string;
  format?: string;
  from_hook?: boolean;
  payload?: string | null;
  dormant_if_receiver?: boolean;
  exclude?: string[];
  agent_id?: string;
  ids?: string[];
  session?: string | null;
  via?: string;
  grant?: boolean;
}

interface Claim {
  agent_id: string;
  provider: string;
  session: string | null;
  via: string;
  grant: boolean;
}

interface Offer {
  claim?: Claim;
  ids: string[];
  pending?: string[];
  stdout: string;
  dormant?: boolean;
}

const root: string | undefined = process.env.CONCORD_BRIDGE_PACKAGE_DIR;
if (!root) throw new Error('CONCORD_BRIDGE_PACKAGE_DIR is not set');
const load = (name: string): Promise<any> => import(pathToFileURL(`${root}/dist/${name}.js`).href);

const { openContext } = await load('cli/context');
const { resolveInboxOwner } = await load('cli/agent-identity');
const { resolveLiveAgent, monitorInstanceId } = await load('cli/live-identity');
const { registerPullEndpoint, heartbeatReceiver, currentSession, USER_WAIT_DENY_WINDOW_MS } =
  await load('cli/commands/inbox');
const { observeHookEvent, parseObservedHook, isSubagentHook } = await load('cli/commands/inbox-observe');
const { claimReminder, hasLocalClaim, REMINDER_FORMATS } = await load('cli/commands/claim-reminder');
const { writeMessages } = await load('cli/commands/inbox-output');
const { toDeliverable } = await load('domain/pull-inbox');
const { capabilityFor, monitorCapabilityFor, receiverActive } = await load('domain/delivery');
const { renderRewake } = await load('cli/commands/inbox-rewake');

// A wrong package version must fail here, before anything is read or claimed.
if (!(USER_WAIT_DENY_WINDOW_MS > 0)) throw new Error('the installed Concord package has no USER_WAIT_DENY_WINDOW_MS');
const needed = { openContext, registerPullEndpoint, observeHookEvent, writeMessages, toDeliverable, renderRewake };
for (const [name, value] of Object.entries(needed)) {
  if (typeof value !== 'function') throw new Error(`the installed Concord package has no ${name}`);
}

/** Longest a monitor's lease covers one missed drain: each drain over the bridge beats it once. */
const beatMs = Number(process.env.CONCORD_BRIDGE_BEAT_INTERVAL_MS);
if (!(beatMs > 0)) throw new Error('CONCORD_BRIDGE_BEAT_INTERVAL_MS is not set');

function rendered(write: () => void): string {
  const chunks: string[] = [];
  const original = process.stdout.write;
  process.stdout.write = (chunk: string | Uint8Array): boolean => {
    chunks.push(String(chunk));
    return true;
  };
  try {
    write();
  } finally {
    process.stdout.write = original;
  }
  return chunks.join('');
}

async function peek(context: any, request: Request): Promise<Offer> {
  const { repos, repoRoot } = context;
  const provider = request.provider;
  const format = request.format;
  const payload = request.payload ?? undefined;
  const hook = payload === undefined ? undefined : parseObservedHook(payload);
  if (hook !== undefined && isSubagentHook(hook)) return { ids: [], stdout: '', dormant: true };
  const identity = { kind: provider, ...(request.from_hook || format === 'rewake' ? { hookPayload: payload } : {}) };
  let agentId;
  let drifted = false;
  if (payload !== undefined) {
    agentId = resolveInboxOwner(request.agent ?? undefined, process.env, identity);
    // Read evidence first, so this offer never marks read a message it is about to show.
    if (format !== 'rewake') observeHookEvent(repos, agentId, payload, provider);
  } else {
    const live = resolveLiveAgent(repos, request.agent ?? undefined, process.env, repoRoot, identity);
    agentId = live.agentId;
    drifted = live.drifted;
  }
  const monitor = format === 'monitor' || format === 'rewake';
  if (format === 'rewake' && request.dormant_if_receiver && receiverActive(repos.agentEndpoints.getByAgent(agentId))) {
    return { ids: [], stdout: '', dormant: true };
  }
  const session = drifted ? null : currentSession(provider, payload);
  const capability = monitor ? monitorCapabilityFor(provider) : capabilityFor(provider);
  registerPullEndpoint(repos, agentId, provider, Date.now(), capability);
  repos.agents.heartbeat(agentId);
  if (format === 'monitor') heartbeatReceiver(repos, agentId, beatMs, monitorInstanceId(process.env));
  repos.agentMessages.sweepStale();

  const waiting = repos.agentMessages.listPendingForRecipient(agentId);
  const excluded = new Set(request.exclude ?? []);
  const offered = waiting.filter((message) => !excluded.has(message.messageId));
  const messages = offered.map(toDeliverable);
  const claim = { agent_id: agentId, provider, session, via: monitor ? 'monitor' : 'hook', grant: false };
  const answer = {
    claim,
    ids: offered.map((message) => message.messageId),
    pending: waiting.map((message) => message.messageId),
    stdout: '',
  };

  if (format === 'pre-tool-use') {
    // One deny earns the session one question let through, as the vendor's own pre-question drain has it.
    const grantedAt = repos.agentEndpoints.takeUserWaitAllowance(agentId, session);
    if (grantedAt !== undefined && Date.now() - Date.parse(grantedAt) < USER_WAIT_DENY_WINDOW_MS) return { ...answer, ids: [] };
    const held = repos.agentMessages.listUnreadForSession(agentId, session).map(toDeliverable);
    if (held.length === 0 && messages.length === 0) return answer;
    claim.grant = true;
    answer.stdout = rendered(() => writeMessages(format, [...held, ...messages]));
    return answer;
  }
  if (format === 'rewake') {
    answer.stdout = messages.length === 0 ? '' : renderRewake(messages);
    return answer;
  }
  const reminder = REMINDER_FORMATS.includes(format)
    ? await claimReminder(payload, currentSession(provider, payload), provider, () => hasLocalClaim(repos, agentId))
    : undefined;
  if (messages.length > 0 || reminder !== undefined) {
    answer.stdout = rendered(() => writeMessages(format, messages, reminder));
  }
  return answer;
}

function claimNamed(context: any, request: Request): { claimed: string[] } {
  const { repos } = context;
  const claimed = repos.agentMessages.claimPendingIds(request.agent_id, request.provider, request.ids, {
    session: request.session,
    via: request.via,
  });
  repos.agents.heartbeat(request.agent_id);
  if (request.grant) {
    const now = new Date();
    repos.agentEndpoints.setAwaitingUser(request.agent_id, null);
    repos.agentEndpoints.grantUserWaitAllowance(
      request.agent_id,
      request.session,
      now.toISOString(),
      new Date(now.getTime() - USER_WAIT_DENY_WINDOW_MS).toISOString(),
    );
  }
  return { claimed: claimed.map((message) => message.messageId) };
}

const chunks: Buffer[] = [];
for await (const chunk of process.stdin) chunks.push(chunk);
const request: Request = JSON.parse(Buffer.concat(chunks).toString('utf8'));
const context = openContext(process.cwd());
const operation = process.argv[2];
if (operation !== 'peek' && operation !== 'claim') throw new Error(`unknown operation: ${operation}`);
const answer = operation === 'peek' ? await peek(context, request) : claimNamed(context, request);
process.stdout.write(`${JSON.stringify(answer)}\n`);
