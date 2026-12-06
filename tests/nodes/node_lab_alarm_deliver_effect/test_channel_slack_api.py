# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab alarm channel returns the Slack timestamp, not the library's silent exit 0 (OMN-19998).

Recorded on h053, 2026-12-01: ``LAB-ALARM-DIGEST failure=2026-11-30: digest channel: alert_channel_alarm returned 0 but
printed no Slack message timestamp``. The library's ``alert_channel_alarm`` returns 0 on a delivered post and prints
nothing, so the library sender scored every delivered alarm failed. Golden: the Slack API path returns the ``ts`` the API
answers with. Failing controls: a library that exits 0 and prints nothing is still scored failed; an ``ok: false`` answer
and unresolved credentials are failed receipts with no secret in the reason.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import pytest

from omnimarket.nodes.node_automation_liveness_watchdog_effect.handlers.alert_channel_sender import (
    EXIT_ZERO_REF,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.runtime_adapters import (
    ChannelFromLibrary,
    ChannelFromSlackApi,
)

pytestmark = pytest.mark.unit

_TOKEN = "xoxb-test-token-not-real"


def _http(answer: dict[str, object], seen: list[bytes]):
    def call(
        url: str, body: bytes, headers: Mapping[str, str], timeout_s: int
    ) -> tuple[int, bytes]:
        seen.append(body)
        return 200, json.dumps(answer).encode()

    return call


def _env(tmp_path: Path, *, with_keys: bool = True) -> dict[str, str]:
    env_file = tmp_path / "operator.env"
    env_file.write_text(
        f"SLACK_BOT_TOKEN={_TOKEN}\nSLACK_CHANNEL_ID=C0TEST\n" if with_keys else "",
        encoding="utf-8",
    )
    return {"OMNIBASE_OPERATOR_ENV_FILE": str(env_file), "HOME": str(tmp_path)}


def test_a_delivered_post_returns_the_slack_timestamp(tmp_path: Path) -> None:
    seen: list[bytes] = []
    channel = ChannelFromSlackApi(
        5,
        environ=_env(tmp_path),
        http=_http({"ok": True, "ts": "1764629400.000100"}, seen),
    )
    receipt = channel.send(category="lab-alarm", text="digest")
    assert receipt.delivered is True
    assert receipt.message_ref == "1764629400.000100"
    assert json.loads(seen[0]) == {"channel": "C0TEST", "text": "digest"}


def test_a_library_that_exits_zero_and_prints_nothing_carries_no_slack_timestamp(
    tmp_path: Path,
) -> None:
    library = tmp_path / "alert-channel.sh"
    library.write_text("alert_channel_alarm() { return 0; }\n", encoding="utf-8")
    receipt = ChannelFromLibrary(library, 5).send(category="lab-alarm", text="x")
    assert receipt.delivered is True
    assert receipt.message_ref == EXIT_ZERO_REF


def test_a_refused_post_is_a_failed_receipt(tmp_path: Path) -> None:
    channel = ChannelFromSlackApi(
        5,
        environ=_env(tmp_path),
        http=_http({"ok": False, "error": "channel_not_found"}, []),
    )
    receipt = channel.send(category="lab-alarm", text="x")
    assert receipt.delivered is False
    assert "channel_not_found" in (receipt.failure or "")


def test_unresolved_credentials_are_a_failed_receipt_without_a_secret(
    tmp_path: Path,
) -> None:
    channel = ChannelFromSlackApi(
        5,
        environ=_env(tmp_path, with_keys=False),
        http=_http({"ok": True, "ts": "1.000"}, []),
    )
    receipt = channel.send(category="lab-alarm", text="x")
    assert receipt.delivered is False
    assert "not resolvable" in (receipt.failure or "")
    assert _TOKEN not in (receipt.failure or "")
