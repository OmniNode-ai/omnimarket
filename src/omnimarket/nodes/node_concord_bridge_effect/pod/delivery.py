#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pod's side of a confirmed delivery: ``offer`` shows a message, ``confirm`` marks it delivered.

A vendor drain marks a message delivered before its bytes leave the pod, so a cut connection loses it. Here ``offer``
only reads the waiting messages and renders them; the store is not told anything. ``confirm``, which the session's
machine calls after it has written the text to the session, is what claims them as delivered. An offer nobody confirms
is offered again after the confirmation time, a declared number of times, then held back: it stays ``sent`` in the
store, never ``delivered``, and the recipient can still read it from its inbox.

Standard library only: the file runs by path inside the pod. The vendor's own functions are reached through the adapter
command; the offers in flight are kept in a small database beside the store. Every setting comes from the
``delivery.json`` the node renders beside this file, and none has a value here.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any


class DeliveryError(RuntimeError):
    """The offer or the confirmation could not be made. Nothing was marked delivered by this call."""


def _setting(name: str) -> Any:
    settings = json.loads(
        Path(__file__).with_name("delivery.json").read_text(encoding="utf-8")
    )
    if name not in settings:
        raise DeliveryError(f"delivery.json holds no {name}")
    return settings[name]


def _adapter(op: str, request: dict[str, Any]) -> dict[str, Any]:
    command: list[str] = _setting("adapter")
    done = subprocess.run(
        [*command, op],
        input=json.dumps(request),
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        raise DeliveryError(f"vendor adapter {op} failed: {done.stderr.strip()[-400:]}")
    answer: dict[str, Any] = json.loads(done.stdout)
    return answer


def _journal() -> sqlite3.Connection:
    path = str(_setting("journal"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    journal = sqlite3.connect(
        path,
        timeout=float(_setting("lock_wait_seconds")),
        isolation_level=None,
    )
    journal.execute(
        "CREATE TABLE IF NOT EXISTS offers (message_id TEXT PRIMARY KEY,"
        " agent_id TEXT NOT NULL, offers INTEGER NOT NULL, leased_until REAL NOT NULL)"
    )
    return journal


def offer(request: dict[str, Any]) -> dict[str, Any]:
    ack_timeout = float(_setting("ack_timeout_seconds"))
    limit = 1 + int(_setting("max_redeliveries"))
    seen = set(request.get("seen") or [])
    journal = _journal()
    try:
        # The vendor's read runs with no lock held, so one session's drain never waits for another's. The write lock
        # covers the journal alone; a message another drain took meanwhile is left to it and the read is made again.
        while True:
            now = time.time()
            rows = journal.execute(
                "SELECT message_id, agent_id, offers, leased_until FROM offers"
            ).fetchall()
            excluded = {m for m, _, n, until in rows if until > now or n >= limit}
            peek = _adapter("peek", {**request, "exclude": sorted(excluded | seen)})
            ids = peek.get("ids") or []
            journal.execute("BEGIN IMMEDIATE")
            now = time.time()
            taken = journal.execute(
                "SELECT message_id FROM offers WHERE leased_until > ? OR offers >= ?",
                (now, limit),
            ).fetchall()
            if not {m for (m,) in taken} & set(ids):
                break
            journal.execute("ROLLBACK")
        claim = peek.get("claim")
        pending = set(peek.get("pending") or [])
        spent = {m for m, _, n, until in rows if n >= limit and until <= now}
        if claim:
            # A row is dropped once its message no longer waits: only this recipient's, and only one read before the
            # vendor was asked, since that answer says nothing about any other.
            for message_id, agent_id, _, _ in rows:
                if agent_id == claim["agent_id"] and message_id not in pending:
                    journal.execute(
                        "DELETE FROM offers WHERE message_id = ?", (message_id,)
                    )
            for message_id in ids:
                journal.execute(
                    "INSERT INTO offers VALUES (?, ?, 1, ?) ON CONFLICT(message_id)"
                    " DO UPDATE SET offers = offers + 1, leased_until = excluded.leased_until",
                    (message_id, claim["agent_id"], now + ack_timeout),
                )
        journal.execute("COMMIT")
    finally:
        journal.close()
    return {
        "claim": claim,
        "ids": ids,
        "stdout": peek.get("stdout") or "",
        "dormant": bool(peek.get("dormant")),
        "held_back": len(spent & pending),
    }


def confirm(request: dict[str, Any]) -> dict[str, Any]:
    claimed = _adapter("claim", request)
    journal = _journal()
    try:
        for message_id in request.get("ids") or []:
            journal.execute("DELETE FROM offers WHERE message_id = ?", (message_id,))
    finally:
        journal.close()
    return {"claimed": claimed.get("claimed") or []}


def main(argv: list[str]) -> int:
    operations = {"offer": offer, "confirm": confirm}
    if len(argv) != 1 or argv[0] not in operations:
        sys.stderr.write("usage: delivery.py offer|confirm\n")
        return 64
    try:
        answer = operations[argv[0]](json.load(sys.stdin))
    except (DeliveryError, OSError, ValueError, sqlite3.Error) as exc:
        sys.stderr.write(f"concord bridge {argv[0]}: {exc}\n")
        return 1
    sys.stdout.write(json.dumps({"ok": True, **answer}) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
