# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Invented jobs through the real queue-place step and runner_placer, with a counting stand-in for the process."""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import shutil
import sys
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar

import pytest

from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_start_look import (
    HandlerStartLook,
)

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
ON: dict[str, object] = {
    "enabled": True,
    "max_text_bytes": 100_000,
    "max_look_milliseconds": 60_000,
    "max_rows_file_bytes": 10_000_000,
}
BOUNDS = lane_queue.ModelLaneQueueBounds(
    max_parallel=1,
    max_attempts=3,
    shortfall_percent=25,
    settle_seconds=900,
    claim_grace_seconds=900,
    claim_lookback_seconds=10800,
    max_restarts=1,
    max_stop_answers_in_a_row=3,
    pool_host="lab",
)
#: Exit codes of the stand-in, by lane: placed, no host, a refusal.
CODES = {"q-a": 0, "q-b": 75, "q-c": 70}
BRIEFS = {
    "q-a": "Lane kind: ticket\nproves: AC1\ninvented work one",
    "q-b": "Lane kind: ticket\nproves: AC1, AC2\ninvented work two",
    "q-c": "Lane kind: ticket\nproves: AC3\ninvented work three",
}


def line(lane: str, brief: str, ticket: str, pr: str = "-") -> str:
    quoted = "".join(f"> - [ ] AC{n}: invented -- falsifier: `t`\n" for n in (1, 2, 3))
    brief = f"## Task\nfix a\nticket-criteria: {ticket}\n{quoted}{brief}"
    return lane_queue.ModelLaneQueueLine(
        lane=lane, ticket=ticket, repo="omnimarket", host="lab", pr=pr, brief=brief
    ).raw


class Pass:
    """One queue-place step over invented lines, everything outside it stood in for."""

    #: The last pass made on each folder: its looks are ended before the folder is used again.
    _last_on: ClassVar[dict[Path, Pass]] = {}

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        root: Path,
        *,
        setting: dict[str, object] | None = ON,
        briefs: dict[str, str] | None = None,
        prs: dict[str, str] | None = None,
    ) -> None:
        # The step never waits for its looks, so one may still be writing its row under this folder.
        if (earlier := Pass._last_on.pop(root, None)) is not None:
            earlier.join()
            assert not earlier.looking(), f"an earlier pass still looks in {root}"
        shutil.rmtree(root, ignore_errors=True)
        root.mkdir(parents=True)
        self.root = root
        self.monkeypatch = monkeypatch
        self.sends: list[dict[str, Any]] = []
        self.rows: list[str] = []
        self.looks: list[Any] = []
        briefs = briefs or BRIEFS
        self.queue = HandlerFloorFillWorkQueue(
            store=InMemoryFloorStateStore(), now=lambda: NOW, lease_ttl_seconds=600
        )
        self.queue.enqueue_documents(
            {
                lane: line(lane, brief, f"OMN-{index}", (prs or {}).get(lane, "-"))
                for index, (lane, brief) in enumerate(briefs.items(), start=1)
            }
        )
        store = InMemoryOverlayStore()
        monkeypatch.setattr(
            customer_path_settings, "declared_store_from_inputs", lambda *_: store
        )
        if setting is not None:
            asyncio.run(
                store.write_version(
                    {
                        "overlay_id": "lane_queue_start_look",
                        "document": setting,
                        "loaded_at": "2026-12-23T00:00:00+00:00",
                    }
                )
            )
        monkeypatch.setattr(
            fill,
            "placement_settings",
            lambda _queue: lane_queue.ModelLaneQueueSettings(
                max_running_lanes=9,
                runner="/invented/runner.py",
                place_flags=("--parent", "p"),
                secret_folder="/folder",
                secret_names=(),
            ),
        )
        monkeypatch.setattr(fill, "store_secrets", lambda *_: {})
        monkeypatch.setattr(
            fill,
            "ledger_appender",
            lambda *_: lambda row, _req: self.rows.extend(row.split("\n")) or "",
        )
        monkeypatch.setattr(
            fill, "start_until", lambda *_, **__: datetime.max.replace(tzinfo=UTC)
        )
        monkeypatch.setattr(fill, "already_met_reader", lambda *_: None)
        monkeypatch.setattr(fill, "empty_endings_reader", lambda *_: None)
        monkeypatch.setattr(fill, "resend_reader", lambda *_: None)
        monkeypatch.setattr(
            fill, "with_store_limits", lambda *_: {"bounds": BOUNDS.model_dump()}
        )
        built = fill.start_look

        def keep(*args: Any) -> Any:
            look = built(*args)
            self.looks.append(look)
            return look

        monkeypatch.setattr(fill, "start_look", keep)
        monkeypatch.setattr(fill.subprocess, "Popen", self._popen)
        self.config = fill.load_queue_config(str(root))
        plan = fill.plan_lines(
            self.queue,
            placer="run-1",
            room=len(briefs),
            claimed=(),
            now=NOW,
            bounds=BOUNDS,
        )
        assert plan.take == tuple(briefs), plan.model_dump_json()
        self.plan = plan.model_dump_json()
        Pass._last_on[root] = self

    def _popen(self, argv: list[str], **kwargs: Any) -> Any:
        lane = argv[argv.index("--lane") + 1]
        text = Path(self.config["task_dir"]) / f"task-{lane}.txt"
        send: dict[str, Any] = {
            "argv": list(argv),
            "env": dict(kwargs["env"]),
            "text": text.read_bytes(),
            "session": kwargs["start_new_session"],
        }
        self.sends.append(send)
        kwargs["stdout"].write(b"placed\n")

        class Child:
            def wait(self, timeout: int) -> int:
                send["limit"] = timeout
                return CODES.get(lane, 0)

        return Child()

    def place(self) -> dict[str, Any]:
        self.monkeypatch.setattr(sys, "stdin", io.StringIO(self.plan))
        args = argparse.Namespace(verb="queue-place", registry_root=str(self.root))
        environ = {"PATH": "/usr/bin", "INVENTED": "1"}
        return dict(
            json.loads(
                fill._answer(args, self.config, self.queue, environ, lambda: NOW)
            )
        )

    def seen(self) -> dict[str, Any]:
        """Everything a start is made of, and what the pass leaves behind."""
        answer = self.place()
        return {
            "sends": self.sends,
            "answer": answer,
            "queue": self.queue.rows(),
            "ledger": [row.split(" | ", 1)[-1] for row in self.rows],
        }

    def join(self, seconds: float = 20) -> None:
        for look in self.looks:
            for thread in getattr(look, "threads", ()):
                thread.join(seconds)

    def looking(self) -> bool:
        return any(
            thread.is_alive()
            for look in self.looks
            for thread in getattr(look, "threads", ())
        )

    def row_lines(self) -> list[str]:
        """The stored lines by lane: they land as the looks finish, not in the order of the starts."""
        self.join()
        path = Path(self.config["task_dir"]) / "start-look.jsonl"
        lines = path.read_text().splitlines() if path.is_file() else []
        return sorted(lines, key=lambda each: str(json.loads(each)["lane"]))


def place_with_a_look_that_never_returns(root: Path) -> None:
    """Run as its own process: place every job while each look hangs for good, then let the process end."""
    monkeypatch = pytest.MonkeyPatch()
    entered = threading.Semaphore(0)

    def hang(*_: object) -> None:
        entered.release()
        threading.Event().wait()

    monkeypatch.setattr(HandlerStartLook, "handle", hang)
    run = Pass(monkeypatch, root)
    run.place()
    for _ in run.sends:
        assert entered.acquire(timeout=30)
    print(
        json.dumps(
            [send["argv"][send["argv"].index("--lane") + 1] for send in run.sends]
        ),
        flush=True,
    )


if __name__ == "__main__":
    place_with_a_look_that_never_returns(Path(sys.argv[1]))
