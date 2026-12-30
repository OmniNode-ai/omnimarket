# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The MCP tools stay in the session when the pod goes away, and the connection comes back by itself."""

from __future__ import annotations

import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.unit.nodes.node_concord_bridge_effect.support import LocalPod

pytestmark = pytest.mark.unit

# A minimal MCP server. While ``down`` exists it refuses to start, as a pod that is not ready refuses an exec. A
# ``tools/call`` of ``hang`` is never answered, so a test can kill the server with a call in flight.
_FAKE_MCP = """
import json, os, sys
root = sys.argv[1]
if os.path.exists(os.path.join(root, "down")):
    sys.exit(1)
open(os.path.join(root, "pid"), "w").write(str(os.getpid()))
ready = False
for line in sys.stdin:
    message = json.loads(line)
    method, ident = message.get("method"), message.get("id")
    if method == "initialize":
        result = {"protocolVersion": message["params"]["protocolVersion"], "capabilities": {"tools": {}},
                  "serverInfo": {"name": "fake", "version": "0"}}
    elif method == "notifications/initialized":
        ready = True
        continue
    elif method == "tools/call":
        name = message["params"]["name"]
        hung = os.path.join(root, "hung-" + name)
        if name == "hang" or (message["params"]["arguments"].get("hang_first") and not os.path.exists(hung)):
            open(hung, "w").close()
            continue
        result = {"content": [{"type": "text", "text": "ready" if ready else "not initialized"}]}
    else:
        result = {}
    print(json.dumps({"jsonrpc": "2.0", "id": ident, "result": result}), flush=True)
"""


class Session:
    """An MCP client talking to the shim the way Claude Code does: one process for the whole session."""

    def __init__(self, pod: LocalPod) -> None:
        self.root = pod.root
        server = pod.root / "mcp.py"
        server.write_text(_FAKE_MCP)
        config = json.loads(pod.config.read_text())
        config["transport_argv"] = []
        config["remote_concord_mcp"] = [sys.executable, str(server), str(pod.root)]
        pod.config.write_text(json.dumps(config))
        self.process = subprocess.Popen(
            [sys.executable, str(pod.client), "--mcp"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            env=pod.env(),
        )
        self.replies: queue.Queue[dict[str, Any]] = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            self.replies.put(json.loads(line))

    def write(self, message: dict[str, Any]) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        self.process.stdin.flush()

    def reply(self, ident: int) -> dict[str, Any]:
        answer = self.replies.get(timeout=30)
        assert answer["id"] == ident, answer
        return answer

    def call(
        self, ident: int, name: str = "inspect_work", *, hang_first: bool = False
    ) -> None:
        arguments = {"hang_first": True} if hang_first else {}
        self.write(
            {
                "id": ident,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )

    def open(self) -> None:
        params = {"protocolVersion": "2025-06-18", "capabilities": {}}
        self.write({"id": 1, "method": "initialize", "params": params})
        self.reply(1)
        self.write({"method": "notifications/initialized"})

    def kill_server(self) -> None:
        os.kill(int((self.root / "pid").read_text()), signal.SIGKILL)

    def close(self) -> None:
        assert self.process.stdin is not None
        self.process.stdin.close()
        self.process.wait(timeout=30)


@pytest.fixture
def session(tmp_path: Path) -> Iterator[Session]:
    client = Session(LocalPod(tmp_path))
    client.open()
    try:
        yield client
    finally:
        client.close()


def test_tools_answer_again_after_the_server_is_replaced_with_no_reconnect_by_the_client(
    session: Session,
) -> None:
    session.call(2)
    assert session.reply(2)["result"]["content"][0]["text"] == "ready"

    (session.root / "down").write_text("")
    session.kill_server()
    time.sleep(0.5)
    session.call(3)  # asked while the pod is away: it waits
    time.sleep(1)
    (session.root / "down").unlink()

    assert session.reply(3)["result"]["content"][0]["text"] == "ready"
    assert session.process.poll() is None


def test_a_call_in_flight_at_the_cut_gets_an_error_instead_of_silence(
    session: Session,
) -> None:
    session.call(2, "hang")
    time.sleep(0.5)
    session.kill_server()

    assert "lost" in session.reply(2)["error"]["message"]
    session.call(3)
    assert session.reply(3)["result"]["content"][0]["text"] == "ready"


def test_a_read_that_loses_its_reply_is_asked_again_and_reaches_the_session(
    session: Session,
) -> None:
    # The vendor marks a message read while it builds the reply to inspect_work, so a lost reply must be asked for again.
    session.call(2, "inspect_work", hang_first=True)
    time.sleep(0.5)
    session.kill_server()

    assert session.reply(2)["result"]["content"][0]["text"] == "ready"


def test_a_write_that_loses_its_reply_is_not_repeated(session: Session) -> None:
    session.call(2, "update_work", hang_first=True)
    time.sleep(0.5)
    session.kill_server()

    assert "lost" in session.reply(2)["error"]["message"]
