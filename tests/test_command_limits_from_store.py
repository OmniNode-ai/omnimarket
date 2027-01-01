# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Exercise command deadlines at the caller boundary with a controlled settings store."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
import yaml
from click.testing import CliRunner

from omnimarket.handlers import operating_limits
from omnimarket.handlers.mcp_adapter import mcp_adapter_cli
from omnimarket.handlers.scm import (
    scm_cli,
    scm_duplicate_guard,
    scm_git_credential,
    scm_rerun_request,
)
from omnimarket.handlers.ticket import ticket_cli
from omnimarket.models.model_operating_limits import (
    ModelCommandTimeout,
    ModelDelegationHookLimits,
)
from omnimarket.nodes.node_ci_checkout_effect.handlers import (
    adapter_ci_checkout_cli as checkout,
)
from omnimarket.nodes.node_overlay_roots_resolve_effect.handlers.handler_overlay_roots_resolve import (
    contract_config,
)
from omnimarket.nodes.node_overlay_setting_set_effect import (
    runtime_overlay_setting_set as setting_runtime,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
    _document_model,
    load_settable_settings,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_overlay_store_read_effect import HandlerLimitsRecord
from tests.helpers.operating_limits import LimitsStore
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build, contract

pytestmark = pytest.mark.unit

TICKET = "OMN-28831"
REPO = "example/repo"
LINE = "- [ ] AC1: sample"
LANE = ["--lane", "sample"]
TICKET_ARGS = {
    "create_s": ["create", "--title", "Example"],
    "read_s": ["read", TICKET],
    "read_batch_s": ["read-batch", TICKET],
    "read_first_text_s": ["read-first", TICKET],
    "comment_s": ["comment", TICKET, "--body", "Example"],
    "transition_s": ["transition", TICKET, "--state", "Done"],
    "append_criteria_s": ["append-criteria", TICKET, "--label", "AC1", "--line", LINE],
    "replace_criterion_s": [
        "replace-criterion",
        TICKET,
        "--line",
        LINE,
        "--replacement-line",
        LINE,
    ],
    "remove_criterion_s": ["remove-criterion", TICKET, "--line", LINE],
    "search_s": ["search", "example"],
    "list_comments_s": ["list-comments", "--since", "2026-01-01T00:00:00Z"],
}
# Independent of both production schemas and the values in the suite's general fixture.
RECORDS = {
    "scm_command_limits": {
        "read_s": 11,
        "write_s": 12,
        "duplicate_check_s": 13,
        "git_credential_s": 14,
        "git_s": 15,
        "ls_remote_s": 16,
    },
    "ticket_command_limits": {key: i for i, key in enumerate(TICKET_ARGS, start=21)},
    "mcp_adapter_command_limits": {"timeout_s": 32},
    "ci_checkout_command_limits": {"timeout_s": 33},
    "work_ledger_command_limits": {
        "append_s": 34,
        "runtime_append_s": 35,
        "replay_s": 36,
        "handoff_wait_s": 37,
        "handoff_settle_s": 38,
    },
    "pr_state_command_limits": {"request_s": 39, "wait_s": 40},
    "lab_work_command_limits": {"timeout_s": 41, "wait_slack_s": 42, "window_s": 55},
    "test_loop_command_limits": {
        "timeout_s": 43,
        "wait_slack_s": 44,
        "ready_s": 45,
        "shutdown_s": 46,
        "delegate_s": 56,
    },
    "clone_refresh_command_limits": {"timeout_s": 47},
    "login_command_limits": {"timeout_s": 48},
    "tenant_command_limits": {"timeout_s": 49},
    "setup_command_limits": {"timeout_s": 50},
    "stack_command_limits": {"docker_wait_s": 51, "engine_s": 52},
    "delegation_hook_limits": {"timeout_s": 53, "grace_s": 54},
    "trace_command_limits": {"timeout_s": 57},
    "code_edit_command_limits": {"delegate_s": 58, "git_s": 59, "check_s": 61},
    "concord_command_limits": {"timeout_s": 62},
    "agent_wake_command_limits": {"timeout_s": 63},
    "lane_dispatch_command_limits": {
        "minimum_s": 64,
        "calls_per_item": 4,
        "overhead_s": 17,
    },
    "silent_alarm_command_limits": {"timeout_s": 66},
    "hourly_tick_command_limits": {"timeout_s": 67},
    "patch_dispatch_command_limits": {"timeout_s": 68},
    "registry_units_command_limits": {"timeout_s": 69},
    "architecture_discovery_command_limits": {"timeout_s": 70},
    "integration_test_command_limits": {"timeout_s": 71},
    "scm_rerun_request_limits": {"timeout_s": 72},
}


@pytest.fixture
def store(operating_limits_store: LimitsStore) -> LimitsStore:
    operating_limits_store.records.update({k: dict(v) for k, v in RECORDS.items()})
    return operating_limits_store


@pytest.mark.parametrize("record", RECORDS)
async def test_command_limits_from_store_setter(record: str) -> None:
    handler, bus, loop = build({})
    document = RECORDS[record]
    request = ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": record, "key": "document", "value": document, "actor": ACTOR}
    )
    await handler.handle(request)
    saved = await loop.read_current(record)
    assert saved is not None
    assert saved["document"] == document
    writes = len(bus.published)
    assert writes > 0
    bounded = {
        "lab_work_command_limits": "timeout_s",
        "test_loop_command_limits": "timeout_s",
        "code_edit_command_limits": "check_s",
    }
    if record in bounded:
        bad = {**document, bounded[record]: 10_000_000}
        with pytest.raises(SettingValueInvalidError):
            await handler.handle(request.model_copy(update={"value": bad}))
        assert len(bus.published) == writes
    for key in document:
        bad = dict(document)
        del bad[key]
        with pytest.raises(SettingValueInvalidError):
            await handler.handle(request.model_copy(update={"value": bad}))
        assert len(bus.published) == writes


def test_command_limits_from_store_reader_names_each_field(store: LimitsStore) -> None:
    """Apply the declared document schema to partial and invalid store responses."""
    specs = {spec.overlay_id: spec for spec in load_settable_settings(contract())}
    for record, document in RECORDS.items():
        spec = specs[record]
        assert spec.whole_document
        assert spec.first_document == {}
        model = _document_model(spec)
        read = operating_limits.read_limits(record, model)
        assert read.model_dump() == document
        for key in document:
            missing = dict(document)
            del missing[key]
            for invalid in (missing, {**document, key: False}, {**document, key: -1}):
                store.records[record] = invalid
                with pytest.raises(operating_limits.LimitsUnreadError) as caught:
                    operating_limits.read_limits(record, model)
                assert caught.value.record == record
                assert caught.value.keys == (key,)


async def test_command_limits_from_store_first_terminal_wins() -> None:
    """A late duplicate, unknown correlation or malformed message cannot replace the answer."""
    import asyncio
    from uuid import uuid4

    from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_lab_unit_wait_effect import (
        terminal_listener,
    )

    parent = uuid4()
    future: asyncio.Future[tuple[str, dict[str, object]]] = (
        asyncio.get_running_loop().create_future()
    )
    pending = {parent: future}
    success = terminal_listener(pending, "success")
    failure = terminal_listener(pending, "failure")
    for raw in (
        b"invalid",
        b"[]",
        b"{}",
        json.dumps({"parent_envelope_id": str(uuid4())}).encode(),
    ):
        await failure(Mock(value=raw))
        assert not future.done()
    answer = {"parent_envelope_id": str(parent), "payload": {"ok": True}}
    message = Mock(value=json.dumps(answer).encode())
    await success(message)
    await failure(message)
    assert future.result() == ("success", answer)


@pytest.mark.parametrize("key", TICKET_ARGS)
def test_ticket_command_limits_from_store(
    store: LimitsStore, key: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    caller = AsyncMock(side_effect=TimeoutError)
    monkeypatch.setattr(ticket_cli, "_open_bus", Mock(return_value=AsyncMock()))
    monkeypatch.setattr(
        ticket_cli, "ScmBusCaller", Mock(return_value=Mock(call_topics=caller))
    )
    args = [*TICKET_ARGS[key], *LANE]
    record = "ticket_command_limits"
    for expected in (RECORDS[record][key], 73.25):
        store.records[record] = {**RECORDS[record], key: expected}
        result = CliRunner().invoke(ticket_cli.ticket_group, args)
        assert result.exit_code == 75, (result.output, result.exception)
        assert [c.kwargs["timeout_s"] for c in caller.await_args_list] == [expected] * (
            2 if key == "transition_s" else 1
        )
        caller.reset_mock()
    store.records[record] = {k: v for k, v in RECORDS[record].items() if k != key}
    result = CliRunner().invoke(ticket_cli.ticket_group, args)
    assert result.exit_code != 0
    assert f"LIMITS_UNREAD: record={record} keys={key}" in result.output
    caller.assert_not_called()


@pytest.mark.parametrize(
    ("key", "args"),
    [
        ("read_s", ["pr-view", f"{REPO}#1", "--source", "bus"]),
        ("write_s", ["pr-comment", f"{REPO}#1", "--body", "sample", *LANE]),
    ],
)
def test_scm_command_limits_from_store(
    store: LimitsStore, monkeypatch: pytest.MonkeyPatch, key: str, args: list[str]
) -> None:
    send = Mock(return_value=0)
    monkeypatch.setattr(scm_cli, "_call_bus", send)
    record = "scm_command_limits"
    runner = CliRunner()
    result = runner.invoke(scm_cli.scm_group, args)
    assert result.exit_code == 0, (result.output, result.exception)
    assert send.call_args.args[5] == RECORDS[record][key]
    store.records.pop(record)
    send.reset_mock()
    result = runner.invoke(scm_cli.scm_group, args)
    assert result.exit_code != 0
    assert "LIMITS_UNREAD" in result.output
    assert key in result.output
    send.assert_not_called()
    result = runner.invoke(scm_cli.scm_group, [*args, "--timeout-s", "7.5"])
    assert result.exit_code == 0
    assert send.call_args.args[5] == 7.5


def test_rerun_command_limits_from_store(
    store: LimitsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    caller = AsyncMock(side_effect=TimeoutError)
    monkeypatch.setattr(
        scm_rerun_request,
        "ScmBusCaller",
        Mock(return_value=Mock(call_topics=caller)),
    )
    monkeypatch.setattr(
        scm_rerun_request.NodePrLandingTickOrchestrator,
        "rerun_request_refusal",
        Mock(return_value=None),
    )
    command = scm_rerun_request.rerun_request_command(
        Mock(return_value=AsyncMock()), Mock()
    )
    args = [f"{REPO}#1", "--job", "sample", "--reason", "sample", *LANE]
    args += ["--head-sha", "a" * 40]
    record = "scm_rerun_request_limits"
    for expected in (RECORDS[record]["timeout_s"], 73.25):
        store.records[record] = {"timeout_s": expected}
        result = CliRunner().invoke(command, args)
        assert result.exit_code == 75, (result.output, result.exception)
        assert caller.await_args
        assert caller.await_args.kwargs["timeout_s"] == expected
        caller.reset_mock()
    store.records.pop(record)
    result = CliRunner().invoke(command, args)
    assert result.exit_code != 0
    assert f"LIMITS_UNREAD: record={record} keys=timeout_s" in result.output
    caller.assert_not_called()


def test_pr_create_command_limits_from_store(
    store: LimitsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    send = Mock(return_value=0)
    source = Mock()
    monkeypatch.setattr(scm_cli, "_call_bus", send)
    monkeypatch.setattr(scm_cli, "gateway_open_prs_source", source)
    monkeypatch.setattr(scm_cli, "refuse_or_continue", Mock(return_value=None))
    args = [
        "pr-create",
        REPO,
        "--head",
        "branch",
        "--base",
        "dev",
        "--title",
        "example",
        "--body",
        "change",
        "--draft",
        *LANE,
    ]
    result = CliRunner().invoke(scm_cli.scm_group, args)
    assert result.exit_code == 0, (result.output, result.exception)
    assert source.call_args.args[1] == 13
    assert send.call_args.args[5] == 12
    store.records.pop("scm_command_limits")
    result = CliRunner().invoke(scm_cli.scm_group, [*args, "--timeout-s", "7.5"])
    assert result.exit_code == 0, (result.output, result.exception)
    assert source.call_args.args[1] == send.call_args.args[5] == 7.5


def test_duplicate_and_credential_command_limits_from_store(
    store: LimitsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.handlers.scm.scm_gateway_open_prs import GatewayOpenPrFactsSource

    runner = CliRunner()

    facts = GatewayOpenPrFactsSource(open_bus=Mock(), bus_opts={})
    assert facts._timeout_s == 13
    source = Mock()
    monkeypatch.setattr(scm_cli, "gateway_open_prs_source", source)
    monkeypatch.setattr(
        scm_duplicate_guard, "check", Mock(return_value=(0, {"message": "clear"}))
    )
    args = ["pr-duplicate-check", REPO, "--head", "branch"]
    checked = runner.invoke(scm_cli.scm_group, args)
    assert checked.exit_code == 0
    assert source.call_args.args[1] == 13
    asker = Mock()
    monkeypatch.setattr(scm_git_credential, "BusGitCredentialAsker", asker)
    monkeypatch.setattr(scm_git_credential, "_bus_opener", Mock())
    monkeypatch.setattr(
        scm_git_credential, "resolve_policy", Mock(git_host="example.test")
    )
    monkeypatch.setattr(
        scm_git_credential, "answer_git_credential", AsyncMock(return_value="")
    )
    get = ["git-credential", "get"]
    result = runner.invoke(scm_cli.scm_group, get)
    assert result.exit_code == 0, (result.output, result.exception)
    assert asker.call_args.kwargs["timeout_s"] == 14
    store.records["scm_command_limits"] = ConnectionError("private detail")
    for argv in (args, get):
        result = runner.invoke(scm_cli.scm_group, argv)
        assert result.exit_code != 0
        assert "LIMITS_UNREAD" in result.output
        assert "private detail" not in result.output
    source.assert_called_once()
    asker.assert_called_once()


@pytest.mark.parametrize("ci", [True, False])
def test_checkout_and_generate_command_limits_from_store(
    ci: bool, store: LimitsStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module: ModuleType
    if ci:
        module, group, record = (
            checkout,
            checkout.ci_group,
            "ci_checkout_command_limits",
        )
        args = [
            "checkout",
            "--repo",
            REPO,
            "--sha",
            "a" * 40,
            "--dest",
            str(tmp_path),
            "--host",
            "lab",
            *LANE,
        ]
    else:
        module, group, record = (
            mcp_adapter_cli,
            mcp_adapter_cli.mcp_adapter_group,
            "mcp_adapter_command_limits",
        )
        args = ["generate", "--request-file", "-"]
    data = json.dumps(
        {
            "service_name": "sample",
            "command_topic_prefix": "cmd",
            "event_topic_prefix": "evt",
            "tools": [{"name": "one"}],
        }
    )
    opened = Mock(return_value=AsyncMock())
    monkeypatch.setattr(module, "_open_bus", opened)
    caller = AsyncMock(side_effect=TimeoutError)
    monkeypatch.setattr(
        module, "ScmBusCaller", Mock(return_value=Mock(call_topics=caller))
    )
    result = CliRunner().invoke(group, args, input=data)
    assert result.exit_code == 75, (result.output, result.exception)
    assert caller.await_args
    assert caller.await_args.kwargs["timeout_s"] == RECORDS[record]["timeout_s"]
    for value in (
        None,
        {},
        {"timeout_s": 0},
        {"timeout_s": True},
        {"timeout_s": float("inf")},
    ):
        store.records[record] = value
        result = CliRunner().invoke(group, args, input=data)
        assert result.exit_code != 0
        assert f"LIMITS_UNREAD: record={record} keys=timeout_s" in result.output
    opened.assert_called_once()


@pytest.mark.parametrize("kind", ["git", "state"])
def test_scm_git_command_limits_from_store(
    kind: str, store: LimitsStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import subprocess

    from omnimarket.handlers.scm import handler_scm_local_git, handler_scm_local_state
    from omnimarket.models.scm import EnumScmLocalRead, ModelScmLocalReadRequest

    read = handler_scm_local_git._git if kind == "git" else handler_scm_local_state._git
    run = Mock(return_value=Mock(returncode=0, stdout=b"sample"))
    monkeypatch.setattr(subprocess, "run", run)
    assert read(tmp_path, "log") == (b"sample" if kind == "git" else "sample")
    assert run.call_args.kwargs["timeout"] == 15
    read(tmp_path, "archive", timeout=79)
    assert run.call_args.kwargs["timeout"] == 79
    if kind == "state":
        handler = handler_scm_local_state.HandlerScmLocalState()
        request = ModelScmLocalReadRequest(
            read=EnumScmLocalRead.PR_HEADS,
            repo=REPO,
            clone_path=str(tmp_path),
        )
        run.reset_mock()
        handler._pr_heads(request, {}, None, fresh=True)
        assert run.call_args_list[0].kwargs["timeout"] == 16
        handler._merged_in_history(tmp_path)
        assert run.call_args.kwargs["timeout"] == 16
    store.records.pop("scm_command_limits")
    run.reset_mock()
    with pytest.raises(operating_limits.LimitsUnreadError, match="git_s"):
        read(tmp_path, "log")
    run.assert_not_called()


@pytest.mark.parametrize("operation", ["read", "wait"])
def test_pr_state_command_limits_from_store(
    operation: str, store: LimitsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.models.pr_state.model_pr_state_projection_page import (
        ModelPrStateProjectionRefusal,
    )
    from omnimarket.nodes.node_pr_state_read_effect import cli
    from omnimarket.nodes.node_pr_state_read_effect.handlers.handler_pr_state_page_source import (
        HandlerPrStatePageSource,
    )

    runtime = Mock()
    monkeypatch.setattr(cli, "_runtime", Mock(return_value=runtime))
    assert HandlerPrStatePageSource(runtime.client)._timeout_seconds == 39
    page = Mock()
    monkeypatch.setattr(cli, "HandlerPrStatePageSource", page)
    wait = Mock()
    monkeypatch.setattr(cli, "HandlerPrStateWait", wait)
    monkeypatch.setattr(cli, "_emit", Mock())
    args = [operation, f"{REPO}#1"]
    if operation == "read":
        page.return_value.handle.return_value.result = ModelPrStateProjectionRefusal(
            status_code=500, error="unavailable"
        )
    result = CliRunner().invoke(cli.pr_state_group, args)
    assert result.exit_code == 0, (result.output, result.exception)
    assert page.call_args.args[1] == 39
    if operation == "wait":
        assert wait.return_value.handle.call_args.args[0].timeout_seconds == 40
    store.records.pop("pr_state_command_limits")
    result = CliRunner().invoke(cli.pr_state_group, args)
    assert result.exit_code != 0
    assert "LIMITS_UNREAD" in result.output
    page.assert_called_once()


def test_test_loop_command_limits_from_store(
    store: LimitsStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from omnimarket.cli import cli_test_loop as cli
    from omnimarket.delegated_test_loop.lane_bus import LabRunBridge, LabRunBusError
    from omnimarket.nodes.node_push_validation_effect import ModelFocusedTestRunRequest

    bridge = Mock()
    bridge.return_value.__enter__ = Mock(side_effect=LabRunBusError("controlled"))
    bridge.return_value.__exit__ = Mock()
    monkeypatch.setattr(cli, "LabRunBridge", bridge)
    unit = Mock(wraps=ModelFocusedTestRunRequest)
    monkeypatch.setattr(cli, "ModelFocusedTestRunRequest", unit)
    args = [
        "run-focused",
        "--repo",
        REPO,
        "--commit",
        "a" * 40,
        "--node-id",
        "tests/test_run.py",
        "--state-root",
        str(tmp_path),
    ]
    result = CliRunner().invoke(cli.test_loop_group, args)
    assert "controlled" in result.output, (result.output, result.exception)
    assert bridge.call_args.kwargs["wait_slack_seconds"] == 44
    assert unit.call_args.kwargs["timeout_seconds"] == 43
    real = LabRunBridge(Mock())
    thread, ready = Mock(), Mock()
    monkeypatch.setattr(real, "_thread", thread)
    monkeypatch.setattr(real, "_ready", ready)
    with real:
        assert real._slack == 44
    ready.wait.assert_called_once_with(45)
    thread.join.assert_called_once_with(timeout=46)
    ready.wait.return_value = False
    with pytest.raises(LabRunBusError, match="not ready within 45"):
        real.__enter__()
    store.records.pop("test_loop_command_limits")
    result = CliRunner().invoke(cli.test_loop_group, args)
    assert result.exit_code != 0
    assert "LIMITS_UNREAD" in result.output
    bridge.assert_called_once()


def test_lab_work_command_limits_from_store(
    store: LimitsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.delegated_test_loop.lane_bus import LabRunBusError
    from omnimarket.lab_work import cli

    caller = AsyncMock()
    caller.topics.cadence_seconds = 1
    caller_type = Mock(return_value=caller)
    waiter = Mock()
    waiter.handle = AsyncMock(side_effect=LabRunBusError("controlled"))
    monkeypatch.setattr(cli, "HandlerLabUnitWaitEffect", Mock(return_value=waiter))
    monkeypatch.setattr(cli, "LabWorkCaller", caller_type)
    opened = Mock(return_value=AsyncMock())
    monkeypatch.setattr(cli, "open_lab_run_bus", opened)
    args = ["run", "--repo", REPO, "--sha", "a" * 40, *LANE, "--", "true"]
    result = CliRunner().invoke(cli.lab_work_group, args)
    assert "controlled" in result.output, (result.output, result.exception)
    assert waiter.serving.call_args.kwargs["unit"].keywords["timeout_seconds"] == 41
    assert caller_type.call_args.kwargs["wait_slack_seconds"] == 42
    caller.collect.assert_awaited_once_with(55)
    caller.collect.reset_mock()
    caller.collect.return_value = []
    opened.reset_mock()
    result = CliRunner().invoke(cli.lab_work_group, ["hosts", "--json"])
    assert result.exit_code == 0, (result.output, result.exception)
    caller.collect.assert_awaited_once_with(55)
    store.records.pop("lab_work_command_limits")
    result = CliRunner().invoke(cli.lab_work_group, args)
    assert result.exit_code != 0
    assert "LIMITS_UNREAD" in result.output
    opened.assert_called_once()


async def test_bus_callers_command_limits_from_store(
    store: LimitsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from omnimarket.delegated_test_loop.lab_run_bus import FocusedRunBusCaller
    from omnimarket.lab_work import bus as lab
    from omnimarket.nodes.node_lab_work_unit_effect.models import (
        ModelLabWorkUnitRequest,
    )

    bus = Mock(
        publish=AsyncMock(), subscribe=AsyncMock(), subscribe_ungrouped=AsyncMock()
    )
    assert FocusedRunBusCaller(bus)._slack == 44
    store.records.pop("test_loop_command_limits")
    with pytest.raises(operating_limits.LimitsUnreadError, match="wait_slack_s"):
        FocusedRunBusCaller(bus)
    assert FocusedRunBusCaller(bus, wait_slack_seconds=0)._slack == 0
    request = ModelLabWorkUnitRequest(
        work_unit_id="unit-0001",
        target_host="lab",
        repo=REPO,
        commit_sha="a" * 40,
        argv=["true"],
        timeout_seconds=7,
        lane="sample",
    )
    wait = AsyncMock(side_effect=TimeoutError)
    monkeypatch.setattr(lab, "asyncio", Mock(wraps=asyncio, wait_for=wait))
    caller = lab.LabWorkCaller(bus)
    await caller.dispatch(request)
    assert wait.await_args
    assert wait.await_args.kwargs["timeout"] == 7 + 42
    store.records.pop("lab_work_command_limits")
    with pytest.raises(operating_limits.LimitsUnreadError, match="wait_slack_s"):
        await caller.dispatch(request)
    bus.publish.assert_awaited_once()
    await lab.LabWorkCaller(bus, wait_slack_seconds=0).dispatch(request)
    assert wait.await_args.kwargs["timeout"] == 7


async def test_append_caller_command_limits_from_store(
    store: LimitsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    from datetime import UTC, datetime
    from uuid import uuid4

    from omnimarket.models.work_ledger_append import ModelWorkLedgerAppendRequest
    from omnimarket.work_ledger_bus import bus as ledger

    bus = Mock(
        publish=AsyncMock(), subscribe_ungrouped=AsyncMock(), subscribe=AsyncMock()
    )
    caller = ledger.WorkLedgerAppendCaller(bus, principal="runtime")
    request = ModelWorkLedgerAppendRequest(
        request_id=uuid4(),
        rows="2026-01-01T00:00:00Z | STATUS | lane=sample | sample",
        requested_by_lane="sample",
        requesting_host="example",
        requested_at=datetime.now(UTC),
    )
    wait = AsyncMock(side_effect=TimeoutError)
    monkeypatch.setattr(ledger, "asyncio", Mock(wraps=asyncio, wait_for=wait))
    with pytest.raises(TimeoutError):
        await caller.append(request)
    assert wait.await_args is not None
    assert wait.await_args.kwargs["timeout"] == 34
    store.records.pop("work_ledger_command_limits")
    with pytest.raises(operating_limits.LimitsUnreadError, match="append_s"):
        await caller.append(request)
    bus.publish.assert_awaited_once()


@pytest.mark.parametrize("kind", ["append", "runtime", "replay"])
def test_ledger_command_limits_from_store(
    store: LimitsStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str
) -> None:
    from contextlib import AbstractAsyncContextManager
    from uuid import uuid4

    from omnimarket.handlers.bus_binding import cli as binding
    from omnimarket.handlers.work_ledger_runtime import (
        work_ledger_runtime_cli as runtime,
    )
    from omnimarket.models.bus_binding import EnumBusBinding
    from omnimarket.work_ledger_bus import cli

    bus = AsyncMock(spec=AbstractAsyncContextManager)
    bus.__aenter__.return_value = Mock(
        decision=Mock(degraded=False, binding=EnumBusBinding.DURABLE)
    )
    opened = Mock(return_value=bus)
    caller = AsyncMock()
    caller.append.return_value = Mock(exit_code=0)
    caller.append.return_value.model_dump_json.return_value = "{}"
    args = ["append", *LANE, "--host", "lab", "--request-id", str(uuid4())]
    if kind == "runtime":
        group = runtime.work_ledger_runtime_group
        monkeypatch.setattr(runtime, "_open_bus", opened)
        monkeypatch.setattr(
            runtime, "WorkLedgerRuntimeAppendCaller", Mock(return_value=caller)
        )
    else:
        module = binding if kind == "replay" else cli
        monkeypatch.setattr(module, "default_state_dir", lambda: tmp_path)
        monkeypatch.setattr(module, "open_bound_bus", opened)
        monkeypatch.setattr(module, "bound_lane_principal", lambda: "example")
        monkeypatch.setattr(module, "WorkLedgerAppendCaller", Mock(return_value=caller))
        monkeypatch.setattr(module, "local_guard_ports", Mock())
        if kind == "replay":

            async def replay(bound: Any, root: Path, send: Any, **kwargs: Any) -> Any:
                from types import SimpleNamespace

                await send(Mock())
                return SimpleNamespace(stopped=None)

            monkeypatch.setattr(binding, "replay_outbox", replay)
            group = binding.bus_binding_group
            args = ["replay"]
        else:
            group = cli.work_ledger_group
            settle = AsyncMock(return_value=Mock(exit_code=0))
            monkeypatch.setattr(cli, "append_then_settle", settle)
    runner = CliRunner()
    result = runner.invoke(group, args, input="example row")
    assert result.exit_code == 0, (result.output, result.exception)
    if kind == "append":
        assert settle.await_args
        assert settle.await_args.args[4] == 34
        settle.reset_mock()
    else:
        assert caller.append.await_args.kwargs["timeout_s"] == (
            35 if kind == "runtime" else 36
        )
    caller.reset_mock()
    store.records.pop("work_ledger_command_limits")
    result = runner.invoke(group, args, input="example row")
    assert result.exit_code != 0
    assert "LIMITS_UNREAD" in result.output
    caller.append.assert_not_called()
    if kind == "append":
        settle.assert_not_called()


def test_ledger_answer_command_limits_from_store(
    store: LimitsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    from uuid import uuid4

    from omnimarket.models.pr_handoff import ModelPrHandoffAccepted
    from omnimarket.work_ledger_bus import cli
    from tests.chains.pr_handoff import _builders as builders

    opened = Mock(return_value=AsyncMock())
    monkeypatch.setattr(cli, "open_lab_run_bus", opened)
    monkeypatch.setattr(cli, "_subscribe", AsyncMock(return_value=AsyncMock()))
    waits = []

    async def receive(awaitable: Any, *, timeout: float) -> Any:
        awaitable.close()
        waits.append(timeout)
        if len(waits) > 1:
            raise TimeoutError
        answer = Mock(spec=ModelPrHandoffAccepted)
        answer.model_dump.return_value = {}
        return "accepted", answer

    monkeypatch.setattr(cli, "asyncio", Mock(wraps=asyncio, wait_for=receive))
    data = builders.request(uuid4()).model_dump_json()
    runner = CliRunner()
    result = runner.invoke(cli.work_ledger_group, ["handoff"], input=data)
    assert result.exit_code == 0, (result.output, result.exception)
    assert waits == [37, 38]
    store.records.pop("work_ledger_command_limits")
    result = runner.invoke(cli.work_ledger_group, ["handoff"], input=data)
    assert result.exit_code != 0
    assert "LIMITS_UNREAD" in result.output
    opened.assert_called_once()
    result = runner.invoke(
        cli.work_ledger_group, ["handoff", "--wait-s", "0"], input=data
    )
    assert result.exit_code == 0
    assert json.loads(result.output)["status"] == "published"
    assert waits == [37, 38]


def test_declared_clone_command_limits_from_store(
    store: LimitsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_canonical_clone_refresh_effect.handlers import (
        adapter_declared_clone_refresh_host as cli,
    )
    from omnimarket.nodes.node_canonical_clone_refresh_effect.handlers.handler_canonical_clone_refresh_serve import (
        clone_refresh_group,
    )

    call = AsyncMock(side_effect=TimeoutError)
    monkeypatch.setattr(cli, "resolve_lab_hosts_table", Mock())
    monkeypatch.setattr(cli, "resolve_overlay_key", Mock())
    monkeypatch.setattr(cli, "HandlerDeclaredCloneRefresh", Mock())
    monkeypatch.setattr(cli, "open_lab_run_bus", Mock(return_value=AsyncMock()))
    monkeypatch.setattr(cli, "run_declared_refresh", call)
    args = ["declared", "--host-name", "sample"]
    result = CliRunner().invoke(clone_refresh_group, args)
    assert result.exit_code == 75, (result.output, result.exception)
    assert call.await_args
    assert call.await_args.kwargs["wait_seconds"] == 47
    store.records.pop("clone_refresh_command_limits")
    result = CliRunner().invoke(clone_refresh_group, args)
    assert result.exit_code != 0
    assert "LIMITS_UNREAD" in result.output
    call.assert_awaited_once()


def test_browser_command_limits_from_store(
    store: LimitsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextlib import nullcontext

    from omnimarket.nodes.node_onex_sign_in_effect import cli

    for name in (
        "_current_environment",
        "_stdin_is_terminal",
        "browser_login_required",
        "browser_can_open",
    ):
        monkeypatch.setattr(cli, name, Mock())
    monkeypatch.setattr(cli, "_http", Mock(return_value=nullcontext()))
    monkeypatch.setattr(cli, "_key_sign_in", Mock(return_value=False))
    monkeypatch.setattr(
        cli, "_store", Mock(return_value=Mock(load=Mock(return_value=None)))
    )
    call = Mock(side_effect=TimeoutError)
    monkeypatch.setattr(
        cli, "HandlerOnexSignIn", Mock(return_value=Mock(sign_in_with_browser=call))
    )
    runner = CliRunner()
    result = runner.invoke(cli.login_command, ["--again"])
    assert isinstance(result.exception, TimeoutError), (result.output, result.exception)
    assert call.call_args.kwargs["timeout_seconds"] == 48
    store.records.pop("login_command_limits")
    result = runner.invoke(cli.login_command, ["--again"])
    assert result.exit_code != 0
    assert "LIMITS_UNREAD" in result.output
    call.assert_called_once()


def test_tenant_and_setup_command_limits_from_store(
    store: LimitsStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from importlib.resources import files

    import click
    import yaml
    from omnibase_core.models.event_bus.model_run_node_hosted import ModelRunNodeHosted

    from omnimarket.nodes.node_onex_setup_effect import cli
    from omnimarket.nodes.node_onex_setup_effect.models import ModelOnexSetupRequest
    from omnimarket.nodes.node_tenant_cli_effect.adapter_bus_dispatch import (
        BusTenantDispatch,
    )

    for node in ("node_tenant_cli_effect", "node_onex_setup_effect"):
        contract = files(f"omnimarket.nodes.{node}").joinpath("contract.yaml")
        assert "timeout_ms" not in yaml.safe_load(contract.read_text())["descriptor"]
    assert BusTenantDispatch()._wait_seconds == 49
    store.records.pop("tenant_command_limits")
    with pytest.raises(
        operating_limits.LimitsUnreadError, match="tenant_command_limits"
    ):
        BusTenantDispatch()
    assert BusTenantDispatch(wait_seconds=7)._wait_seconds == 7
    hosted = Mock(return_value={"workspace": None, "install_path": None, "steps": []})
    monkeypatch.setattr(ModelRunNodeHosted, "run", hosted)
    request = ModelOnexSetupRequest(onex_home=tmp_path, unattended=True)
    cli._run_through_runtime(request)
    assert hosted.call_args.args[3] == 50
    store.records.pop("setup_command_limits")
    with pytest.raises(
        click.ClickException, match=r"LIMITS_UNREAD.*setup_command_limits"
    ):
        cli._run_through_runtime(request)
    hosted.assert_called_once()


def test_stack_command_limits_from_store(
    store: LimitsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    import click

    from omnimarket.nodes.node_onex_setup_effect import cli_stack as cli

    engine = Mock()
    engine.handle.return_value = Mock(code=0, detail="", output="")
    monkeypatch.setattr(cli, "HandlerDockerEngine", Mock(return_value=engine))
    cli._engine_answer()
    assert engine.handle.call_args.args[0].timeout_s == 52
    monkeypatch.setattr(
        cli, "_engine_answer", Mock(side_effect=[("off", ""), (None, "")])
    )
    monkeypatch.setattr(cli, "docker_can_quit", lambda: True)
    monkeypatch.setattr(cli, "_desktop_cli", lambda: True)
    monkeypatch.setattr(cli, "_now", lambda: 10.0)
    monkeypatch.setattr(cli, "_sleep", Mock())
    cli.ensure_docker(start=True)
    assert engine.handle.call_args_list[1].args[0].timeout_s == 51
    monkeypatch.setattr(cli, "_ready", Mock(return_value=True))
    monkeypatch.setattr(cli, "_compose", Mock())
    monkeypatch.setattr(cli, "_finish", Mock())
    monkeypatch.setattr(cli, "run_compose", AsyncMock(return_value=(0, "", "")))
    result = CliRunner().invoke(cli.stop_command, ["--docker", "--yes"])
    assert result.exit_code == 0, (result.output, result.exception)
    assert engine.handle.call_args.args[0].timeout_s == 51
    store.records.pop("stack_command_limits")
    engine.reset_mock()
    with pytest.raises(
        click.ClickException, match=r"LIMITS_UNREAD.*stack_command_limits"
    ):
        cli._engine("state")
    engine.handle.assert_not_called()


def test_hook_command_limits_from_store(
    store: LimitsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_hook_delegate_effect import cli_claude_hook as hook

    monkeypatch.delenv("ONEX_HOOK_DELEGATE_TIMEOUT_S", raising=False)
    monkeypatch.setattr(hook, "os", Mock(environ={}))
    timer = Mock()
    monkeypatch.setattr(hook, "signal", timer)
    log, answer = Mock(), Mock(return_value=None)
    monkeypatch.setattr(hook, "_log", log)
    monkeypatch.setattr(hook, "_answer", answer)
    runner = CliRunner()
    result = runner.invoke(hook.delegation_hook_command, input="{}")
    assert result.exit_code == 0
    assert not result.output
    answer.assert_called_once_with("{}", 53)
    assert timer.setitimer.call_args_list[0].args[1] == 53 + 54
    store.records.pop("delegation_hook_limits")
    result = runner.invoke(hook.delegation_hook_command, input="{}")
    assert result.exit_code == 0
    assert not result.output
    assert "LIMITS_UNREAD" in log.call_args.args[0]
    answer.assert_called_once()


def test_market_trace_command_limits_from_store(
    store: LimitsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time
    from unittest.mock import MagicMock

    import httpx

    from omnimarket.cli.commands import trace

    monkeypatch.setattr(
        time, "sleep", Mock(side_effect=AssertionError("unexpected retry"))
    )
    client = MagicMock()
    client.get.return_value.json.return_value = {"rows": []}
    monkeypatch.setattr(trace, "_base_url", lambda: "https://example.test")
    monkeypatch.setattr(
        httpx,
        "Client",
        Mock(return_value=MagicMock(__enter__=Mock(return_value=client))),
    )
    runner = CliRunner()
    result = runner.invoke(trace.trace, ["list"])
    assert result.exit_code == 0, (result.output, result.exception)
    assert client.get.call_args.kwargs["timeout"] == 57
    store.records.pop("trace_command_limits")
    for argv in (["list"], ["query", "--correlation-id", "sample"], ["watch"]):
        result = runner.invoke(trace.trace, argv)
        assert result.exit_code != 0
        assert "LIMITS_UNREAD" in result.output
    client.get.assert_called_once()


def test_test_loop_request_command_limits_from_store(
    store: LimitsStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import subprocess
    from uuid import uuid4

    from omnimarket.cli import cli_test_loop as cli
    from omnimarket.delegated_test_loop import loop_ports
    from omnimarket.delegated_test_loop.lane_bus import LabRunBusError

    path = tmp_path / "loop.json"
    data = {
        "correlation_id": str(uuid4()),
        "repo": REPO,
        "fixed_ref": "a" * 40,
        "prefix_ref": "b" * 40,
        "criterion": "test",
        "target_path": "src/a.py",
        "test_path": "tests/test_a.py",
    }
    orchestrator = Mock()
    orchestrator.run.side_effect = LabRunBusError("controlled")
    build_loop = Mock(return_value=orchestrator)
    monkeypatch.setattr(cli, "HandlerDelegatedTestLoopOrchestrator", build_loop)
    args = [
        "run",
        "--request",
        str(path),
        "--omnibase-path",
        str(tmp_path),
        "--bus",
        "inmemory",
    ]
    for supplied, expected in [({}, 43), ({"timeout_seconds": 91}, 91)]:
        path.write_text(json.dumps({**data, **supplied}))
        result = CliRunner().invoke(cli.test_loop_group, args)
        assert "controlled" in result.output, (result.output, result.exception)
        assert build_loop.call_args.args[0]._run_focused.__self__._slack == 44
        assert orchestrator.run.call_args.args[0].timeout_seconds == expected
    run = Mock()
    monkeypatch.setattr(subprocess, "run", run)
    loop_ports._run_subprocess(["example"])
    assert run.call_args.kwargs["timeout"] == 56
    store.records.pop("test_loop_command_limits")
    result = CliRunner().invoke(cli.test_loop_group, args)
    assert result.exit_code != 0
    assert "LIMITS_UNREAD" in result.output
    assert orchestrator.run.call_count == 2


def test_code_edit_command_limits_from_store(
    store: LimitsStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import subprocess

    from omnimarket.delegated_code_edit import loop_ports as cli
    from omnimarket.nodes.node_delegated_code_edit_orchestrator import (
        ModelDeclaredCheck,
    )

    run = Mock(return_value=Mock(returncode=1, stdout="", stderr=""))
    monkeypatch.setattr(subprocess, "run", run)
    ports = cli.DelegatedCodeEditPorts(onex=tmp_path / "onex", state_root=tmp_path)
    request = Mock(workspace_root=str(tmp_path))
    ports._run_delegate(["example"])
    assert run.call_args.kwargs["timeout"] == 58
    ports.grep(request, "sample", ".")
    assert run.call_args.kwargs["timeout"] == 59
    run.return_value.stdout = b""
    ports._missing(request, "absent.py", tmp_path / "absent.py", "absent")
    assert run.call_args.kwargs["timeout"] == 59
    run.return_value.stdout = ""
    ports.run_check(request, ModelDeclaredCheck(name="sample", argv=("example",)))
    assert run.call_args.kwargs["timeout"] == 61
    store.records.pop("code_edit_command_limits")
    with pytest.raises(
        operating_limits.LimitsUnreadError, match="code_edit_command_limits"
    ):
        cli.DelegatedCodeEditPorts(onex=tmp_path / "onex", state_root=tmp_path)


@pytest.mark.parametrize("override", [None, 77])
def test_code_edit_contract_command_limits_from_store(
    store: LimitsStore,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    override: int | None,
) -> None:
    import subprocess

    from omnimarket.delegated_code_edit.loop_ports import DelegatedCodeEditPorts
    from omnimarket.handlers import code_edit_request_builder as builder
    from omnimarket.models.model_code_edit_loop_overlay import ModelCodeEditLoopOverlay

    overlay = ModelCodeEditLoopOverlay(
        max_turns=3, max_no_change_finishes=2, check_timeout_seconds=999
    )
    monkeypatch.setattr(builder, "load_code_edit_loop_overlay", lambda: overlay)
    task = tmp_path / "task.txt"
    task.write_text("Check the change.")
    contract = tmp_path / "contract.yaml"
    contract.write_text(
        "dod_evidence:\n  - checks:\n      - check_type: test_passes\n"
        "        check_value: pytest tests/test_sample.py\n"
    )
    request = builder.build_code_edit_request(
        worktree=tmp_path,
        task_file=task,
        writable=("src/*.py",),
        context_paths=(),
        file_list=(),
        cli_checks=(),
        formatter=(),
        max_turns=None,
        check_timeout_s=override,
        wall_budget_s=None,
        ticket_contract=contract,
        caller_lane=None,
        ticket=None,
    )
    run = Mock(return_value=Mock(returncode=0, stdout="", stderr=""))
    monkeypatch.setattr(subprocess, "run", run)
    ports = DelegatedCodeEditPorts(onex=tmp_path / "onex", state_root=tmp_path)
    ports.run_check(request, request.checks[0])
    assert run.call_args.kwargs["timeout"] == (61 if override is None else override)


@pytest.mark.parametrize("wake", [False, True])
def test_agent_message_command_limits_from_store(
    store: LimitsStore, wake: bool, tmp_path: Path
) -> None:
    from omnimarket.nodes.node_agent_message_client_effect import (
        agent_wake_settings as wake_settings,
    )
    from omnimarket.nodes.node_agent_message_client_effect import (
        concord_relay_settings as relay,
    )
    from omnimarket.nodes.node_agent_message_client_effect.handlers.handler_agent_wake import (
        AgentWakeRefusalError,
    )
    from omnimarket.nodes.node_agent_message_client_effect.handlers.handler_concord_relay import (
        ConcordRelayRefusalError,
    )

    overlay = tmp_path / "settings.yaml"
    if wake:
        overlay.write_text("turn_timeout_seconds: 999\n")
        assert wake_settings.load_agent_wake_config(overlay).turn_timeout_seconds == 63
        assert wake_settings.load_agent_wake_config(None).turn_timeout_seconds == 63
        store.records.pop("agent_wake_command_limits")
        with pytest.raises(AgentWakeRefusalError, match="LIMITS_UNREAD"):
            wake_settings.load_agent_wake_config(None)
    else:
        overlay.write_text("command_timeout_seconds: 999\n")
        assert relay.load_concord_relay_config(overlay).command_timeout_seconds == 62
        assert relay.load_concord_relay_config(None).command_timeout_seconds == 62
        store.records.pop("concord_command_limits")
        with pytest.raises(ConcordRelayRefusalError, match="LIMITS_UNREAD"):
            relay.load_concord_relay_config(None)


@pytest.mark.parametrize(
    "record",
    [
        "hourly_tick_command_limits",
        "patch_dispatch_command_limits",
        "registry_units_command_limits",
        "silent_alarm_command_limits",
        "lane_dispatch_command_limits",
    ],
)
def test_local_runtime_command_limits_from_store(
    store: LimitsStore,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    record: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from omnimarket.nodes.node_host_installer_registry_units import (
        runtime_registry_units_cli as units,
    )
    from omnimarket.nodes.node_hourly_tick_effect import runtime_hourly_tick_cli as tick
    from omnimarket.nodes.node_lane_dispatch_effect import (
        runtime_lane_dispatch_cli as lane,
    )
    from omnimarket.nodes.node_patch_apply_dispatch_effect import (
        runtime_patch_apply_dispatch_cli as patch,
    )
    from omnimarket.nodes.node_silent_failure_alarm_effect import (
        runtime_silent_failure_alarm as alarm,
    )
    from omnimarket.nodes.node_silent_failure_alarm_effect.models import (
        ModelSilentFailureAlarmOptions,
    )

    request = Mock(record_json="[{}, {}]")
    request.model_dump_json.return_value = "{}"
    monkeypatch.setattr(ModelSilentFailureAlarmOptions, "from_environment", Mock())
    monkeypatch.setattr(
        lane,
        "load_dispatch_overlay",
        Mock(
            return_value=Mock(
                kafka_bootstrap=None, event_bus="inmemory", command_timeout_s=7
            )
        ),
    )
    commands: dict[
        str, tuple[ModuleType, Callable[..., object], tuple[object, ...]]
    ] = {
        "hourly_tick_command_limits": (tick, tick.dispatch, (request, tmp_path)),
        "patch_dispatch_command_limits": (patch, patch.dispatch, (request,)),
        "registry_units_command_limits": (units, units.run_request, (request,)),
        "silent_alarm_command_limits": (alarm, alarm.main, (["--dry-run"],)),
        "lane_dispatch_command_limits": (lane, lane.dispatch, (request,)),
    }
    module, method, args = commands[record]
    runtime = Mock(side_effect=TimeoutError("controlled"))
    monkeypatch.setattr(module, "RuntimeLocal", runtime)
    with pytest.raises(TimeoutError, match="controlled"):
        method(*args)
    if module is lane:
        assert runtime.call_args.kwargs["timeout"] == 2 * 7 * 4 + 17
        request.record_json = "[]"
        with pytest.raises(TimeoutError, match="controlled"):
            method(*args)
        assert runtime.call_args.kwargs["timeout"] == 64
    else:
        assert runtime.call_args.kwargs["timeout"] == RECORDS[record]["timeout_s"]
    runtime.reset_mock()
    store.records.pop(record)
    if module is alarm:
        with pytest.raises(SystemExit):
            method(*args)
        assert f"LIMITS_UNREAD: record={record}" in capsys.readouterr().err
    else:
        with pytest.raises(operating_limits.LimitsUnreadError, match=record):
            method(*args)
    runtime.assert_not_called()


def test_architecture_discovery_command_limits_from_store(
    store: LimitsStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from omnimarket.nodes.node_architecture_discovery_orchestrator import (
        runtime_architecture_discovery_cli as cli,
    )

    call = Mock(return_value=None)
    monkeypatch.setattr(cli, "publish_and_poll", call)
    monkeypatch.setattr(cli, "resolve_dialable_broker", Mock())
    monkeypatch.setattr(
        cli,
        "load_contract",
        Mock(return_value=Mock(runtime_dispatch={"command_topic": "example"})),
    )
    overlay = tmp_path / "overlay.yaml"
    overlay.write_text(
        "substrate_probe_url: https://example.test\nregistry_dir: /opt/registry\n"
    )
    args = [
        "--date",
        "2026-01-01",
        "--overlay",
        str(overlay),
        "--workspace",
        str(tmp_path),
    ]
    with pytest.raises(TimeoutError):
        cli.main(args)
    assert call.call_args.kwargs["timeout"] == 70
    store.records.pop("architecture_discovery_command_limits")
    with pytest.raises(SystemExit):
        cli.main(args)
    assert "LIMITS_UNREAD" in capsys.readouterr().err
    call.assert_called_once()


def test_integration_runner_command_limits_from_store(
    store: LimitsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_integration_test_runner.handlers import (
        handler_integration_test_runner as module,
    )
    from omnimarket.nodes.node_integration_test_runner.handlers.handler_integration_test_runner import (
        HandlerIntegrationTestRunner,
    )
    from omnimarket.nodes.node_integration_test_runner.models.model_test_runner_request import (
        ModelIntegrationTestRunnerRequest,
    )
    from omnimarket.nodes.node_integration_test_runner.models.model_test_runner_result import (
        EnumTestRunStatus,
        ModelNodeTestResult,
    )

    monkeypatch.setattr(
        module,
        "discover_node_test_modules",
        Mock(return_value=[Mock(node_name="node_example")]),
    )
    run = Mock(
        return_value=ModelNodeTestResult(
            node_name="node_example",
            test_module="tests.example",
            total=1,
            passed=1,
            failed=0,
            errored=0,
            status=EnumTestRunStatus.PASS,
        )
    )
    monkeypatch.setattr(module, "run_node_tests", run)
    request = ModelIntegrationTestRunnerRequest()
    HandlerIntegrationTestRunner().handle(request)
    assert run.call_args.kwargs["timeout_s"] == 71
    from omnimarket.nodes.node_integration_test_runner import pytest_runner as runner

    main = Mock(return_value=pytest.ExitCode.USAGE_ERROR)
    monkeypatch.setattr(runner, "pytest", Mock(main=main))
    monkeypatch.setattr(runner, "build_conftest_plugin_for_profile", Mock())
    mapping = Mock(node_name="node_example", test_module_path="tests.example")
    result = runner.run_node_tests(mapping, request.profile)
    assert "--timeout=71" in main.call_args.kwargs["args"]
    assert "--session-timeout=71" in main.call_args.kwargs["args"]
    assert result.status == EnumTestRunStatus.ERROR

    store.records.pop("integration_test_command_limits")
    with pytest.raises(
        operating_limits.LimitsUnreadError, match="integration_test_command_limits"
    ):
        HandlerIntegrationTestRunner().handle(request)
    run.assert_called_once()


# An install ships its own settings record. It is read only by a process that names no settings store.


# taken at import, before the suite stands its own limits store in for every test
_PROCESS_STORE = operating_limits._process_store


def _no_store(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(operating_limits, "_process_store", lambda **_: None)


def _host(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """The process's real store choice, on a host that declares no store and no overlay root."""
    monkeypatch.setattr(operating_limits, "_process_store", _PROCESS_STORE)
    for name in tuple(os.environ):
        if name.startswith("ONEX_SETTINGS_STORE") or name in (
            "OMNIBASE_PATH",
            "ONEX_SKILL_OVERLAY_ROOTS",
        ):
            monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", str(root / "home"))
    monkeypatch.setenv("OMNI_HOME", str(root / "registry"))


def test_store_choice_command_limits_from_store_refuses_on_a_lab_host(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The overlay clone beside the registry root names the lab's store; no shipped value stands in for it."""
    clone = contract_config()["canonical_clone_relpaths"][0]
    loader = tmp_path / clone / "node_overlay_store_load_effect"
    loader.mkdir(parents=True)
    (loader / "overlay.yaml").write_text(
        "bus: inmemory\nloaded_by: test\n", encoding="utf-8"
    )
    _host(monkeypatch, tmp_path)
    # The store read is real. An empty topic is listened to for the whole declared
    # longest window, so only the two window lengths are shortened here.
    declared = setting_runtime._contract()
    short = {"read_window_s": 0.05, "read_max_window_s": 0.2}
    monkeypatch.setattr(
        setting_runtime,
        "_contract",
        lambda: {**declared, "config": {**declared["config"], **short}},
    )
    with pytest.raises(operating_limits.LimitsUnreadError, match="holds no record"):
        operating_limits.read_limits("login_command_limits", ModelCommandTimeout)


def test_store_choice_command_limits_from_store_serves_an_install(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A host with no overlay clone names no store, so the install's own record answers."""
    _ship(
        monkeypatch,
        tmp_path / "record.yaml",
        "records:\n  login_command_limits:\n"
        "    timeout_s: {value: 73.0, runs: not measured}\n",
    )
    _host(monkeypatch, tmp_path)
    read = operating_limits.read_limits("login_command_limits", ModelCommandTimeout)
    assert read.timeout_s == 73.0


def _record_at(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    monkeypatch.setattr(HandlerLimitsRecord, "record_path", staticmethod(lambda: path))


def _ship(monkeypatch: pytest.MonkeyPatch, path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    _record_at(monkeypatch, path)


def test_install_record_command_limits_from_store_covers_every_field() -> None:
    """Every command record ships every field, each with a run count or the words not measured."""
    specs = {spec.overlay_id: spec for spec in load_settable_settings(contract())}
    shipped = yaml.safe_load(
        HandlerLimitsRecord.record_path().read_text(encoding="utf-8")
    )["records"]
    assert set(shipped) == set(RECORDS)
    for record, fields in shipped.items():
        model = _document_model(specs[record])
        assert set(fields) == set(model.model_fields), record
        model.model_validate({key: entry["value"] for key, entry in fields.items()})
        for key, entry in fields.items():
            runs = entry["runs"]
            assert runs == "not measured" or (type(runs) is int and runs > 0), key


def test_install_record_command_limits_from_store_serves_an_install_with_no_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The value comes from the shipped file: a changed file changes the answer."""
    _no_store(monkeypatch)
    for value in (71.0, 72.0):
        _ship(
            monkeypatch,
            tmp_path / "record.yaml",
            "records:\n  login_command_limits:\n"
            f"    timeout_s: {{value: {value}, runs: not measured}}\n",
        )
        read = operating_limits.read_limits("login_command_limits", ModelCommandTimeout)
        assert read.timeout_s == value


@pytest.mark.parametrize("text", [None, "records: [", "records: 3\n", ""])
def test_install_record_command_limits_from_store_removed_names_the_restore(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, text: str | None
) -> None:
    _no_store(monkeypatch)
    path = tmp_path / "record.yaml"
    if text is None:
        _record_at(monkeypatch, path)
    else:
        _ship(monkeypatch, path, text)
    with pytest.raises(operating_limits.LimitsUnreadError) as caught:
        operating_limits.read_limits("login_command_limits", ModelCommandTimeout)
    said = str(caught.value)
    assert "record=login_command_limits keys=timeout_s" in said
    assert str(path) in said
    assert "uv tool install --reinstall" in said


def test_install_record_command_limits_from_store_never_fills_a_declared_store(
    store: LimitsStore,
) -> None:
    """A record missing from a declared store refuses, whatever the install ships."""
    store.records.pop("login_command_limits")
    with pytest.raises(operating_limits.LimitsUnreadError, match="holds no record"):
        operating_limits.read_limits("login_command_limits", ModelCommandTimeout)


def test_install_record_command_limits_from_store_has_no_other_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _no_store(monkeypatch)
    with pytest.raises(
        operating_limits.LimitsUnreadError, match="no settings store is declared"
    ):
        operating_limits.read_limits("sprint_closer_limits", ModelCommandTimeout)


def test_run_count_command_limits_from_store_counts_each_field(
    store: LimitsStore,
) -> None:
    for _ in range(2):
        operating_limits.read_limits(
            "delegation_hook_limits", ModelDelegationHookLimits
        )
    assert HandlerLimitsRecord.counts() == {
        ("delegation_hook_limits", "grace_s"): 2,
        ("delegation_hook_limits", "timeout_s"): 2,
    }


def test_run_count_command_limits_from_store_never_refuses_a_command(
    store: LimitsStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    blocked = tmp_path / "file"
    blocked.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        HandlerLimitsRecord,
        "count_path",
        staticmethod(lambda: blocked / "runs.sqlite"),
    )
    read = operating_limits.read_limits("login_command_limits", ModelCommandTimeout)
    assert read.timeout_s == 48
