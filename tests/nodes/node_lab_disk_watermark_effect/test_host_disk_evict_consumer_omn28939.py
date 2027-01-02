# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host's consumer of the evict command: each command is carried out and answered on a terminal topic (OMN-28939).

Commands and answers cross the in-memory bus. Folders and git repositories are real, under ``tmp_path``; the ledger is
faked and the process list is the host's own.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.delegated_test_loop.lab_run_bus import envelope_bytes_for
from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus
from omnimarket.models.model_host_disk_decision import (
    EnumHostDiskReason,
    ModelHostDiskCommand,
    ModelHostDiskEvictTarget,
)
from omnimarket.models.model_host_disk_orchestrator import ModelHostDiskEvictRequested
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_host_disk_evict import (
    HandlerHostDiskEvict,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_host_disk_evict_command import (
    HandlerHostDiskEvictCommand,
    HostDiskFolderChecksContainer,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_lab_disk_watermark import (
    HandlerLabDiskWatermark,
    host_row,
    load_overlay,
)
from omnimarket.protocols.protocol_ledger_rows_reader import LedgerReadError
from omnimarket.topic_namespace import apply_topic_namespace

HOST = "pool-a"
SIZE = 4096
TOPICS = HandlerHostDiskEvictCommand.topics()


class _Rows:
    """A ledger with no open claim; ``unread`` makes every read fail, ``broken`` makes it crash."""

    def __init__(self, *, unread: bool = False, broken: bool = False) -> None:
        self.unread = unread
        self.broken = broken

    def open_claims(self, *, reader: str, window_hours: int) -> tuple[str, ...]:
        if self.broken:
            raise RuntimeError("reader broke")
        if self.unread:
            raise LedgerReadError("unread")
        return ("open-claims since=x claims=0 open=0",)

    def rows(
        self, *, reader: str, window_hours: int, **filters: Any
    ) -> tuple[str, ...]:
        return ()


def _overlay(tmp_path: Path, runs: Path, evict: dict[str, object] | None) -> str:
    document = {
        "hosts": [
            {
                "name": HOST,
                "scheduler": "systemd-user",
                "reading_file": str(tmp_path / "reading.json"),
                "admission_floor_gb": 5,
                "volumes": [
                    {"path": str(tmp_path), "warn_percent": 80, "page_percent": 90}
                ],
                "class_roots": [{"name": "lab_run", "path": str(runs)}],
                **({} if evict is None else {"evict": evict}),
            }
        ],
        "reading": {
            "tolerance_percent": 2,
            "bus_lane": "dev",
            "read_topic": "onex.evt.omnimarket.host-disk-read.v1",
            "failed_topic": "onex.evt.omnimarket.host-disk-read-failed.v1",
            "max_groups_per_class": 10,
            "interval_seconds": 900,
            "job_reading": {
                "classes": ["lab_run"],
                "job_name_patterns": [r"rlane-(?P<job>.+)-[0-9a-f]{6}(?:\.ctx)?"],
                "ledger_reader": "host-retention",
                "ledger_window_hours": 720,
                "folder_scan_seconds": 60,
                "total_scan_seconds": 200,
                "git_timeout_seconds": 30,
            },
        },
    }
    path = tmp_path / "overlay.yaml"
    path.write_text(yaml.safe_dump(document))
    return str(path)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.hooksPath=/dev/null",
            *args,
        ],
        env=scrub_git_location_env(),
        check=True,
        capture_output=True,
    )


def _finished_folder(runs: Path, name: str) -> Path:
    """An empty run folder: nothing of anyone's own in it."""
    folder = runs / name
    (folder / "empty").mkdir(parents=True)
    return folder


def _unpushed_folder(runs: Path, name: str) -> Path:
    folder = runs / name
    folder.mkdir(parents=True)
    _git(folder, "init", "--quiet")
    (folder / "work.txt").write_text("only copy\n")
    _git(folder, "add", "work.txt")
    _git(folder, "commit", "--quiet", "-m", "work")
    return folder


def _command(
    *names: str, host: str = HOST, practice: bool = False
) -> ModelHostDiskEvictRequested:
    now = datetime.now(UTC)
    return ModelHostDiskEvictRequested(
        run_id="run-1",
        idempotency_key=f"key-{uuid.uuid4().hex}",
        practice_mode=practice,
        deadline_at=now + timedelta(minutes=5),
        command=ModelHostDiskCommand(
            host_name=host,
            class_name="lab_run",
            reason=EnumHostDiskReason.OWNER_ENDED,
            targets=tuple(
                ModelHostDiskEvictTarget(
                    package=name,
                    revision="",
                    bytes=SIZE,
                    reason=EnumHostDiskReason.OWNER_ENDED,
                )
                for name in names
            ),
            reading_read_at=now,
            idempotency_key="decision-1",
        ),
    )


def _records(tmp_path: Path) -> list[dict[str, Any]]:
    path = tmp_path / "records.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


def _send(
    tmp_path: Path,
    payloads: Sequence[dict[str, object]],
    *,
    rows: _Rows | None = None,
    practice: bool | None = False,
    records: Path | None = None,
) -> list[tuple[str, dict[str, Any]]]:
    """Put each payload on the command topic and return every (terminal, payload) the host answered with."""
    ledger = rows if rows is not None else _Rows()
    checks = HandlerLabDiskWatermark(environ={}, ledger_rows_from=lambda _env: ledger)
    evict: dict[str, object] | None = None
    if practice is not None:
        records_file = records or tmp_path / "records.jsonl"
        evict = {"records_file": str(records_file), "practice": practice}
    handler = HandlerHostDiskEvictCommand(
        host_name=HOST,
        evict=HandlerHostDiskEvict(cast("Any", HostDiskFolderChecksContainer(checks))),
        overlay_of=load_overlay,
        row_of=host_row,
        overlay_file=_overlay(tmp_path, tmp_path / "runs", evict),
    )

    async def run() -> list[tuple[str, dict[str, Any]]]:
        answers: list[tuple[str, dict[str, Any]]] = []
        async with open_lane_bus(
            bus="inmemory", lane=None, kafka_bootstrap=None, root=None
        ) as bus:
            for terminal, topic in (
                ("completed", TOPICS.completed),
                ("failed", TOPICS.failed),
            ):

                async def keep(message: Any, terminal: str = terminal) -> None:
                    answers.append((terminal, json.loads(message.value)["payload"]))

                await bus.subscribe(
                    apply_topic_namespace(topic),
                    on_message=keep,
                    group_id=f"test-{terminal}",
                )
            stopped = asyncio.Event()
            server = asyncio.create_task(handler.serve(bus, stopped))
            await asyncio.sleep(0.05)
            for payload in payloads:
                await bus.publish(
                    apply_topic_namespace(TOPICS.command),
                    b"k",
                    envelope_bytes_for(TOPICS.command, payload, uuid.uuid4()),
                )
            await asyncio.sleep(0.05)
            stopped.set()
            await server
        return answers

    return asyncio.run(run())


def _payload(command: ModelHostDiskEvictRequested) -> dict[str, object]:
    return command.model_dump(mode="json")


@pytest.mark.unit
def test_a_command_removes_the_folder_and_answers_completed_with_bytes(
    tmp_path: Path,
) -> None:
    folder = _finished_folder(tmp_path / "runs", "rlane-done-aaaaaa")
    command = _command(folder.name)

    [(terminal, answer)] = _send(tmp_path, [_payload(command)])

    assert terminal == "completed"
    assert answer["idempotency_key"] == command.idempotency_key
    assert (answer["evicted_count"], answer["bytes_freed"]) == (1, SIZE)
    assert not folder.exists()
    [record] = _records(tmp_path)
    assert (record["host_name"], record["class_name"], record["path"]) == (
        HOST,
        "lab_run",
        str(folder),
    )
    assert (record["bytes"], record["owner"], record["practice_mode"]) == (
        SIZE,
        "done",
        False,
    )
    assert all(record[key] for key in ("drive", "reason", "recorded_at"))
    assert record["run_id"] == "run-1"


@pytest.mark.unit
def test_a_folder_whose_record_cannot_be_written_is_kept(tmp_path: Path) -> None:
    folder = _finished_folder(tmp_path / "runs", "rlane-done-aaaaaa")
    records = tmp_path / "a-folder-not-a-file"
    records.mkdir()

    [(terminal, answer)] = _send(
        tmp_path, [_payload(_command(folder.name))], records=records
    )

    assert terminal == "failed"
    assert "kept, not recorded" in answer["detail"]
    assert folder.is_dir()


@pytest.mark.unit
def test_unpushed_work_keeps_its_folder_and_is_not_counted(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    done = _finished_folder(runs, "rlane-done-aaaaaa")
    work = _unpushed_folder(runs, "rlane-work-bbbbbb")

    [(terminal, answer)] = _send(tmp_path, [_payload(_command(done.name, work.name))])

    assert terminal == "completed"
    assert (answer["evicted_count"], answer["bytes_freed"]) == (1, SIZE)
    assert "rlane-work-bbbbbb: kept, own work" in answer["detail"]
    assert (work / "work.txt").read_text() == "only copy\n"
    assert not done.exists()


@pytest.mark.unit
@pytest.mark.parametrize("practice", [True, None])
def test_a_host_on_practice_removes_nothing_whatever_the_command_says(
    tmp_path: Path, practice: bool | None
) -> None:
    folder = _finished_folder(tmp_path / "runs", "rlane-done-aaaaaa")

    [(terminal, answer)] = _send(
        tmp_path, [_payload(_command(folder.name))], practice=practice
    )

    assert terminal == "completed"
    assert answer["practice_mode"] is True
    assert (answer["evicted_count"], answer["bytes_freed"]) == (1, 0)
    assert folder.is_dir()
    # A declared records file holds the would-removal; a host with no evict block writes none.
    said = [record["practice_mode"] for record in _records(tmp_path)]
    assert said == ([] if practice is None else [True])


@pytest.mark.unit
@pytest.mark.parametrize(
    ("rows", "reason", "said"),
    [
        (_Rows(unread=True), "refused", "the ledger could not be read"),
        (_Rows(broken=True), "effect_error", "RuntimeError"),
    ],
)
def test_a_command_that_cannot_be_carried_out_answers_failed(
    tmp_path: Path, rows: _Rows, reason: str, said: str
) -> None:
    folder = _finished_folder(tmp_path / "runs", "rlane-done-aaaaaa")
    command = _command(folder.name)

    [(terminal, answer)] = _send(tmp_path, [_payload(command)], rows=rows)

    assert terminal == "failed"
    assert answer["idempotency_key"] == command.idempotency_key
    assert answer["reason"] == reason
    assert said in answer["detail"]
    assert folder.is_dir()


@pytest.mark.unit
def test_a_command_that_does_not_parse_still_answers_failed(tmp_path: Path) -> None:
    payload = _payload(_command("rlane-done-aaaaaa"))
    payload["deadline_at"] = "not a time"

    [(terminal, answer)] = _send(tmp_path, [payload])

    assert terminal == "failed"
    assert answer["idempotency_key"] == payload["idempotency_key"]
    assert answer["reason"] == "refused"


@pytest.mark.unit
def test_another_hosts_command_gets_no_answer_from_this_host(tmp_path: Path) -> None:
    folder = _finished_folder(tmp_path / "runs", "rlane-done-aaaaaa")

    answers = _send(tmp_path, [_payload(_command(folder.name, host="pool-b"))])

    assert answers == []
    assert folder.is_dir()


@pytest.mark.unit
def test_the_serve_process_takes_the_row_that_is_its_machine(tmp_path: Path) -> None:
    overlay = load_overlay(_overlay(tmp_path, tmp_path / "runs", None))

    assert HandlerHostDiskEvictCommand.own_row_name(overlay, HOST) == HOST
    with pytest.raises(ValueError, match="0 host rows"):
        HandlerHostDiskEvictCommand.own_row_name(overlay, "another-machine")
    probe = HandlerHostDiskEvictCommand.main(
        ["--probe"],
        evict_of=HandlerHostDiskEvict,
        checks_of=HandlerLabDiskWatermark,
        overlay_of=load_overlay,
        row_of=host_row,
    )
    assert probe == 0


@pytest.mark.unit
def test_the_contract_declares_the_topics_the_orchestrator_uses() -> None:
    nodes = Path(__file__).resolve().parents[3] / "src" / "omnimarket" / "nodes"
    theirs = yaml.safe_load(
        (nodes / "node_host_disk_orchestrator" / "contract.yaml").read_text()
    )["event_bus"]

    assert TOPICS.command in theirs["publish_topics"]
    assert TOPICS.completed in theirs["subscribe_topics"]
    assert TOPICS.failed in theirs["subscribe_topics"]
