# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The alarm for a volume past its page mark leaves before the class scan (OMN-28167).

The class scan can outlive the unit's limit, so the alarm row, channel post and early
``ModelHostDiskRead`` must be published before it runs, with ``io_priority`` steering
I/O to sends first, then to the scan, then back to sends.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.alarm_send_receipt import ModelAlarmSendReceipt
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_lab_disk_watermark import (
    HandlerLabDiskWatermark,
    Usage,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.host_disk_classes import (
    HostDiskClassReader,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.host_disk_ports import (
    InMemoryHostDiskPublisher,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelLabDiskWatermarkRequest,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import ModelAppendOutcome
from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    ProcessReferences,
)

from .host_disk_inputs import (
    GIB,
    NOW,
    READ_TOPIC,
    make_host,
    overlay_document,
    write_overlay,
)

pytestmark = pytest.mark.unit


class _Stopped(BaseException):
    """The unit manager ending the process: no handler in the run may catch it."""


class _LoggingReader(HostDiskClassReader):
    def __init__(self, log: list[str]) -> None:
        self.log = log

    def read_classes(self, *args: Any, **kwargs: Any) -> Any:
        self.log.append("scan")
        raise _Stopped


class _LoggingAppender:
    def __init__(self, log: list[str]) -> None:
        self.log = log
        self.rows: list[str] = []

    def append(self, rows: str, request_id: str) -> ModelAppendOutcome:
        self.log.append("row")
        self.rows.append(rows)
        return ModelAppendOutcome(status="accepted", message=request_id)


class _LoggingChannel:
    def __init__(self, log: list[str]) -> None:
        self.log = log
        self.posts: list[str] = []

    def send(self, *, category: str, text: str) -> ModelAlarmSendReceipt:
        self.log.append("post")
        self.posts.append(text)
        return ModelAlarmSendReceipt(delivered=True, message_ref=str(len(self.posts)))


class _LoggingPublisher(InMemoryHostDiskPublisher):
    def __init__(self, log: list[str] | None = None) -> None:
        super().__init__()
        self.log = log

    def publish(self, topic: str, event: Any) -> None:
        if self.log is not None:
            self.log.append("event")
        super().publish(topic, event)


class _Host:
    """One pool host with one 100 GiB volume and a page mark of 90 percent."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.paths = make_host(tmp_path)
        self.overlay = write_overlay(
            tmp_path, overlay_document(self.paths, docker=False)
        )
        self.dead: tuple[tuple[str, tuple[str, ...]], ...] = ()

    def tick(
        self,
        *,
        at: datetime = NOW,
        used: int = 95,
        log: list[str] | None = None,
        priorities: list[str] | None = None,
        cut: bool = False,
    ) -> Any:
        if cut:
            assert log is not None
            reader: Any = _LoggingReader(log)
            appender: Any = _LoggingAppender(log)
            channel: Any = _LoggingChannel(log)
            publisher: Any = _LoggingPublisher(log)
        else:
            reader = HostDiskClassReader(
                now=at.timestamp,
                process_references=lambda: ProcessReferences(
                    directories=[], blobs=[], commands=[]
                ),
            )
            appender = (
                _LoggingAppender(log) if log is not None else _LoggingAppender([])
            )
            channel = _LoggingChannel(log) if log is not None else _LoggingChannel([])
            publisher = _LoggingPublisher(log)

        def record(mode: str) -> None:
            if priorities is not None:
                priorities.append(mode)
            elif log is not None:
                log.append(f"io:{mode}")

        self.published = publisher.published
        run = HandlerLabDiskWatermark(
            usage=lambda _path: Usage(100 * GIB, used * GIB, (100 - used) * GIB),
            now=lambda: at,
            home=self.tmp_path,
            classes=reader,
            publisher=publisher,
            inode_appender=appender,
            cleanup_units=lambda: self.dead,
            open_channel=lambda _timeout: channel,
            io_priority=record,
        )
        return (
            run.handle(
                ModelLabDiskWatermarkRequest(
                    host_name="pool-a", overlay_file=str(self.overlay)
                )
            ),
            publisher,
            appender,
            channel,
        )


def test_alarm_leaves_before_class_scan_that_outlives_the_limit(
    tmp_path: Path,
) -> None:
    host = _Host(tmp_path)
    log: list[str] = []

    with pytest.raises(_Stopped):
        host.tick(used=95, log=log, cut=True)

    assert log == ["io:send", "row", "post", "event", "io:scan", "scan", "io:send"]
    ((topic, event),) = host.published
    assert topic == READ_TOPIC
    assert event.classes == ()
    assert [volume.used_bytes for volume in event.volumes] == [95 * GIB]


def test_alarm_leaves_before_class_scan_and_the_full_event_follows(
    tmp_path: Path,
) -> None:
    host = _Host(tmp_path)
    priorities: list[str] = []

    _result, publisher, _appender, _channel = host.tick(used=95, priorities=priorities)

    assert priorities == ["send", "scan", "send"]
    assert [topic for topic, _event in publisher.published] == [READ_TOPIC, READ_TOPIC]
    first, second = (event for _topic, event in publisher.published)
    assert first.classes == ()
    assert second.classes != ()


def test_alarm_leaves_before_class_scan_only_for_a_paged_volume(
    tmp_path: Path,
) -> None:
    host = _Host(tmp_path)

    _result, publisher, appender, _channel = host.tick(used=50)

    assert len(publisher.published) == 1
    topic, event = publisher.published[0]
    assert topic == READ_TOPIC
    assert event.classes != ()
    assert appender.rows == []
