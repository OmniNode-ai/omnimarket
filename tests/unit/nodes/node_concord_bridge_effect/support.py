# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A local stand-in of the pod: the real shim and pod delivery, a fake vendor store and a connection that can be cut."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from omnimarket.nodes import node_concord_bridge_effect
from omnimarket.nodes.node_concord_bridge_effect.handlers.handler_concord_bridge import (
    client_launcher,
)

DELIVERY = Path(node_concord_bridge_effect.__file__).parent / "pod" / "delivery.py"

_FAKE_ADAPTER = """
import json, os, sys, time
store_path = os.environ["FAKE_STORE"]
store = json.load(open(store_path))
request = json.load(sys.stdin)
me = os.environ.get("CONCORD_AGENT_ID", "").rsplit(":", 1)[-1]
pending = [i for i, m in store.items() if m["status"] == "sent" and m["to"] == me]
if sys.argv[1] == "peek":
    meet = os.environ.get("FAKE_MEET", "")
    if meet:
        # Each recipient's read waits for the other's to have started: offers that take turns across recipients fail.
        open(os.path.join(meet, me), "w").close()
        other = os.path.join(meet, "a" if me == "b" else "b")
        deadline = time.monotonic() + 10
        while not os.path.exists(other):
            if time.monotonic() > deadline:
                sys.exit("the other recipient's read never started")
            time.sleep(0.05)
    ids = [i for i in pending if i not in request["exclude"]]
    out = "".join(f"[concord from x id={i}] {store[i]['content']}\\n" for i in ids)
    answer = {"claim": {"agent_id": me}, "ids": ids, "pending": pending, "stdout": out}
else:
    claimed = [i for i in request["ids"] if i in pending]
    for i in claimed:
        store[i]["status"] = "delivered"
    json.dump(store, open(store_path, "w"))
    answer = {"claimed": claimed}
print(json.dumps(answer))
"""

# Runs the command unless told to cut: ``drop_request`` never reaches the pod, ``drop_reply`` runs there and loses the
# answer, ``half_reply`` loses the second half of it. One line of the control file is spent per call of the named op.
_CUT_TRANSPORT = """
import subprocess, sys
control, command = sys.argv[1], sys.argv[2:]
command = command[command.index("--") + 1:]
lines = [l.split() for l in open(control).read().splitlines() if l.strip()]
mode = None
for index, (op, how) in enumerate(lines):
    if command[-1] == op:
        mode = how
        del lines[index]
        break
open(control, "w").write("".join(f"{a} {b}\\n" for a, b in lines))
if mode == "drop_request":
    sys.exit(255)
done = subprocess.run(command, input=sys.stdin.buffer.read(), capture_output=True)
if mode == "drop_reply":
    sys.exit(255)
if mode == "half_reply":
    sys.stdout.buffer.write(done.stdout[: len(done.stdout) // 2])
    sys.exit(255)
sys.stdout.buffer.write(done.stdout)
sys.stderr.buffer.write(done.stderr)
sys.exit(done.returncode)
"""


class LocalPod:
    """One throwaway pod on this machine: ``drain`` runs the shim the way a monitor does."""

    def __init__(
        self, root: Path, ack_timeout_seconds: float = 0.0, max_redeliveries: int = 1
    ) -> None:
        self.root = root
        self.store = root / "store.json"
        self.store.write_text("{}")
        self.control = root / "cuts"
        self.control.write_text("")
        adapter = root / "adapter.py"
        adapter.write_text(_FAKE_ADAPTER)
        transport = root / "transport.py"
        transport.write_text(_CUT_TRANSPORT)
        # The client and the pod's delivery each read the settings file lying beside them, as when rendered.
        self.client = root / "concord"
        self.client.write_text(client_launcher(sys.executable))
        delivery = root / "delivery.py"
        shutil.copyfile(DELIVERY, delivery)
        self.delivery_settings = root / "delivery.json"
        self.delivery_settings.write_text(
            json.dumps(
                {
                    "adapter": [sys.executable, str(adapter)],
                    "journal": str(root / "journal.db"),
                    "lock_wait_seconds": 30,
                    "ack_timeout_seconds": ack_timeout_seconds,
                    "max_redeliveries": max_redeliveries,
                }
            )
        )
        self.config = root / "shim_config.json"
        self.config.write_text(
            json.dumps(
                {
                    "transport_argv": [
                        sys.executable,
                        str(transport),
                        str(self.control),
                        "--",
                    ],
                    "remote_env": {"FAKE_STORE": str(self.store)},
                    "session_env": "CLAUDE_CODE_SESSION_ID",
                    "agent_env": "CONCORD_AGENT_ID",
                    "entrypoint_env": "CLAUDE_CODE_ENTRYPOINT",
                    "remote_python": sys.executable,
                    "remote_delivery": str(delivery),
                    "remote_concord": [sys.executable, "-c", "pass"],
                    "remote_concord_mcp": [sys.executable, "-c", "pass"],
                    "forward_env": ["CONCORD_AGENT_ID"],
                    "passthrough_commands": [
                        "work",
                        "messages",
                        "inbox register",
                        "inbox observe",
                    ],
                    "call_timeout_seconds": 30,
                    "poll_seconds": 0.1,
                    "reconnect_retry_seconds": 0.1,
                    "reconnect_deadline_seconds": 20,
                    "keepalive_seconds": 0.5,
                    "keepalive_timeout_seconds": 1,
                    "replay_tools": ["inspect_work"],
                    "max_redeliveries": max_redeliveries,
                    "state_dir": str(root / "state"),
                }
            )
        )

    def send(self, message_id: str, content: str, to: str = "b") -> None:
        data = json.loads(self.store.read_text())
        data[message_id] = {"status": "sent", "content": content, "to": to}
        self.store.write_text(json.dumps(data))

    def status(self, message_id: str) -> str:
        return str(json.loads(self.store.read_text())[message_id]["status"])

    def cut(self, op: str, how: str) -> None:
        self.control.write_text(self.control.read_text() + f"{op} {how}\n")

    def env(self, who: str = "b") -> dict[str, str]:
        return {
            **os.environ,
            "CONCORD_AGENT_ID": f"claude-code:{who}",
            "CLAUDE_CODE_SESSION_ID": f"session-{who}",
        }

    def shim(self, *args: str, who: str = "b") -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(self.client), *args],
            capture_output=True,
            text=True,
            env=self.env(who),
            timeout=60,
            check=False,
        )

    def drain(self, who: str = "b") -> str:
        done = self.shim("inbox", "drain", "--format", "monitor", who=who)
        assert done.returncode == 0, done.stderr
        return done.stdout
