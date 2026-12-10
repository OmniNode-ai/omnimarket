# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The slow fake model server of the local re-check tests prints nothing when its client left.

A request the client gave up on (the 3 second limit, C4 of the re-check tests) is
still answered by its handler thread once the delay ends. The write to the closed
socket raised ``BrokenPipeError``, and the server's default error hook printed that
traceback to ``sys.stderr`` from the handler thread. When it landed during a later
test's ``CliRunner`` call, the traceback joined that call's output and its
``json.loads`` of the output failed (tests/unit/cli/test_omn23167_models_list_ladder.py,
CI shard 11 of 20, 2026-12-08).
"""

from __future__ import annotations

import http.client
import time

import pytest

from tests.unit.cli.test_local_recheck_omn26620 import _Server, fake

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]

__all__ = ["fake"]


def test_a_client_that_left_before_the_slow_answer_leaves_no_stderr(
    fake: _Server, capfd: pytest.CaptureFixture[str]
) -> None:
    fake.delay = 0.4
    host, port = fake.http.server_address[0], fake.http.server_address[1]
    connection = http.client.HTTPConnection(str(host), port, timeout=0.05)
    connection.request("GET", "/slow")
    with pytest.raises(TimeoutError):
        connection.getresponse()
    connection.close()

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and not fake.asked:
        time.sleep(0.01)
    assert fake.asked == ["/slow"]
    time.sleep(fake.delay + 0.4)

    captured = capfd.readouterr()
    assert captured.err == ""
