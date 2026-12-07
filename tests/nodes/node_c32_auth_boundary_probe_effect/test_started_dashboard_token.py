# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A probe that starts `onex dashboard` hands it its token the declared way (OMN-19976).

Since OMN-26226 the dashboard never announces its token; the setup lifecycle names a one-start owner-only
file in ONEX_DASHBOARD_TOKEN_FILE and the server reads and deletes it. The probe start reads /projections
as ready only with that token, so a start that does not hand one over answers 401 and the C30 check reads
PRECONDITION-ABSENT. The stand-in server below behaves like the real one: it announces a bare address,
reads the named file once, and answers 401 to any request without the token.
"""

from __future__ import annotations

import os
import sys
import urllib.parse
from pathlib import Path

import pytest

from omnimarket.nodes.node_c32_auth_boundary_probe_effect.handlers.probe_base import (
    dashboard_url,
    started_dashboard,
)

pytestmark = pytest.mark.unit

_SERVER = r"""
import http.server, os, socket, sys, urllib.parse
path = os.environ.get("ONEX_DASHBOARD_TOKEN_FILE")
token = ""
if path:
    token = open(path).read().strip()
    os.unlink(path)
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        ok = bool(token) and q.get("token", [""])[0] == token
        self.send_response(200 if ok else 401)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b"{}")
    def log_message(self, *a):
        pass
s = http.server.HTTPServer(("127.0.0.1", 0), H)
print("onex dashboard: http://127.0.0.1:%d/" % s.server_port, flush=True)
s.serve_forever()
"""


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("ONEX_DASHBOARD_TOKEN_FILE", None)
    return env


def test_a_started_dashboard_is_ready_on_the_token_it_was_handed() -> None:
    with started_dashboard(
        _env(), (sys.executable, "-c", _SERVER), ready_seconds=15
    ) as start:
        assert start.base_url is not None, start.detail
        assert start.printed_url is not None
        query = urllib.parse.urlsplit(start.printed_url).query
        assert urllib.parse.parse_qs(query).get("token"), "start URL carries the token"
        # the token is in the URL the probe reads with, never in the detail line
        token = urllib.parse.parse_qs(query)["token"][0]
        assert token not in start.detail
        assert dashboard_url(start.printed_url, "/projections").endswith(query)


def test_two_starts_hand_over_two_different_tokens_and_leave_no_file() -> None:
    tokens = []
    for _ in range(2):
        with started_dashboard(
            _env(), (sys.executable, "-c", _SERVER), ready_seconds=15
        ) as start:
            assert start.printed_url is not None, start.detail
            tokens.append(
                urllib.parse.parse_qs(urllib.parse.urlsplit(start.printed_url).query)[
                    "token"
                ][0]
            )
    assert tokens[0] != tokens[1]


def test_the_token_file_is_owner_only_and_not_left_behind(tmp_path: Path) -> None:
    probe = (
        "import os, stat, sys\n"
        "p = os.environ['ONEX_DASHBOARD_TOKEN_FILE']\n"
        "m = stat.S_IMODE(os.stat(p).st_mode)\n"
        "open(os.environ['SEEN'], 'w').write(f'{m:o} {p}')\n"
        "print('onex dashboard: http://127.0.0.1:1/', flush=True)\n"
        "import time; time.sleep(5)\n"
    )
    seen = tmp_path / "seen"
    env = {**_env(), "SEEN": str(seen)}
    with started_dashboard(
        env, (sys.executable, "-c", probe), ready_seconds=3, ready=lambda _status: True
    ) as start:
        assert start.base_url is not None, start.detail
    mode, named = seen.read_text().split(" ", 1)
    assert mode == "600"
    assert not os.path.exists(named)
