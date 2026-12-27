# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A message counts as delivered only once the session's machine confirms it; an unconfirmed one comes again, once."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from tests.unit.nodes.node_concord_bridge_effect.support import LocalPod

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("how", ["drop_request", "drop_reply", "half_reply"])
def test_a_cut_during_delivery_leaves_the_message_undelivered_and_it_comes_again(
    tmp_path: Path, how: str
) -> None:
    pod = LocalPod(tmp_path)
    pod.send("m1", "hello")
    pod.cut("offer", how)

    assert pod.drain() == ""
    assert pod.status("m1") == "sent"

    assert "hello" in pod.drain()
    assert pod.status("m1") == "delivered"
    assert pod.drain() == ""


def test_an_unconfirmed_message_is_delivered_again_only_once(tmp_path: Path) -> None:
    pod = LocalPod(tmp_path)
    pod.send("m1", "hello")
    pod.cut("offer", "drop_reply")
    pod.cut("offer", "drop_reply")

    assert pod.drain() == ""
    assert pod.drain() == ""
    assert pod.drain() == ""
    assert pod.status("m1") == "sent", (
        "a message nobody saw must never read as delivered"
    )


def test_a_lost_confirmation_is_sent_again_without_showing_the_message_twice(
    tmp_path: Path,
) -> None:
    pod = LocalPod(tmp_path)
    pod.send("m1", "hello")
    pod.cut("confirm", "drop_request")

    assert "hello" in pod.drain()
    assert pod.status("m1") == "sent"

    assert pod.drain() == ""
    assert pod.status("m1") == "delivered"


def test_a_second_drain_inside_the_confirmation_time_does_not_take_the_same_message(
    tmp_path: Path,
) -> None:
    pod = LocalPod(tmp_path, ack_timeout_seconds=60)
    pod.send("m1", "hello")
    pod.cut("offer", "drop_reply")

    assert pod.drain() == ""
    assert pod.drain() == ""
    pod.send("m2", "later")
    out = pod.drain()
    assert "later" in out
    assert "hello" not in out


def test_another_recipients_drain_does_not_give_a_message_a_third_try(
    tmp_path: Path,
) -> None:
    pod = LocalPod(tmp_path)
    pod.send("m1", "hello")
    pod.cut("offer", "drop_reply")
    assert pod.drain() == ""
    assert pod.drain(who="a") == ""
    pod.cut("offer", "drop_reply")
    assert pod.drain() == ""
    assert pod.drain(who="a") == ""

    assert pod.drain() == "", "offered twice already: it is held back, not offered anew"
    assert pod.status("m1") == "sent"


def test_two_recipients_are_offered_to_at_the_same_time(tmp_path: Path) -> None:
    meet = tmp_path / "meet"
    meet.mkdir()
    pod = LocalPod(tmp_path)
    config = json.loads(pod.config.read_text())
    config["remote_env"]["FAKE_MEET"] = str(meet)
    pod.config.write_text(json.dumps(config))
    pod.send("m1", "for b")
    pod.send("m2", "for a", to="a")

    with ThreadPoolExecutor(max_workers=2) as pool:
        for_a, for_b = pool.map(pod.drain, ("a", "b"))

    assert "for a" in for_a
    assert "for b" in for_b


def test_a_command_that_would_deliver_without_confirmation_is_refused(
    tmp_path: Path,
) -> None:
    pod = LocalPod(tmp_path)
    done = pod.shim("hook", "antigravity")
    assert done.returncode != 0
    assert "not carried" in done.stderr


def test_the_monitor_start_check_passes_while_the_pod_is_away(tmp_path: Path) -> None:
    pod = LocalPod(tmp_path)
    pod.cut("offer", "drop_request")
    assert pod.shim("inbox", "status").returncode == 0
    assert pod.shim("inbox", "status", "--cloud").returncode == 1
