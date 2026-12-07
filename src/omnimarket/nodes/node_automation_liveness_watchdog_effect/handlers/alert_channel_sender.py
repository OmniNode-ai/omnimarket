# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The alarm sender over the alert-channel library's ``alert_channel_alarm``.

The library's own contract is "returns 0 delivered / 1 not delivered": it
returns 0 only after Slack answered HTTP 200 with ``"ok":true`` and it prints
nothing on success. So exit 0 is a delivery, and a Slack message timestamp on
the last stdout line, when a library prints one, becomes the receipt's
``message_ref``; a zero exit with no timestamp carries ``EXIT_ZERO_REF``.
Everything else is a delivery failure: a non-zero exit (credentials unresolved,
dead channel), the exit 2 of ``alert_channel_send`` without credentials, a
missing library, a timeout. Reading a silent exit 0 as a failure marked every
delivered post ``channel=failed`` and re-posted it. Credentials are resolved by
the library itself; this module never reads or prints them.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from uuid import UUID

from omnimarket.handlers.node_timeouts_reader import load_node_timeouts
from omnimarket.models.alarm_send_receipt import ModelAlarmSendReceipt

_SLACK_TS = re.compile(r"^\d{9,}\.\d{3,}$")
_STDERR_TAIL = 200
EXIT_ZERO_REF = "alert_channel_alarm:exit0"


def _failed(reason: str) -> ModelAlarmSendReceipt:
    return ModelAlarmSendReceipt(delivered=False, failure=reason)


class AlertChannelAlarmSender:
    def __init__(self, library: Path, *, timeout_seconds: float | None = None) -> None:
        self._library = library
        self._timeout = (
            timeout_seconds
            if timeout_seconds is not None
            else load_node_timeouts("node_automation_liveness_watchdog_effect").get(
                "alert_command_timeout_seconds"
            )
        )

    def send(
        self, *, episode_id: UUID, category: str, text: str
    ) -> ModelAlarmSendReceipt:
        if not self._library.is_file():
            return _failed(f"alert-channel library not found: {self._library}")
        try:
            proc = subprocess.run(
                [
                    "bash",
                    "-c",
                    'source "$1" && alert_channel_alarm "$2" "$3"',
                    "alert-channel",
                    str(self._library),
                    category,
                    text,
                ],
                capture_output=True,
                text=True,
                timeout=self._timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return _failed(f"alert_channel_alarm timed out after {self._timeout:g}s")
        except OSError as exc:
            return _failed(f"alert_channel_alarm could not start: {exc}")
        if proc.returncode != 0:
            tail = proc.stderr.strip()[-_STDERR_TAIL:]
            return _failed(
                f"alert_channel_alarm returned {proc.returncode}: {tail}".rstrip(": ")
            )
        lines = proc.stdout.strip().splitlines()
        stamp = lines[-1].strip() if lines else ""
        ref = stamp if _SLACK_TS.match(stamp) else EXIT_ZERO_REF
        return ModelAlarmSendReceipt(delivered=True, message_ref=ref)


__all__ = ["EXIT_ZERO_REF", "AlertChannelAlarmSender"]
