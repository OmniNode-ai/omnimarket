# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``concord`` and ``concord-mcp`` for a session whose Concord store runs in a cluster pod.

Run as ``concord`` it carries the vendor's commands into the pod; a delivery (``inbox drain``, ``watch``, ``rewake``) is
offered by the pod, written to this session, and only then confirmed, so a connection cut on the way leaves the message
undelivered and it is offered again. Run as ``concord-mcp`` (or with ``--mcp``) it stays up for the whole session and
holds one remote MCP server behind it: when that dies (the pod was replaced) it starts another and repeats the client's
``initialize``, so the tools never leave the session. A call to a tool named in ``replay_tools`` whose reply was lost is
asked again: the vendor marks a message read while it builds that reply.

This is the node's session-machine runtime, started by the ``concord`` launcher the node renders. It imports the standard
library and one small adapter, so a hook starts it quickly. Every setting comes from the JSON file the node renders
beside the launcher; none has a value here, and the adapter reads the process only for who the session is.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import selectors
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from importlib.resources import files
from pathlib import Path
from typing import Any

import yaml

from omnimarket.handlers.adapter_harness_session import (
    session_value,
    session_variables,
)

# Formats the vendor prints for a hook: the hook payload arrives on stdin.
_HOOK_FORMATS = ("post-tool-use", "stop", "pre-tool-use")
# Commands a session hook runs: a lost connection is said on stderr and never fails the hook.
_HOOK_COMMANDS = ("inbox register", "inbox observe", "inbox release")
_REWAKE_EXIT = 2
_SELECT_TIMEOUT_SECONDS: float = yaml.safe_load(
    (files("omnimarket.nodes.node_concord_bridge_effect") / "contract.yaml").read_text(
        encoding="utf-8"
    )
)["client_loop"]["select_timeout_seconds"]


def load_config(path: Path) -> dict[str, Any]:
    config: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return config


def remote_command(config: dict[str, Any], command: list[str]) -> list[str]:
    """The command as this machine runs it: the transport, then the session's identity, then the pod's command."""
    pairs = [f"{key}={value}" for key, value in config["remote_env"].items()]
    pairs += session_variables(config["forward_env"])
    return [*config["transport_argv"], "env", *pairs, *command]


def _note(text: str) -> None:
    sys.stderr.write(f"concord bridge: {text}\n")


def call(
    config: dict[str, Any], op: str, request: dict[str, Any]
) -> dict[str, Any] | None:
    """One delivery operation in the pod, or ``None`` when its whole answer did not arrive."""
    command = remote_command(
        config, [config["remote_python"], config["remote_delivery"], op]
    )
    try:
        done = subprocess.run(
            command,
            input=json.dumps(request).encode(),
            capture_output=True,
            timeout=config["call_timeout_seconds"],
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        _note(f"{op} did not complete ({type(exc).__name__})")
        return None
    if done.returncode != 0:
        tail = done.stderr.decode(errors="replace").strip()[-300:]
        _note(f"{op} exited {done.returncode}: {tail}")
        return None
    try:
        answer = json.loads(done.stdout)
    except ValueError:
        _note(f"{op} answer arrived incomplete")
        return None
    return answer if isinstance(answer, dict) and answer.get("ok") else None


@contextlib.contextmanager
def _unconfirmed(config: dict[str, Any]) -> Iterator[list[dict[str, Any]]]:
    """What this session was shown and the pod has not yet been told about, held under a file lock."""
    state = Path(config["state_dir"]).expanduser()
    state.mkdir(parents=True, exist_ok=True)
    owner = session_value(config["session_env"]) or session_value(config["agent_env"])
    path = state / f"unconfirmed-{hashlib.sha256(owner.encode()).hexdigest()[:16]}.json"
    with open(path.with_suffix(".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            entries: list[dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            entries = []
        yield entries
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(entries), encoding="utf-8")
        temporary.replace(path)


def _confirm(config: dict[str, Any], entry: dict[str, Any]) -> None:
    if call(config, "confirm", {**entry["claim"], "ids": entry["ids"]}) is None:
        return
    with _unconfirmed(config) as entries:
        entries[:] = [e for e in entries if e != entry]


def deliver(
    config: dict[str, Any], request: dict[str, Any], emit: Callable[[str], None]
) -> dict[str, Any] | None:
    """Offer, write to the session, then confirm. Nothing is confirmed that was not written."""
    with _unconfirmed(config) as entries:
        waiting = list(entries)
    for entry in waiting:
        _confirm(config, entry)
    with _unconfirmed(config) as entries:
        seen = [ident for entry in entries for ident in entry["ids"]]
    answer = call(config, "offer", {**request, "seen": seen})
    if answer is None:
        return None
    if answer["stdout"]:
        emit(answer["stdout"])
    if (answer["stdout"] or answer["ids"]) and answer.get("claim"):
        entry = {"claim": answer["claim"], "ids": answer["ids"]}
        with _unconfirmed(config) as entries:
            entries.append(entry)
        _confirm(config, entry)
    return answer


def _to_stdout(text: str) -> None:
    sys.stdout.write(text)
    sys.stdout.flush()


def _payload() -> str:
    return "" if sys.stdin.isatty() else sys.stdin.read()


def _delivery_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="concord inbox", add_help=False)
    parser.add_argument("--agent")
    parser.add_argument("--provider", default="claude-code")
    parser.add_argument("--from-hook", action="store_true")
    parser.add_argument("--payload-stdin", action="store_true")
    parser.add_argument("--format")
    parser.add_argument("--interval", type=int)
    parser.add_argument("--once", action="store_true")
    return parser


def drain(config: dict[str, Any], arguments: list[str]) -> int:
    args = _delivery_parser().parse_args(arguments)
    format_ = args.format or "json"
    wants_payload = args.from_hook or args.payload_stdin or format_ in _HOOK_FORMATS
    request = {
        "agent": args.agent,
        "provider": args.provider,
        "from_hook": args.from_hook,
        "format": format_,
        "payload": _payload() if wants_payload else None,
    }
    deliver(config, request, _to_stdout)
    return 0


def watch(config: dict[str, Any], arguments: list[str]) -> int:
    """The vendor's ``inbox watch``, as repeated confirmed drains: its own stream would mark before it arrives."""
    args = _delivery_parser().parse_args(arguments)
    payload = _payload() if args.from_hook else None
    request = {
        "agent": args.agent,
        "provider": args.provider,
        "from_hook": args.from_hook,
        "format": "monitor",
        "payload": payload,
    }
    pause = args.interval / 1000 if args.interval else config["poll_seconds"]
    parent = os.getppid()
    while os.getppid() == parent:
        answer = deliver(config, request, _to_stdout)
        if args.once and answer and answer["stdout"]:
            break
        time.sleep(pause)
    return 0


def rewake(config: dict[str, Any], arguments: list[str]) -> int:
    """Wait in an ``asyncRewake`` hook for the next message, then exit 2 with it on stderr."""
    entrypoint = session_value(config["entrypoint_env"])
    if entrypoint == "sdk-cli":
        return 0
    sdk_host = entrypoint in ("sdk-ts", "sdk-py")
    payload = _payload()
    if not sdk_host and not payload.strip():
        return 0
    state = Path(config["state_dir"]).expanduser()
    state.mkdir(parents=True, exist_ok=True)
    session = session_value(config["session_env"])
    claim = state / f"waiter-{hashlib.sha256(session.encode()).hexdigest()[:16]}"
    newest = uuid.uuid4().hex
    claim.write_text(newest)
    request = {
        "agent": None,
        "provider": "claude-code",
        "from_hook": False,
        "format": "rewake",
        "payload": payload,
        "dormant_if_receiver": not sdk_host,
    }
    parent = os.getppid()
    shown: list[str] = []

    def emit(text: str) -> None:
        sys.stderr.write(text)
        sys.stderr.flush()
        shown.append(text)

    while os.getppid() == parent and claim.read_text() == newest:
        deliver(config, request, emit)
        if shown:
            return _REWAKE_EXIT
        time.sleep(config["poll_seconds"])
    return 0


def passthrough(config: dict[str, Any], arguments: list[str]) -> int:
    """A vendor command that delivers nothing, run in the pod as it is."""
    spoken = " ".join(arguments)
    if not any(
        spoken == allowed or spoken.startswith(f"{allowed} ")
        for allowed in config["passthrough_commands"]
    ):
        _note(
            f"'{spoken[:80]}' is not carried over this bridge: it could mark a message delivered "
            "before this session has it, or it is not declared in passthrough_commands"
        )
        return 64
    hook = spoken.startswith(_HOOK_COMMANDS)
    wants_stdin = (
        "--from-hook" in arguments
        or "--payload-stdin" in arguments
        or arguments[:2] == ["inbox", "observe"]
        or ("--json" in arguments and "-" in arguments)
    )
    data = _payload().encode() if wants_stdin else b""
    command = remote_command(config, [*config["remote_concord"], *arguments])
    try:
        done = subprocess.run(
            command,
            input=data,
            capture_output=True,
            timeout=config["call_timeout_seconds"],
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        _note(f"the pod did not answer ({type(exc).__name__})")
        return 0 if hook else 1
    sys.stdout.buffer.write(done.stdout)
    sys.stderr.buffer.write(done.stderr)
    return 0 if hook else done.returncode


class McpBridge:
    """One MCP server for the client, over as many remote servers as the session's life needs."""

    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self.selector = selectors.DefaultSelector()
        self.buffers: dict[str, bytes] = {"client": b"", "server": b""}
        self.server: subprocess.Popen[bytes] | None = None
        self.up = False
        self.started_at = 0.0
        self.next_attempt = 0.0
        self.serial = 0
        self.initialize: dict[str, Any] | None = None
        self.initialize_answered = False
        self.client_initialized = False
        self.private_initialize = ""
        self.ping = ""
        self.ping_at = 0.0
        self.heard_at = 0.0
        self.in_flight: dict[Any, dict[str, Any]] = {}
        self.replayed: dict[Any, int] = {}
        self.queued: list[tuple[float, dict[str, Any]]] = []

    def to_client(self, message: dict[str, Any]) -> None:
        sys.stdout.write(json.dumps(message, separators=(",", ":")) + "\n")
        sys.stdout.flush()

    def error(self, ident: object, text: str) -> None:
        self.to_client(
            {"jsonrpc": "2.0", "id": ident, "error": {"code": -32000, "message": text}}
        )

    def to_server(self, message: dict[str, Any]) -> bool:
        if self.server is None or self.server.stdin is None:
            return False
        try:
            self.server.stdin.write((json.dumps(message) + "\n").encode())
            self.server.stdin.flush()
        except OSError:
            self.drop()
            return False
        return True

    def forward(self, message: dict[str, Any]) -> None:
        if "method" in message and "id" in message:
            self.in_flight[message["id"]] = message
        self.to_server(message)

    def connect(self) -> None:
        """Start a remote server and give it the handshake; a client already initialized never sees this one."""
        if self.initialize is None:
            return
        try:
            self.server = subprocess.Popen(
                remote_command(self.config, list(self.config["remote_concord_mcp"])),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            _note(f"cannot start the transport ({type(exc).__name__})")
            self.next_attempt = (
                time.monotonic() + self.config["reconnect_retry_seconds"]
            )
            return
        assert self.server.stdout is not None
        self.selector.register(self.server.stdout, selectors.EVENT_READ, "server")
        self.buffers["server"] = b""
        self.started_at = time.monotonic()
        if self.initialize_answered:
            self.serial += 1
            self.private_initialize = f"concord-bridge-initialize-{self.serial}"
            self.to_server({**self.initialize, "id": self.private_initialize})
        else:
            self.to_server(self.initialize)

    def drop(self) -> None:
        """The remote server is gone: answer what was in flight and arrange the next one."""
        server, self.server = self.server, None
        if server is None:
            return
        if server.stdout is not None:
            self.selector.unregister(server.stdout)
        server.kill()
        server.wait()
        if self.up:
            _note("connection to the pod lost; reconnecting")
        self.up = False
        self.ping = ""
        for ident, message in list(self.in_flight.items()):
            if message["method"] != "initialize":
                del self.in_flight[ident]
                if self.ask_again(message):
                    continue
                self.error(
                    ident,
                    "The connection to Concord was lost while this call was in flight; "
                    "it may or may not have been applied. Call it again.",
                )
        self.next_attempt = time.monotonic() + self.config["reconnect_retry_seconds"]

    def ask_again(self, message: dict[str, Any]) -> bool:
        """Queue a lost read for the next server, as often as an unconfirmed message is delivered again."""
        ident = message["id"]
        if (
            message["method"] != "tools/call"
            or message.get("params", {}).get("name") not in self.config["replay_tools"]
            or self.replayed.get(ident, 0) >= self.config["max_redeliveries"]
        ):
            return False
        self.replayed[ident] = self.replayed.get(ident, 0) + 1
        deadline = time.monotonic() + self.config["reconnect_deadline_seconds"]
        self.queued.append((deadline, message))
        return True

    def connected(self) -> None:
        self.up = True
        self.heard_at = time.monotonic()
        if self.client_initialized:
            self.to_server({"jsonrpc": "2.0", "method": "notifications/initialized"})
        queued, self.queued = self.queued, []
        for _, message in queued:
            self.forward(message)

    def from_client(self, message: dict[str, Any]) -> None:
        method = message.get("method")
        if method == "initialize":
            self.initialize = message
            self.in_flight[message["id"]] = message
            if self.server is None:
                self.connect()
            return
        if method == "notifications/initialized":
            self.client_initialized = True
        if self.up:
            self.forward(message)
        elif method and "id" in message:
            deadline = time.monotonic() + self.config["reconnect_deadline_seconds"]
            self.queued.append((deadline, message))

    def from_server(self, message: dict[str, Any]) -> None:
        self.heard_at = time.monotonic()
        ident = message.get("id")
        if "method" not in message:
            if ident == self.private_initialize:
                self.connected()
                return
            if ident == self.ping:
                self.ping = ""
                return
            request = self.in_flight.pop(ident, None)
            self.replayed.pop(ident, None)
            self.to_client(message)
            if request is not None and request["method"] == "initialize":
                self.initialize_answered = True
                self.connected()
            return
        self.to_client(message)

    def tick(self) -> None:
        now = time.monotonic()
        for deadline, message in list(self.queued):
            if now >= deadline:
                self.queued.remove((deadline, message))
                self.error(
                    message["id"],
                    "Concord is unreachable: the pod did not come back within "
                    f"{self.config['reconnect_deadline_seconds']} seconds. The tools stay; call again.",
                )
        if self.server is None:
            if self.initialize is not None and now >= self.next_attempt:
                self.connect()
        elif not self.up:
            if now - self.started_at > self.config["call_timeout_seconds"]:
                self.drop()
        elif self.ping:
            silent = now - max(self.ping_at, self.heard_at)
            if silent > self.config["keepalive_timeout_seconds"]:
                self.drop()
        elif now - self.heard_at >= self.config["keepalive_seconds"]:
            self.serial += 1
            self.ping, self.ping_at = f"concord-bridge-ping-{self.serial}", now
            self.to_server({"jsonrpc": "2.0", "id": self.ping, "method": "ping"})

    def lines(self, side: str, chunk: bytes) -> Iterator[dict[str, Any]]:
        *whole, self.buffers[side] = (self.buffers[side] + chunk).split(b"\n")
        for line in whole:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if isinstance(message, dict):
                yield message

    def run(self) -> int:
        self.selector.register(sys.stdin.fileno(), selectors.EVENT_READ, "client")
        try:
            while True:
                for key, _ in self.selector.select(timeout=_SELECT_TIMEOUT_SECONDS):
                    side = str(key.data)
                    if side == "server" and (
                        self.server is None or key.fileobj is not self.server.stdout
                    ):
                        continue
                    chunk = os.read(key.fd, 65536)
                    if side == "client":
                        if not chunk:
                            return 0
                        for message in self.lines(side, chunk):
                            self.from_client(message)
                    elif not chunk:
                        self.drop()
                    else:
                        for message in self.lines(side, chunk):
                            self.from_server(message)
                self.tick()
        finally:
            if self.server is not None:
                self.server.kill()


def entry(config_path: Path, argv: list[str], program: str) -> int:
    """What the rendered launcher runs: ``concord`` or, under its second name, ``concord-mcp``."""
    config = load_config(config_path)
    if program == "concord-mcp" or argv[:1] == ["--mcp"]:
        return McpBridge(config).run()
    deliveries = {"drain": drain, "watch": watch, "rewake": rewake}
    if argv[:1] == ["inbox"] and len(argv) > 1 and argv[1] in deliveries:
        return deliveries[argv[1]](config, argv[2:])
    # Answered here: the bridge is a Concord workspace by being configured, and a monitor asks this once at its start,
    # so a pod that is restarting at that moment must not switch the session's monitor off. There is no cloud store.
    if argv[:2] == ["inbox", "status"] and "--json" not in argv:
        if "--cloud" in argv:
            return 1
        _to_stdout("Concord workspace present.\n")
        return 0
    return passthrough(config, argv)
