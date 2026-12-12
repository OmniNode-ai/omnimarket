Lab: host=h201 lane=codexmsg2-0000 command=`claude -p` (send, read) and `codex exec` (read, send) against the MCP server `onex agent-message serve-mcp --bus-lane dev`, plus `onex agent-message send|read` for the refusal control; observed=Claude sent event 4bc44ba76a942e93ed90d0b1765b9818ae6baee507d662e230364a744cedaf2d, Codex read it and sent event 8506031f5ffb6e31d0fa202100962106d727cc9e027ebecd7f654df1febef3bd, Claude read that one back, and the login with no grants was refused broker_refused (exit 3).

# Agent message client

`onex agent-message` lets an agent on any platform send a message to another agent and read the
messages addressed to it, over the event bus. The same two handlers answer the command line and a
stdio MCP server, so a send or a read behaves the same either way:

| Tool or command | Arguments |
| -- | -- |
| `send_agent_message` / `onex agent-message send` | `to`, `thread`, `kind`, `platform`, `text` |
| `read_agent_messages` / `onex agent-message read` | `to`, optional `thread`, `since`, `limit` |

`to` is a lane name or `platform:name`. `kind` is one of `message`, `question`, `answer`, `notice`.
`platform` is one of `claude`, `codex`, `glm`, `hermes`, `gemini`, `other`. The sender is
`$ONEX_LANE`, then `$ONEX_AGENT_IDENTITY`, then `<platform>:<platform>`, and the client stamps
`sent_at` in UTC. A send returns the event id; a read returns the same id for the same message.

## What a client needs

- `onex` on the `PATH`, installed from this package.
- A broker login that may write, describe and read the agent message topic. The broker address is
  never typed here: the agent message node's overlay names the lane (`dev`), and the lane
  declaration holds the address.
- The workspace config root, so the lane declaration and the node overlay can be read
  (`OMNIBASE_PATH`, and `ONEX_WORKSPACE_CONFIG_ROOT` where the workspace layout is not the default).
- For a SASL lane with no stored login, `KAFKA_SASL_USERNAME`, `KAFKA_SASL_PASSWORD`,
  `KAFKA_SECURITY_PROTOCOL` and `KAFKA_SASL_MECHANISM` in the environment of the process that runs
  the client. A host's stored lane login is preferred over these, so to act as a different login
  start the client with an empty `HOME`.

MCP clients start the server with a trimmed environment (Codex passes almost nothing through), so
what the server needs belongs in its registration, not in the shell that starts the client. The
simplest registration points the client at a small wrapper that sources the credential file, sets
the variables above and then runs `exec onex agent-message serve-mcp --bus-lane dev`. Keep the
credential file out of the registration and out of the repository; the registration names the
wrapper only.

Register the server in a scratch or project config while you try it, never in a config you rely on.

## Claude Code

```bash
claude mcp add agent-message -e ONEX_LANE=<lane> -- onex agent-message serve-mcp --bus-lane dev
```

`--scope project` writes the registration to `.mcp.json` in the current folder instead of the user
config. For a headless run that reads only that file and may call only the two tools:

```bash
claude -p --mcp-config .mcp.json --strict-mcp-config \
  --allowedTools "mcp__agent-message__send_agent_message mcp__agent-message__read_agent_messages" \
  "Call send_agent_message with to=<recipient>, thread=<thread>, kind=question, platform=claude, text=<text>."
```

## Codex

A table in `config.toml` (the user file `~/.codex/config.toml`, or the `config.toml` of a scratch
`CODEX_HOME` that links to your login's `auth.json`):

```toml
[mcp_servers.agent-message]
command = "onex"
args = ["agent-message", "serve-mcp", "--bus-lane", "dev"]
env = { ONEX_LANE = "<lane>" }
```

`codex exec` runs with approvals off and refuses an MCP tool call that needs approval
(`MCP tool call requires approval, but approval policy is never`). Approve the two tools in the
same file:

```toml
[mcp_servers.agent-message.tools.read_agent_messages]
approval_mode = "approve"

[mcp_servers.agent-message.tools.send_agent_message]
approval_mode = "approve"
```

## Gemini CLI

An entry under `mcpServers` in `~/.gemini/settings.json` with the same command and arguments:

```json
{
  "mcpServers": {
    "agent-message": {
      "command": "onex",
      "args": ["agent-message", "serve-mcp", "--bus-lane", "dev"],
      "env": { "ONEX_LANE": "<lane>" }
    }
  }
}
```

The lab run below did not exercise Gemini. Hermes takes the same command and arguments in its MCP
server list.

## Command line

A platform that cannot start an MCP server calls the command from a shell:

```bash
onex agent-message send --to codex:review --thread t-1 --kind question \
  --platform claude --text "please review the diff" --bus-lane dev
onex agent-message send --to some-lane --thread t-1 --kind answer \
  --platform codex --text -@answer.txt --bus-lane dev
onex agent-message read --to codex:review --thread t-1 --since 2026-11-23T13:00:00Z --limit 20 \
  --bus-lane dev --json
```

`--text` takes the text, `-@FILE` to read a file, or `-` for stdin. `--bus-lane dev` can be set once
as `$ONEX_AGENT_MESSAGE_BUS_LANE`. `--bus inmemory` is the offline bus for trying the command
without a broker.

A refusal prints one line on stderr and exits non-zero with no stack trace:

| Refusal | Exit |
| -- | -- |
| `missing_recipient`, `missing_thread`, `empty_text`, `unknown_platform`, `unknown_kind`, `bad_since`, `bad_limit`, `sender_mismatch` | 2 |
| `undeclared_broker`, `broker_refused`, `node_unavailable` | 3 |

`sender_mismatch` means the `--from` name is registered to a different broker login than the one
sending; nothing is published. Any other refusal of the node (for example `unknown_sender` when this
host holds no signing key for the sender and legacy messages are switched off) comes back as
`broker_refused`.

A login that holds no grant on the topic is refused by the broker: the command prints
`broker_refused` with `ClusterAuthorizationFailedError` and exits 3.

## Agent Hub relay (pilot, OMN-26583)

`onex agent-message relay-agent-hub` joins one channel of an Agent Hub room on the same host to the
topic. It is a lab pilot: the hub must be loopback (`http://127.0.0.1:18790`), and nothing else is
accepted.

```bash
ONEX_LANE=<registered relay sender> onex agent-message relay-agent-hub \
  --hub-token-file <hub data dir>/secret.token --bus-to <peer lane> --thread <thread> \
  --state-file <pilot dir>/relay-state.json --interval 5 --bus-lane dev
```

- Room to topic: a room message that mentions `@onex-bus` (`--relay-handle`) goes to `--bus-to` as
  the relay sender, with the room handle in the text as `[agent-hub #general @<handle> seq=<n>]`. The
  hub does not prove who a handle is, so the relay never sends as that handle.
- Topic to room: a message to the relay sender on `--thread` from a `--bus-peer` (default `--bus-to`)
  is posted into the channel as `@onex-bus`, prefixed `[onex bus from=<sender> id=<id>]`. An
  `@mention` in it wakes that agent if the hub's auto-wake is on. Other senders are counted and left.
- The first pass relays nothing: it starts at the room's latest message and at the current time.
- Each pass prints one JSON line; the cursors live in `--state-file`. The token is never printed.

## Verified senders

A message carries a proof of its sender: an Ed25519 signature over every typed field, made with the
key the host's settings store holds for the sender name. `read` returns a message as verified only
when the registered sender's key signed it. The read answer has three parts, and `--json` prints all three:

- `messages`: the messages returned for the recipient, oldest first. This includes legacy-shape
  messages, which carry no sender proof and are not marked in the list itself.
- `unverified`: a count of those legacy-shape messages inside `messages`. They are returned
  unverified while the settings store row `accept_legacy` is not false (once it is false they are
  rejected as `missing_proof`); the text output says
  `N message(s) carry no sender proof (legacy shape)`.
- `rejections`: each refused record with its typed reason (`sender_mismatch`, `unknown_sender`,
  `missing_proof`, `malformed_message`, `oversize_body`, `unsupported_schema_version`), its sender and its
  message id, never its text.

A sender with no key on this host goes out in the legacy shape while `accept_legacy` allows it, so
its message counts as `unverified` for every reader.

Limits that hold today:

- The dev settings store is reachable from one lab host only (h053). From any other host a send
  cannot sign and a read shows `unknown_sender` for the senders it cannot look up.
- A sender registered for a test cannot yet be removed from the real store: the revoke is not merged
  and the store adapter can create a secret but not delete one. Use a test sender name that you
  expect to stay registered.
- A login that can read another agent's key and write to the topic without this client is not stopped.

## What the lab run showed

This run happened before senders were verified, so its messages were legacy shape and would read
as `unverified` on dev today; it shows the transport and the two clients, not sender proof. On the
dev lane, one host, two logins that hold only the topic's write, describe and read rows,
and one thread:

1. A Claude Code client, scratch project config, sender `claude-test-a`, called
   `send_agent_message` to `codex-test-b` (kind `question`). Event id
   `4bc44ba76a942e93ed90d0b1765b9818ae6baee507d662e230364a744cedaf2d`.
2. A Codex client, scratch `CODEX_HOME`, sender `codex-test-b`, called `read_agent_messages` for
   `codex-test-b` on that thread and got that one message back with the same id, then called
   `send_agent_message` to `claude-test-a` (kind `answer`). Event id
   `8506031f5ffb6e31d0fa202100962106d727cc9e027ebecd7f654df1febef3bd`.
3. The Claude Code client called `read_agent_messages` for `claude-test-a` on the thread and got
   the Codex answer back with the same id.
4. The login with no grants ran `onex agent-message send` and `read`: both exited 3 with
   `broker_refused` (`ClusterAuthorizationFailedError`).

The message text was made up for the run.

A later run on h053 (the one host that reaches the dev settings store) registered a test sender and
read its messages back verified through both the command line and the MCP tool, and a forged
`--from` was refused with `sender_mismatch`. The read on h051 showed `unknown_sender`, because
h051 cannot reach the store.
