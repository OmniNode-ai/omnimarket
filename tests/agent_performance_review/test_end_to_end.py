# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Exercise the installed guarded MCP runtime, form API, and export in fresh processes.

This does not assert that an MCP host has called the tools; host acceptance is a
separate check. APR_INSTALLED_PYTHON must point to a non-editable installation.
"""

from __future__ import annotations

import http.client
import json
import os
import signal
import subprocess
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from omnimarket.nodes.node_mcp_server_effect.runtime_local_network_guard import (
    MACOS_LOCAL_PROFILE,
)
from tests.agent_performance_review.fixtures import macos_only

pytestmark = pytest.mark.unit

_TOOL = r"""
import asyncio, importlib.metadata, json, os, pathlib, subprocess, sys
import omnimarket
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from omnimarket.nodes.node_mcp_server_effect.runtime_local_network_guard import MACOS_LOCAL_PROFILE

distributions = importlib.metadata.packages_distributions().get("omnimarket", [])
assert distributions, "No installed distribution supplies omnimarket"
for name in distributions:
    dist = importlib.metadata.distribution(name)
    direct = json.loads(dist.read_text("direct_url.json") or "{}")
    assert not direct.get("dir_info", {}).get("editable"), "APR installation is editable"
assert "site-packages" in pathlib.Path(omnimarket.__file__).parts, omnimarket.__file__

async def main():
    params = StdioServerParameters(command=str(pathlib.Path(sys.executable).with_name("onex")),
        args=["mcp-server", "--profile", "apr", "--allow", "start_task", "--allow", "finish_task"], env=dict(os.environ))
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            names = {item.name for item in (await session.list_tools()).tools}
            assert {"start_task", "finish_task"} <= names
            start_call = await session.call_tool("start_task", {
                "request_id": sys.argv[2], "title":"Synthetic draft",
                "goal":"Write a short sample", "category":"writing",
                "success_criteria":["Include a date"], "baseline_source":"user-stated"})
            assert not start_call.is_error, start_call
            started = json.loads(start_call.content[0].text)
            finish_call = await session.call_tool("finish_task", {
                "task_id":started["task_id"], "event_id":"finish-1",
                "result":"Sample ready", "run_details": {
                    "source":"agent-reported", "model":"synthetic-model", "tools":["editor"]}})
            assert not finish_call.is_error, finish_call
            finished = json.loads(finish_call.content[0].text)
            assert started["task_id"] == finished["task_id"]
            assert started["review_url"] == finished["review_url"]
            processes = subprocess.check_output(["ps", "-axo", "pid=,ppid=,command="], text=True)
            lines = [line.strip() for line in processes.splitlines()]
            mcp = [line for line in lines if "run_profile" in line and str(os.getpid()) == line.split(None, 2)[1]]
            assert len(mcp) == 1, mcp
            mcp_pid = int(mcp[0].split(None, 2)[0])
            form = [line for line in lines if int(line.split(None, 2)[0]) != os.getpid() and sys.argv[1] in line and "node_agent_performance_review_form_effect.cli" in line and "serve-guarded" in line]
            assert len(form) == 1, form
            form_pid = int(form[0].split(None, 2)[0])
            sockets = subprocess.run(["lsof", "-nP", "-a", "-p", f"{mcp_pid},{form_pid}", "-i"],
                                     capture_output=True, text=True, timeout=5, check=False)
            assert sockets.returncode in (0, 1), sockets.stderr
            socket_rows = sockets.stdout.splitlines()[1:]
            assert all("127.0.0.1:" in row for row in socket_rows), socket_rows
            assert any("LISTEN" in row for row in socket_rows), socket_rows
            print(json.dumps({"start":started, "finish":finished,
                              "processes":{"mcp_pid":mcp_pid, "form_pid":int(form[0].split(None, 2)[0]), "form_ppid":int(form[0].split(None, 2)[1])},
                              "post_call_network_snapshot":socket_rows,
                              "installed_guard_profile":MACOS_LOCAL_PROFILE,
                              "package_file":omnimarket.__file__}))
asyncio.run(main())
"""


def _request(url: str, suffix: str, payload: dict | None = None) -> dict:
    parts = urlsplit(url)
    assert parts.scheme == "http"
    assert parts.hostname == "127.0.0.1"
    connection = http.client.HTTPConnection(parts.hostname, parts.port, timeout=5)
    headers = {}
    body = None
    if payload is not None:
        body = json.dumps(payload)
        headers = {
            "Origin": f"http://{parts.netloc}",
            "Content-Type": "application/json",
        }
    try:
        connection.request(
            "POST" if body else "GET", parts.path + suffix, body, headers
        )
        response = connection.getresponse()
        data = response.read()
        assert response.status == 200, (response.status, data)
        return json.loads(data)
    finally:
        connection.close()


@macos_only
@pytest.mark.usefixtures("operator_command_surface")
def test_installed_review_lifecycle_and_export(tmp_path: Path) -> None:
    configured = os.environ.get("APR_INSTALLED_PYTHON")
    if not configured:
        pytest.skip(
            "APR_INSTALLED_PYTHON must name the tested non-editable installation"
        )
    executable = Path(configured).absolute()
    assert executable.is_file()
    python = str(executable)
    settings, data = tmp_path / "settings" / "apr.json", tmp_path / "data"
    home = tmp_path / "home"
    snapshot = (
        home
        / ".local/state/onex/overlay-store/node_agent_performance_review_form_effect"
    )
    snapshot.mkdir(parents=True)
    (snapshot / "overlay.yaml").write_text(
        json.dumps({"OMNIMARKET_APR_SETTINGS": str(settings)}), encoding="utf-8"
    )
    excluded = {
        "PYTHONPATH",
        "PYTHONHOME",
        "OMNIMARKET_APR_SETTINGS",
        "OMNIBASE_PATH",
        "OMNI_HOME",
        "ONEX_SKILL_OVERLAY_ROOTS",
    }
    env = {k: v for k, v in os.environ.items() if k not in excluded}
    env["HOME"] = str(home)

    def run(*args: str) -> str:
        result = subprocess.run(
            [python, "-I", *args],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=40,
            check=False,
        )
        if result.returncode:
            pytest.fail(result.stderr, pytrace=False)
        return result.stdout

    onex = executable.with_name("onex")
    assert onex.is_file()

    def command(*args: str) -> str:
        result = subprocess.run(
            [str(onex), *args],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=40,
            check=False,
        )
        if result.returncode:
            pytest.fail(result.stderr, pytrace=False)
        return result.stdout

    cli = ("performance-review", "--settings", str(settings))
    command(*cli, "init", "--data-dir", str(data))
    try:
        cases = [
            json.loads(run("-c", _TOOL, str(settings), key))
            for key in ("reviewed", "skipped")
        ]
        assert len({case["start"]["task_id"] for case in cases}) == 2
        assert all(
            case["installed_guard_profile"] == MACOS_LOCAL_PROFILE for case in cases
        )
        assert cases[0]["processes"]["form_ppid"] == cases[0]["processes"]["mcp_pid"]
        assert cases[0]["processes"]["form_pid"] == cases[1]["processes"]["form_pid"]
        for case in cases:
            url = case["start"]["review_url"]
            card = _request(url, "api/card")
            assert card["goal"] == "Write a short sample"
            assert card["result"] == "Sample ready"
            assert _request(url, "api/submit", {"skip": True})["status"] == "skipped"
        url = cases[0]["start"]["review_url"]
        card = _request(url, "api/card")
        assert (
            _request(
                url,
                "api/submit",
                {
                    "goal_met": "yes",
                    "failure_reasons": [],
                    "ratings": {
                        "run_overall": 5,
                        "quality": 4,
                        "speed": 3,
                        "resource_efficiency": 2,
                    },
                    "revision": card["revision"],
                },
            )["status"]
            == "saved"
        )
        output = tmp_path / "reviews.jsonl"
        command(*cli, "export", "--out", str(output))
        rows = {
            row["task_id"]: row
            for row in map(json.loads, output.read_text().splitlines())
        }
        assert set(rows) == {case["start"]["task_id"] for case in cases}
        for case in cases:
            row = rows[case["start"]["task_id"]]
            assert row["skip_count"] == 1
            assert row["result"] == "Sample ready"
            assert row["run_details"]["model"] == "synthetic-model"
        assert rows[cases[0]["start"]["task_id"]]["review"]["ratings"]["quality"] == 4
        assert rows[cases[1]["start"]["task_id"]]["review"] is None
        assert output.stat().st_mode & 0o777 == 0o600
        if receipt_path := os.environ.get("APR_QA_RECEIPT"):
            receipt = {
                "scope": "installed guarded MCP, local form, SQLite and JSONL",
                "package_file": cases[0]["package_file"],
                "cases": [
                    {
                        "request_id": key,
                        "task_id": case["start"]["task_id"],
                        "processes": case["processes"],
                        "post_call_network_snapshot": case[
                            "post_call_network_snapshot"
                        ],
                        "skip_count": 1,
                        "review_saved": index == 0,
                    }
                    for index, (key, case) in enumerate(
                        zip(("reviewed", "skipped"), cases, strict=True)
                    )
                ],
                "private_review_urls_recorded": False,
            }
            Path(receipt_path).write_text(json.dumps(receipt, indent=2) + "\n")
    finally:
        try:
            command(*cli, "stop")
        finally:
            # If startup failed before writing its PID record, stop only a form
            # process whose command names this test's unique settings path.
            listing = subprocess.run(
                ["ps", "-axo", "pid=,command="],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            for line in listing.stdout.splitlines():
                pid, _, process = line.strip().partition(" ")
                if (
                    str(settings) in process
                    and "node_agent_performance_review_form_effect.cli" in process
                    and "serve-guarded" in process
                ):
                    with suppress(ProcessLookupError):
                        os.kill(int(pid), signal.SIGTERM)
