# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex agent-message``: send and read agent messages, and serve them as MCP tools.

A shell over the agent message client handlers. It parses arguments, builds the runtime and
prints the typed result as plain text, or as JSON with ``--json``. A refusal prints one line on
stderr and exits non-zero with no stack trace: 2 for a request to fix, 3 for a broker or node problem.

Command line::

    onex agent-message send --to codex:review --thread t-1 --kind question \\
      --platform claude --text "please review the diff"
    onex agent-message send --to some-lane --thread t-1 --kind answer --platform codex --text -@answer.txt
    onex agent-message read --to codex:review --thread t-1 --since 2026-11-23T13:00:00Z --limit 20 --json

``--to`` is a lane name or ``platform:name``; ``--kind`` is one of message, question, answer, notice;
``--platform`` is one of claude, codex, glm, hermes, gemini, other. ``--text`` takes the text, ``-@FILE``
to read a file, or ``-`` for stdin. The sender defaults to ``$ONEX_LANE``, then
``$ONEX_AGENT_IDENTITY``, then ``<platform>:<platform>``; ``--from`` overrides it, and the client
sets ``sent_at`` in UTC. The broker is the declared bus lane: ``--bus-lane dev`` (or
``$ONEX_AGENT_MESSAGE_BUS_LANE``) or ``--kafka-bootstrap``; ``--bus inmemory`` is the offline bus.
Refusals: missing_recipient, missing_thread, empty_text, unknown_platform, unknown_kind,
bad_since, bad_limit (exit 2); undeclared_broker, broker_refused, node_unavailable,
messaging_stopped, stop_state_unknown (exit 3). messaging_stopped: the settings store this host reads
holds the row that stops agent messages; stop_state_unknown: this host could not read its store, or the
store holds no messaging_store_marker row. A host whose settings name another store that holds a marker of
its own does not see the stop.

MCP server: ``onex agent-message serve-mcp --bus-lane dev`` serves two tools over stdio,
``send_agent_message(to, thread, kind, platform, text)`` and
``read_agent_messages(to, thread?, since?, limit?)``. ``kind`` and ``platform`` carry their closed
value lists in the tool schema; a refusal comes back as a tool error with the same text. Register
it as a stdio server whose command is ``onex`` and arguments ``agent-message serve-mcp --bus-lane
dev``, with ``ONEX_LANE`` (or ``ONEX_AGENT_IDENTITY``) in its environment so the sender is named and
``OMNIBASE_PATH`` (the workspace root holding the lane declaration) so the server finds the bus lane; without it a
read is refused ``broker_refused``:

- Claude Code: ``claude mcp add agent-message -e ONEX_LANE=<lane> -e OMNIBASE_PATH=<workspace root> -- onex agent-message serve-mcp --bus-lane dev``
- Codex: a ``[mcp_servers.agent-message]`` table in ``~/.codex/config.toml`` with
  ``command = "onex"`` and ``args = ["agent-message", "serve-mcp", "--bus-lane", "dev"]``.
- Gemini CLI: an entry under ``mcpServers`` in ``~/.gemini/settings.json`` with the same command and args.
- Hermes: the same command and arguments in its MCP server list.

A platform without MCP calls the command line from a shell.
"""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

import click

from omnimarket.nodes.node_agent_message_client_effect.concord_relay_settings import (
    load_concord_relay_config,
)
from omnimarket.nodes.node_agent_message_client_effect.handlers.handler_agent_hub_relay import (
    AgentHubRelayRefusalError,
    HandlerAgentHubRelay,
    hub_unreachable,
    next_backoff,
)
from omnimarket.nodes.node_agent_message_client_effect.handlers.handler_agent_message_send import (
    kind_names,
    platform_names,
)
from omnimarket.nodes.node_agent_message_client_effect.handlers.handler_concord_relay import (
    ConcordRelayRefusalError,
    HandlerConcordRelay,
)
from omnimarket.nodes.node_agent_message_client_effect.models.model_agent_hub_relay import (
    ModelAgentHubRelayConfig,
    ModelAgentHubRelayState,
)
from omnimarket.nodes.node_agent_message_client_effect.models.model_agent_message_request import (
    ModelAgentMessageReadRequest,
    ModelAgentMessageSendRequest,
)
from omnimarket.nodes.node_agent_message_client_effect.models.model_concord_relay import (
    ModelConcordRelayRequest,
    ModelConcordRelayState,
)
from omnimarket.nodes.node_agent_message_client_effect.models.refusal import (
    AgentMessageRefusalError,
)
from omnimarket.nodes.node_agent_message_client_effect.ports.protocol_concord_inbox import (
    ConcordUnavailableError,
)
from omnimarket.nodes.node_agent_message_client_effect.render import (
    render_read,
    render_refusal,
    render_sent,
)
from omnimarket.nodes.node_agent_message_client_effect.runtime import (
    AgentMessageRuntime,
    BusSettings,
)

_STDIN = "-"
_FILE_PREFIX = "-@"


def read_text_argument(value: str) -> str:
    """``-@<path>`` reads the text from a file, ``-`` from stdin; anything else is the text."""
    if value == _STDIN:
        return sys.stdin.read()
    if value.startswith(_FILE_PREFIX):
        path = Path(value[len(_FILE_PREFIX) :])
        try:
            return path.read_text(encoding="utf-8")
        except OSError as exc:
            raise click.UsageError(f"cannot read the text file {path}: {exc}") from None
    return value


def _runtime(ctx: click.Context) -> AgentMessageRuntime:
    if isinstance(ctx.obj, AgentMessageRuntime):
        return ctx.obj
    from omnimarket.nodes.node_agent_message_client_effect.adapter_bus_node import (
        bus_runtime,
    )

    settings = ctx.meta.get("agent_message_bus")
    return bus_runtime(settings if isinstance(settings, BusSettings) else BusSettings())


def _refuse(refusal: AgentMessageRefusalError, *, as_json: bool) -> None:
    click.echo(render_refusal(refusal, as_json=as_json), err=True)
    sys.exit(refusal.exit_code)


_bus_options = [
    click.option(
        "--omnibase-path",
        envvar="OMNIBASE_PATH",
        type=click.Path(file_okay=False, path_type=Path),
        default=None,
        help="Workspace root holding the lane declaration. Bound to $OMNIBASE_PATH.",
    ),
    click.option(
        "--bus",
        type=click.Choice(["kafka", "inmemory"]),
        default="kafka",
        show_default=True,
    ),
    click.option(
        "--bus-lane",
        envvar="ONEX_AGENT_MESSAGE_BUS_LANE",
        default=None,
        help="The declared bus lane to use, e.g. dev.",
    ),
    click.option(
        "--kafka-bootstrap", default=None, help="The broker, stated directly."
    ),
]


def with_bus_options(func: click.decorators.FC) -> click.decorators.FC:
    for option in reversed(_bus_options):
        func = option(func)
    return func


def _remember_bus(
    ctx: click.Context,
    *,
    omnibase_path: Path | None,
    bus: str,
    bus_lane: str | None,
    kafka_bootstrap: str | None,
) -> None:
    ctx.meta["agent_message_bus"] = BusSettings(
        bus=bus,
        bus_lane=bus_lane,
        kafka_bootstrap=kafka_bootstrap,
        omnibase_path=omnibase_path,
    )


@click.group("agent-message")
@click.pass_context
def agent_message_group(ctx: click.Context) -> None:
    """Send and read messages between agents on any platform, over the event bus."""
    ctx.meta.setdefault("agent_message_bus", BusSettings())


@agent_message_group.command("send")
@click.option("--to", "to", default="", help="Recipient: a lane name or platform:name.")
@click.option("--thread", default="", help="Conversation id the message belongs to.")
@click.option("--kind", default="", help=f"Message kind: one of {kind_names()}.")
@click.option(
    "--platform", default="", help=f"The sender's platform: one of {platform_names()}."
)
@click.option(
    "--text",
    default="",
    help="Message text; -@FILE reads it from a file, - from stdin.",
)
@click.option(
    "--from",
    "sender",
    default=None,
    help="Sender; defaults to $ONEX_LANE or $ONEX_AGENT_IDENTITY.",
)
@click.option("--json", "as_json", is_flag=True, help="Print JSON.")
@with_bus_options
@click.pass_context
def send_command(
    ctx: click.Context,
    to: str,
    thread: str,
    kind: str,
    platform: str,
    text: str,
    sender: str | None,
    as_json: bool,
    omnibase_path: Path | None,
    bus: str,
    bus_lane: str | None,
    kafka_bootstrap: str | None,
) -> None:
    """Send one message to a lane or platform:name on a thread."""
    _remember_bus(
        ctx,
        omnibase_path=omnibase_path,
        bus=bus,
        bus_lane=bus_lane,
        kafka_bootstrap=kafka_bootstrap,
    )
    request = ModelAgentMessageSendRequest(
        to=to,
        thread=thread,
        kind=kind,
        platform=platform,
        text=read_text_argument(text) if text else "",
        sender=sender,
    )
    try:
        result = _runtime(ctx).send(request)
    except AgentMessageRefusalError as refusal:
        _refuse(refusal, as_json=as_json)
        return
    click.echo(render_sent(result.message, as_json=as_json, duplicate=result.duplicate))


agent_message_group.add_command(send_command, "post")


def _reference(
    ctx: click.Context,
    kind: str,
    message_id: str,
    to: str,
    thread: str,
    platform: str,
    sender: str | None,
    as_json: bool,
    omnibase_path: Path | None,
    bus: str,
    bus_lane: str | None,
    kafka_bootstrap: str | None,
) -> None:
    _remember_bus(
        ctx,
        omnibase_path=omnibase_path,
        bus=bus,
        bus_lane=bus_lane,
        kafka_bootstrap=kafka_bootstrap,
    )
    request = ModelAgentMessageSendRequest(
        to=to,
        thread=thread,
        kind=kind,
        platform=platform,
        sender=sender,
        target_message_id=message_id,
    )
    try:
        result = _runtime(ctx).send(request)
    except AgentMessageRefusalError as refusal:
        _refuse(refusal, as_json=as_json)
        return
    click.echo(render_sent(result.message, as_json=as_json, duplicate=result.duplicate))


def _reference_options(func: click.decorators.FC) -> click.decorators.FC:
    decorators: list[Callable[[Any], Any]] = [
        click.option(
            "--id",
            "message_id",
            default="",
            help="The id of the message, as `read` shows it.",
        ),
        click.option(
            "--to",
            "to",
            default="",
            help="The message's recipient, as `read` shows it.",
        ),
        click.option("--thread", default="", help="The message's conversation."),
        click.option(
            "--platform",
            default="",
            help=f"The caller's platform: one of {platform_names()}.",
        ),
        click.option(
            "--from",
            "sender",
            default=None,
            help="Sender; defaults to $ONEX_LANE or $ONEX_AGENT_IDENTITY.",
        ),
        click.option("--json", "as_json", is_flag=True, help="Print JSON."),
        with_bus_options,
        click.pass_context,
    ]
    for option in reversed(decorators):
        func = option(func)
    return func


@agent_message_group.command("remove")
@_reference_options
def remove_command(ctx: click.Context, **kwargs: Any) -> None:
    """Retract a message you sent: the topic keeps it, readers hide it."""
    _reference(ctx, "retract", **kwargs)


@agent_message_group.command("upvote")
@_reference_options
def upvote_command(ctx: click.Context, **kwargs: Any) -> None:
    """Upvote a message: one vote per sender, a second vote changes nothing."""
    _reference(ctx, "upvote", **kwargs)


@agent_message_group.command("read")
@click.option("--to", "to", default="", help="Recipient whose messages to read.")
@click.option("--thread", default=None, help="Only this conversation.")
@click.option(
    "--since", default=None, help="Only messages sent at or after this ISO-8601 time."
)
@click.option(
    "--limit",
    default=50,
    show_default=True,
    type=int,
    help="At most this many, newest kept.",
)
@click.option(
    "--kind",
    default=None,
    help=f"Only this kind: one of {kind_names()}. Without it, retract and upvote messages are folded into the answer.",
)
@click.option("--json", "as_json", is_flag=True, help="Print JSON.")
@with_bus_options
@click.pass_context
def read_command(
    ctx: click.Context,
    to: str,
    thread: str | None,
    since: str | None,
    limit: int,
    kind: str | None,
    as_json: bool,
    omnibase_path: Path | None,
    bus: str,
    bus_lane: str | None,
    kafka_bootstrap: str | None,
) -> None:
    """Read the messages addressed to a recipient, oldest first."""
    _remember_bus(
        ctx,
        omnibase_path=omnibase_path,
        bus=bus,
        bus_lane=bus_lane,
        kafka_bootstrap=kafka_bootstrap,
    )
    request = ModelAgentMessageReadRequest(
        to=to, thread=thread, since=since, limit=limit, kind=kind
    )
    try:
        result = _runtime(ctx).read(request)
    except AgentMessageRefusalError as refusal:
        _refuse(refusal, as_json=as_json)
        return
    click.echo(render_read(result, as_json=as_json))


def _load_relay_state(path: Path) -> ModelAgentHubRelayState:
    if not path.exists():
        return ModelAgentHubRelayState()
    return ModelAgentHubRelayState.model_validate_json(path.read_text(encoding="utf-8"))


def _save_relay_state(path: Path, state: ModelAgentHubRelayState) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    scratch = path.with_suffix(path.suffix + ".tmp")
    scratch.write_text(state.model_dump_json(indent=2), encoding="utf-8")
    scratch.replace(path)


@agent_message_group.command("relay-agent-hub")
@click.option(
    "--hub-url",
    required=True,
    help="The Agent Hub on this host; loopback only, for example http://127.0.0.1:18790.",
)
@click.option(
    "--hub-token-file",
    required=True,
    type=click.Path(dir_okay=False, path_type=Path),
    help="The hub's token file; read, never printed.",
)
@click.option("--channel", default="general", show_default=True)
@click.option(
    "--relay-handle",
    default="onex-bus",
    show_default=True,
    help="The room handle the relay answers to and posts as.",
)
@click.option(
    "--bus-sender",
    default="",
    help="The registered relay sender; defaults to $ONEX_LANE or $ONEX_AGENT_IDENTITY.",
)
@click.option("--bus-to", default="", help="The lane the room's messages go to.")
@click.option(
    "--bus-peer",
    "bus_peers",
    multiple=True,
    help="A topic sender whose messages are posted into the room; defaults to --bus-to.",
)
@click.option("--thread", default="", help="The relay's conversation on the topic.")
@click.option(
    "--state-file",
    required=True,
    type=click.Path(dir_okay=False, path_type=Path),
    help="Where the relay keeps its cursors between passes.",
)
@click.option(
    "--interval",
    default=0.0,
    type=float,
    help="Seconds between passes; 0 runs one pass and exits.",
)
@click.option(
    "--passes",
    default=0,
    type=int,
    help="With --interval, stop after this many passes; 0 runs until stopped.",
)
@with_bus_options
@click.pass_context
def relay_agent_hub_command(
    ctx: click.Context,
    hub_url: str,
    hub_token_file: Path,
    channel: str,
    relay_handle: str,
    bus_sender: str,
    bus_to: str,
    bus_peers: tuple[str, ...],
    thread: str,
    state_file: Path,
    interval: float,
    passes: int,
    omnibase_path: Path | None,
    bus: str,
    bus_lane: str | None,
    kafka_bootstrap: str | None,
) -> None:
    """Relay between a local Agent Hub room and the agent message topic (pilot, OMN-26583).

    Prints one JSON line per pass: the event ids sent to the topic, the room sequence numbers
    posted, senders left in the topic, and the read's unverified and rejection counts. While agent
    messages are stopped a pass is refused and the relay keeps its place; after the start it carries
    what waited, of the topic at most the newest 200 messages. With --interval a stop ends this
    command (exit 3); the installed unit starts it again, by hand you start it again yourself.
    """
    _remember_bus(
        ctx,
        omnibase_path=omnibase_path,
        bus=bus,
        bus_lane=bus_lane,
        kafka_bootstrap=kafka_bootstrap,
    )
    from omnimarket.nodes.node_agent_message_client_effect.adapter_agent_hub_room import (
        AgentHubRoomHttp,
    )

    config = ModelAgentHubRelayConfig(
        channel=channel,
        relay_handle=relay_handle,
        bus_sender=bus_sender,
        bus_to=bus_to,
        bus_peers=bus_peers,
        thread=thread,
    )
    done = 0
    try:
        room = AgentHubRoomHttp(hub_url, hub_token_file)
        handler = HandlerAgentHubRelay(
            room,
            _runtime(ctx),
            checkpoint=partial(_save_relay_state, state_file),
        )
        wait = 0.0
        while True:
            try:
                report = handler.relay_once(config, _load_relay_state(state_file))
            except OSError as unreachable:
                # A hub that refuses connections is waited out inside this process (OMN-27631); the file
                # keeps the place of what was sent, so the retry resumes from it.
                if interval <= 0 or not hub_unreachable(unreachable):
                    raise
                wait = next_backoff(wait, interval)
                click.echo(
                    f"waiting: hub unreachable ({unreachable}); retrying in {wait:g}s",
                    err=True,
                )
                time.sleep(wait)
                continue
            wait = 0.0
            click.echo(report.model_dump_json(exclude={"state"}))
            done += 1
            if interval <= 0 or (passes and done >= passes):
                return
            time.sleep(interval)
    except AgentHubRelayRefusalError as refusal:
        click.echo(f"refused: relay: {refusal}", err=True)
        sys.exit(refusal.exit_code)
    except AgentMessageRefusalError as refusal:
        _refuse(refusal, as_json=False)


def _load_concord_state(path: Path) -> ModelConcordRelayState:
    if not path.exists():
        return ModelConcordRelayState()
    try:
        return ModelConcordRelayState.model_validate_json(
            path.read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        raise ConcordRelayRefusalError(
            f"the state file {path} cannot be read as relay state"
        ) from None


def _save_concord_state(path: Path, state: ModelConcordRelayState) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    scratch = path.with_suffix(path.suffix + ".tmp")
    descriptor = os.open(scratch, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(state.model_dump_json(indent=2))
    scratch.replace(path)


@agent_message_group.command("relay-concord")
@click.option(
    "--settings",
    "settings_file",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="A YAML file of the contract's concord_relay keys that names the agent, the bus names and the allowlist.",
)
@click.option(
    "--state-file",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Where the relay keeps its position and dedup keys; else the settings' state_file.",
)
@click.option(
    "--passes",
    default=0,
    type=int,
    help="Stop after this many passes; 0 runs until stopped.",
)
@with_bus_options
@click.pass_context
def relay_concord_command(
    ctx: click.Context,
    settings_file: Path | None,
    state_file: Path | None,
    passes: int,
    omnibase_path: Path | None,
    bus: str,
    bus_lane: str | None,
    kafka_bootstrap: str | None,
) -> None:
    """Relay between one agent's Concord inbox and the agent message topic (OMN-17427).

    Prints one JSON line per pass: ids carried each way and refusals by id, never message text. A
    pass Concord or the bus fails says so on stderr, marks nothing unsent as sent, and is retried;
    the run exits 3 when the last pass failed. A stop of agent messages is such a pass; after the
    start what waited is carried within max_messages_per_hour.
    """
    from omnimarket.nodes.node_agent_message_client_effect.adapter_concord_cli import (
        ConcordCli,
    )

    try:
        config = load_concord_relay_config(settings_file)
        declared_state = config.state_file.strip()
        if state_file is None and not declared_state:
            raise ConcordRelayRefusalError(
                "state_file is unset: name it in the settings file or pass --state-file"
            )
        path = state_file or Path(declared_state).expanduser()
        _remember_bus(
            ctx,
            omnibase_path=omnibase_path,
            bus=bus,
            bus_lane=bus_lane or (None if kafka_bootstrap else config.bus_lane),
            kafka_bootstrap=kafka_bootstrap,
        )
        runtime = _runtime(ctx)
        concord = ConcordCli(
            config.concord_command,
            agent_id=config.concord_agent_id,
            agent_kind=config.concord_agent_kind,
            timeout=config.command_timeout_seconds,
            environ=runtime.environ,
        )
        handler = HandlerConcordRelay()
        done = 0
        wait = 0.0
        while True:
            failure = ""
            try:
                report = handler.handle(
                    ModelConcordRelayRequest(
                        config=config, state=_load_concord_state(path)
                    ),
                    inbox=concord,
                    runtime=runtime,
                    checkpoint=lambda state: _save_concord_state(path, state),
                )
            except ConcordUnavailableError as down:
                failure = str(down)
            except AgentMessageRefusalError as refusal:
                if refusal.exit_code == ConcordRelayRefusalError.exit_code:
                    raise
                failure = str(refusal)
            done += 1
            if failure:
                click.echo(
                    f"FAILED: relay pass, nothing unsent is marked sent: {failure}",
                    err=True,
                )
                if passes and done >= passes:
                    sys.exit(3)
                wait = next_backoff(wait, config.interval_seconds)
                time.sleep(wait)
                continue
            wait = 0.0
            _save_concord_state(path, report.state)
            click.echo(report.model_dump_json(exclude={"state"}))
            if passes and done >= passes:
                return
            time.sleep(config.interval_seconds)
    except ConcordRelayRefusalError as refusal:
        click.echo(f"refused: relay: {refusal}", err=True)
        sys.exit(refusal.exit_code)
    except AgentMessageRefusalError as refusal:
        _refuse(refusal, as_json=False)


@agent_message_group.command("serve-mcp")
@with_bus_options
@click.pass_context
def serve_mcp_command(
    ctx: click.Context,
    omnibase_path: Path | None,
    bus: str,
    bus_lane: str | None,
    kafka_bootstrap: str | None,
) -> None:
    """Serve send_agent_message and read_agent_messages as MCP tools over stdio."""
    _remember_bus(
        ctx,
        omnibase_path=omnibase_path,
        bus=bus,
        bus_lane=bus_lane,
        kafka_bootstrap=kafka_bootstrap,
    )
    from omnimarket.nodes.node_agent_message_client_effect.mcp_server import (
        build_server,
    )

    build_server(_runtime(ctx)).run(transport="stdio")
