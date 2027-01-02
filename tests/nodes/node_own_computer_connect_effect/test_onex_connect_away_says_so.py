# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC5: a computer that is away is not offered, and a task that needed it says so plainly (OMN-28703)."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import threading
import time
import uuid
from collections.abc import Callable
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any

import httpcore
import httpx
import pytest
from click.testing import CliRunner
from omnibase_core.enums.enum_core_error_code import EnumCoreErrorCode
from omnibase_core.errors.model_onex_error import ModelOnexError
from omnibase_infra.gateway.client.store_gateway_credential import (
    StoreGatewayCredential,
)
from omnibase_infra.nodes.node_bus_forwarder_effect.models.model_gateway_https_ingest_config import (
    ModelGatewayHttpsIngestConfig,
)

from omnimarket.cli.cli_cloud import cloud_group
from omnimarket.cloud.model_cloud_delegation import ModelCloudDelegationReceipt
from omnimarket.nodes.node_own_computer_connect_effect.handlers import (
    handler_own_computer_cli,
)
from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_computer_cli import (
    choose_own_computer,
)
from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_computer_state import (
    OwnComputerRecord,
    told_plainly,
)
from tests.nodes.node_own_computer_connect_effect.conftest import (
    Computer,
    Terminal,
)
from tests.nodes.node_own_computer_connect_effect.stand_ins import (
    StandInCloud,
    StandInModelServer,
    until,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]


def _words(computer: Computer) -> str:
    from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_computer_state import (
        own_computer_words,
    )

    return own_computer_words(computer.record())


@pytest.mark.parametrize("how", ["ctrl_c", "closed_terminal", "disconnect", "sign_out"])
def test_onex_connect_away_says_so_after_every_way_to_end_it(
    computer: Computer, cloud: StandInCloud, how: str
) -> None:
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        window = Terminal("connect")
        assert window.reads("Connect?"), window.said
        window.types("y\n")
        assert window.reads("can answer with"), window.said
        assert cloud.offered() == ["m"]
        if how == "ctrl_c":
            window.types("\x03")
        elif how == "closed_terminal":
            window.close_window()
        elif how == "disconnect":
            other = Terminal("disconnect", terminal=False)
            assert other.ends() == 0, other.said
        else:
            other = Terminal(group="logout", terminal=False)
            assert other.ends() == 0, other.said
        window.process.wait(30)
    assert cloud.offered() == []
    assert cloud.story[-1] == ("revoke" if how == "sign_out" else "detach")
    # A sign-out detaches first, while the last token still opens the door.
    assert cloud.story.count("detach") == 2
    assert all(h.status == 200 for h in cloud.heard_at("detach"))
    assert computer.state() == "not_connected"


def test_onex_connect_away_says_so_when_the_model_hangs_and_the_person_leaves(
    computer: Computer, cloud: StandInCloud
) -> None:
    with StandInModelServer(["m"]) as server:
        server.chat = "hang"
        computer.save_server("mine", server.url, ["m"])
        window = Terminal("connect")
        assert window.reads("Connect?"), window.said
        window.types("y\n")
        assert window.reads("can answer with"), window.said
        cloud.send_task(computer.name, timeout=60)
        assert until(server.asked_now)
        window.types("\x03")
        assert window.ends(12) == 0, window.said
        server.free.set()
    assert cloud.offered() == [], (cloud.story, window.said)


def test_onex_connect_away_says_so_while_the_server_is_stopped_and_comes_back(
    computer: Computer, cloud: StandInCloud
) -> None:
    server = StandInModelServer(["m"])
    server.start()
    computer.save_server("mine", server.url, ["m"])
    computer.connect()
    server.stop()
    assert until(lambda: computer.state() == "not_connected")
    assert cloud.offered() == []
    assert "mine does not answer" in _words(computer)
    server.start()
    try:
        assert until(lambda: computer.state() == "connected")
        assert cloud.offered() == ["m"]
    finally:
        server.stop()


def test_onex_connect_away_says_so_when_the_cloud_refuses_the_sign_in_for_good(
    computer: Computer, cloud: StandInCloud
) -> None:
    # Asked for again after 6 of these seconds, so that 3 are left for the detach.
    cloud.attach_token_seconds = 9
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        run = computer.connect()
        cloud.realm_refuses = True
        cloud.sign_ins.clear()
        assert run.ended().reason == "sign_in_ended"
    assert "run onex --dev login" in _words(computer)
    assert cloud.offered() == []


def test_onex_connect_away_says_so_while_the_cloud_is_out_of_reach(
    computer: Computer, cloud: StandInCloud
) -> None:
    cloud.refuse["gateway-token"] = 503
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect(wait=False)
        assert until(lambda: len(cloud.heard_at("gateway-token")) >= 5)
        assert computer.state() != "connected"
        assert until(lambda: "did not take the connection" in _words(computer))
        tries = [h.at for h in cloud.heard_at("gateway-token")]
        waits = [b - a for a, b in pairwise(tries)]
        # Each wait is longer than the one before, up to the longest one.
        assert waits[0] >= 0.2
        assert waits[1] >= 0.4
        assert all(0.8 <= wait < 3 for wait in waits[2:4])
        del cloud.refuse["gateway-token"]
        assert until(lambda: computer.state() == "connected")


def test_onex_connect_away_says_so_waits_5_to_60_seconds_as_declared() -> None:
    from omnimarket.models.model_own_computer import (
        ModelOwnComputerSettings,
    )

    declared = ModelOwnComputerSettings.model_validate({})
    assert (declared.retry_seconds, declared.retry_max_seconds) == (5, 60)
    assert declared.server_check_seconds == 15


@pytest.mark.parametrize("trouble", ["hang", "half"])
def test_onex_connect_away_says_so_for_a_server_that_hangs_and_takes_the_next_task(
    computer: Computer, cloud: StandInCloud, trouble: str
) -> None:
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        server.chat = trouble
        stuck = cloud.send_task(computer.name, timeout=2)
        assert until(server.asked_now)
        server.chat = "good"
        following = cloud.send_task(computer.name)
        assert until(lambda: cloud.answer_to(following))
        assert until(lambda: cloud.answer_to(stuck), 6)
        server.free.set()
        answer = cloud.answer_to(stuck)
        assert answer is not None
        assert answer["error_message"].endswith("gave no usable answer to this task.")
        assert computer.state() == "connected"


def test_onex_connect_away_says_so_and_leaves_a_task_the_cloud_has_ended(
    computer: Computer, cloud: StandInCloud
) -> None:
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        run = computer.connect()
        run.stop()
        run.ended()
        old = cloud.send_task(
            computer.name, timeout=5, sent=datetime.now(UTC) - timedelta(seconds=30)
        )
        computer.connect()
        new = cloud.send_task(computer.name)
        assert until(lambda: cloud.answer_to(new))
        assert cloud.answer_to(old) is None
        assert len(server.asked()) == 1


@pytest.mark.parametrize("cloud_ahead", [-45, 45], ids=["fast_clock", "slow_clock"])
def test_onex_connect_away_says_so_by_the_clock_of_the_cloud(
    computer: Computer, cloud: StandInCloud, cloud_ahead: int
) -> None:
    """This computer's clock is 45 seconds wrong: a task of 30 seconds is still answered, and one the
    cloud has ended is still left."""
    cloud.clock_ahead = timedelta(seconds=cloud_ahead)
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        ended = cloud.send_task(computer.name, sent=cloud.now() - timedelta(seconds=40))
        task = cloud.send_task(computer.name)
        assert until(lambda: cloud.answer_to(task), 10)
        assert cloud.answer_to(ended) is None
        assert len(server.asked()) == 1


def test_onex_connect_away_says_so_not_after_the_clock_is_put_right(
    computer: Computer, cloud: StandInCloud
) -> None:
    """The clock was 45 seconds slow at the connect; the next heartbeat brings the time again."""
    cloud.clock_ahead = timedelta(seconds=45)
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        cloud.clock_ahead = timedelta(0)
        beats = len(cloud.heard_at("heartbeat"))
        assert until(lambda: len(cloud.heard_at("heartbeat")) >= beats + 2, 10)
        task = cloud.send_task(computer.name)
        assert until(lambda: cloud.answer_to(task), 10)


def test_onex_connect_away_says_so_not_by_the_old_time_of_an_ended_session(
    computer: Computer, cloud: StandInCloud
) -> None:
    """That time is an hour back: a task the cloud has ended would count as a new one."""
    cloud.ends_sessions = True
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        assert until(lambda: len(cloud.heard_at("heartbeat")) >= 2, 10)
        cloud.send_task(computer.name, sent=cloud.now() - timedelta(seconds=40))
        task = cloud.send_task(computer.name)
        assert until(lambda: cloud.answer_to(task), 10)
        assert len(server.asked()) == 1


@pytest.mark.parametrize("wrong", [-45, -0.2, 0, 0.2, 45])
def test_onex_connect_away_says_so_by_a_time_within_the_length_of_the_call(
    wrong: float,
) -> None:
    """A right clock stays as it is. One that is clearly wrong is not set behind the cloud, as a session
    would then be renewed too late."""
    from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_computer_connect import (
        cloud_ahead_by,
    )

    cloud_time = datetime(2026, 12, 31, 8, 0, 0, tzinfo=UTC)
    here = cloud_time - timedelta(seconds=wrong)
    there, back = timedelta(seconds=0.3), timedelta(seconds=0.5)
    ahead = cloud_ahead_by(cloud_time, asked_at=here - there, heard_at=here + back)
    if wrong == 0:
        assert ahead == timedelta(0)
    error = here + ahead - cloud_time
    assert abs(error) <= there + back
    if abs(wrong) == 45:
        assert error >= timedelta(0)


def test_onex_connect_away_says_so_not_when_a_slow_clock_hides_the_renewal(
    computer: Computer, cloud: StandInCloud
) -> None:
    """By this computer's clock the renewal is 45 seconds away; by the cloud's the session ends first."""
    cloud.clock_ahead = timedelta(seconds=45)
    cloud.session_seconds = 4
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        run = computer.connect()
        # The cloud counts an attach before onex has its answer. The detach of the session before it shows
        # that onex knows the new one.
        assert until(
            lambda: cloud.story.count("attach 1") >= 3 and cloud.story[-1] == "detach",
            20,
        )
        run.stop()
        run.ended()
    assert cloud.too_late == 0
    assert cloud.offered() == []


@pytest.mark.parametrize("change", ["removed", "moved"])
def test_onex_connect_away_says_so_when_the_saved_server_is_changed(
    computer: Computer, cloud: StandInCloud, change: str
) -> None:
    from omnimarket.nodes.node_model_setup_effect.connection_storage import (
        remove_named_connection,
    )

    with StandInModelServer(["m"]) as server, StandInModelServer(["m"]) as other:
        computer.save_server("mine", server.url, ["m"])
        run = computer.connect()
        if change == "removed":
            remove_named_connection("mine", db_path=computer.store)
        else:
            computer.save_server("mine", other.url, ["m"])
        assert run.ended().reason == "server_changed"
        assert other.heard == []
    assert cloud.offered() == []
    assert "mine was changed or removed" in _words(computer)


class _Gateway:
    """Answers the CLI's three calls with one ended task."""

    receipt_body: dict[str, Any]

    def __init__(self, **_: object) -> None:
        pass

    def __enter__(self) -> _Gateway:
        return self

    def __exit__(self, *_: object) -> None:
        pass

    def submit(self, **_: object) -> Any:
        from omnimarket.cloud.model_cloud_delegation import ModelCloudDelegationAck

        return ModelCloudDelegationAck(
            **{
                k: self.receipt_body[k]
                for k in ("workflow_id", "correlation_id", "workflow_type", "status")
            },
            envelope_id=uuid.uuid4(),
        )

    def poll_until_terminal(self, *_: object, **__: object) -> Any:
        return self.receipt("")

    def receipt(self, _: str, **__: object) -> Any:
        from omnimarket.cloud.model_cloud_delegation import ModelCloudDelegationReceipt

        return ModelCloudDelegationReceipt.model_validate(self.receipt_body)


@pytest.mark.parametrize(
    "words", [["delegate", "a task"], ["delegate", "a task", "--json"], ["receipt"]]
)
@pytest.mark.parametrize(
    ("ended", "sentence"),
    [
        (
            {"status": "failed", "terminal_failure_reason": "own-machine-offline"},
            "Your connected computer was away, so its model did not answer this task.",
        ),
        (
            {
                "status": "failed",
                "terminal_failure_code": "own-machine-timeout",
                "terminal_failure_reason": "all tiers failed: own-machine-timeout",
            },
            "Your connected computer did not answer this task in time.",
        ),
        (
            {"status": "failed", "terminal_failure_reason": "own-machine-failed"},
            "Your connected computer gave no usable answer to this task.",
        ),
        (
            {
                "status": "failed",
                "terminal_failure_reason": "own-machine-tenant-refused",
            },
            "The cloud did not accept your connected computer for this task. Connect it again.",
        ),
        (
            {
                "status": "completed",
                "result_content": "Paris",
                "own_machine_away": "The connected machine 'onex-1' was away when this request was routed, so another model answers it.",
            },
            "Your connected computer was away, so another model answered this task.",
        ),
        (
            {
                "status": "failed",
                "terminal_failure_code": "ONEX_MARKET_CUSTOMER_PROVIDER_KEY_ABSENT",
                "terminal_failure_reason": "no provider key is registered for this tenant. "
                "Register a provider key and retry. Own machine away: The connected machine was "
                "away when this request was routed.",
            },
            "Your connected computer was away, and this task failed.",
        ),
        (
            {
                "status": "failed",
                "terminal_failure_reason": "broken Own machine away: The connected machine "
                "'onex-1' was away when this request was routed, so it went to another model.",
            },
            "Your connected computer was away, and this task failed.",
        ),
        (  # a model answered, and the quality check refused the answer
            {
                "status": "failed",
                "result_content": "Paris",
                "terminal_failure_reason": "broken: the answer is too short. Own machine away: "
                "The connected machine 'onex-1' was away when this request was routed, so it "
                "went to another model.",
            },
            "Your connected computer was away, and this task failed.",
        ),
        (
            {
                "status": "completed",
                "result_content": "Paris",
                "answering_backend": "customer_local",
                "target_runtime_id": "onex-1",
            },
            "Another computer of this account answered this task.",
        ),
    ],
)
def test_onex_connect_away_says_so_in_one_sentence_for_a_task(
    computer: Computer,
    cloud: StandInCloud,
    tmp_path: Path,
    ended: dict[str, Any],
    sentence: str,
    words: list[str],
) -> None:
    now = datetime.now(UTC).isoformat()
    run = str(uuid.uuid4())
    _Gateway.receipt_body = {
        "workflow_id": run,
        "tenant_id": str(cloud.tenant),
        "correlation_id": str(uuid.uuid4()),
        "workflow_type": "delegation",
        "submitted_at": now,
        "completed_at": now,
        "terminal_model_used": "m",
        "terminal_total_tokens": 1,
        "terminal_latency_ms": 1,
        "result_content": None,
        "event_count": 1,
        "projection_row_hash": "a",
        "terminal_event_hash": "b",
        "verifier": "v",
        **ended,
    }
    StoreGatewayCredential(onex_home=computer.onex).save_api_key(
        tenant_slug="stand-in-account",
        api_key="_".join(("onxk", "stand", "in")),
        base_url=cloud.url,
    )
    asked = [*words, run] if words == ["receipt"] else words
    said = CliRunner().invoke(
        cloud_group,
        [*asked, "--output-dir", str(tmp_path / "runs")],
        obj={"transport_factory": _Gateway},
    )
    assert " ".join(said.output.split()).count(sentence) == 1, said.output
    shown = said.output
    if "--json" in words:
        printed = json.loads(said.stdout.strip().splitlines()[-1])
        printed.pop("failure_code")  # the one field for programs, not for people
        shown = json.dumps(printed)
    assert "own-machine" not in shown
    assert "onex-1" not in shown
    if words == [
        "delegate",
        "a task",
    ]:  # the cause and the next step stay beside that sentence
        reason = str(ended.get("terminal_failure_reason", ""))
        for cause in ("Register a provider key and retry.", "broken"):
            assert (cause in reason) == (cause in shown), shown


def test_onex_connect_away_says_so_and_never_guesses_another_computer(
    computer: Computer,
) -> None:
    """The file with this computer's name is damaged, so whose answer it was is unknown."""
    from omnimarket.cloud.model_cloud_delegation import ModelCloudDelegationReceipt
    from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_computer_state import (
        own_computer_lines,
    )

    receipt = ModelCloudDelegationReceipt.model_construct(
        target_runtime_id="onex-1111111111111111",
        own_machine_away=None,
        **dict.fromkeys(
            (
                "terminal_failure_code",
                "terminal_failure_class",
                "terminal_failure_reason",
                "terminal_remediation",
            )
        ),
    )
    assert own_computer_lines(receipt, computer.onex) == (
        "Another computer of this account answered this task.",
    )
    computer.onex.mkdir(parents=True, exist_ok=True)
    (computer.onex / "own-computer.json").write_text("{", encoding="utf-8")
    assert own_computer_lines(receipt, computer.onex) == ()


def test_onex_connect_away_says_so_not_while_the_server_is_busy_with_a_task(
    computer: Computer, cloud: StandInCloud
) -> None:
    """The server answers one request at a time, so its list waits until the task is done."""
    with StandInModelServer(["m"]) as server:
        server.one_at_a_time = True
        computer.save_server("mine", server.url, ["m"])
        computer.connect(server_check_timeout_seconds=0.4, missed_lists=1)
        server.chat_seconds = 4
        task = cloud.send_task(computer.name)
        assert until(lambda: cloud.answer_to(task), 12)
        answer = cloud.answer_to(task)
        assert answer is not None
        assert answer["content"] == "Paris"
        assert computer.state() == "connected"
    assert cloud.story == ["attach 0", "detach", "attach 1"]


def test_onex_connect_away_says_so_not_when_a_busy_server_is_attached_again(
    computer: Computer, cloud: StandInCloud
) -> None:
    """The session is renewed in the middle of a task: the busy server stays announced."""
    cloud.session_seconds = 3
    with StandInModelServer(["m"]) as server:
        server.one_at_a_time = True
        computer.save_server("mine", server.url, ["m"])
        computer.connect(server_check_timeout_seconds=0.4)
        server.chat_seconds = 8
        task = cloud.send_task(computer.name)
        assert until(lambda: cloud.story.count("attach 1") >= 2, 6), cloud.story
        assert cloud.answer_to(task) is None
        assert until(lambda: cloud.answer_to(task), 15)
        assert computer.state() == "connected"
    # A connection that was cut starts again with a session that names no model.
    assert cloud.story.count("attach 0") == 1


def test_onex_connect_away_says_so_after_missed_lists_in_a_row_without_a_task(
    computer: Computer, cloud: StandInCloud
) -> None:
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect(missed_lists=3)
        asked = len(server.heard)
        server.lists = False
        assert until(lambda: computer.state() == "not_connected")
        assert len(server.heard) - asked >= 3
        assert cloud.offered() == []
        assert "mine is running but did not list its models" in _words(computer)
        server.lists = True
        assert until(lambda: computer.state() == "connected")


def test_onex_connect_away_says_so_when_the_server_stops_during_a_task(
    computer: Computer, cloud: StandInCloud
) -> None:
    server = StandInModelServer(["m"])
    server.start()
    server.chat = "hang"
    computer.save_server("mine", server.url, ["m"])
    computer.connect(missed_lists=1000)
    task = cloud.send_task(computer.name)
    assert until(server.asked_now)
    server.stop()
    assert until(lambda: computer.state() == "not_connected", 8)
    assert cloud.offered() == []
    assert "mine does not answer" in _words(computer)
    # The task was not lost without a word.
    answer = cloud.answer_to(task)
    assert answer is not None
    assert answer["error_message"].endswith("gave no usable answer to this task.")


@pytest.mark.parametrize("late", [False, True])
def test_onex_connect_away_says_so_not_while_a_task_runs_and_new_calls_are_refused(
    computer: Computer, cloud: StandInCloud, late: bool
) -> None:
    """Some servers take one call at a time and refuse the next: the running task is finished. Also when
    the cloud takes its answer some looks at the server later."""
    server = StandInModelServer(["m"])
    server.start()
    server.chat_seconds = 3
    computer.save_server("mine", server.url, ["m"])
    computer.connect()
    task = cloud.send_task(computer.name)
    assert until(server.asked_now)
    server.refuse_new_calls()
    if late:
        before = len(cloud.heard_at("batch-ingest"))
        cloud.refuse["batch-ingest"] = 503
        assert until(lambda: len(cloud.heard_at("batch-ingest")) > before, 10)
        time.sleep(1)
        del cloud.refuse["batch-ingest"]
    assert until(lambda: cloud.answer_to(task), 15)
    answer = cloud.answer_to(task)
    assert answer is not None
    assert answer["content"] == "Paris"
    # With no task left, a refused call is a stopped server.
    assert until(lambda: "mine does not answer" in _words(computer))
    assert cloud.offered() == []


def test_onex_connect_away_says_so_when_it_is_disconnected_during_the_first_check(
    computer: Computer, cloud: StandInCloud
) -> None:
    with StandInModelServer(["m"]) as server:
        server.list_seconds = 6
        computer.save_server("mine", server.url, ["m"])
        window = Terminal("connect")
        assert window.reads("Connect?"), window.said
        window.types("y\n")
        assert window.reads("is connecting to cloud dev"), window.said
        assert until(server.listing.is_set)
        other = CliRunner().invoke(cloud_group, ["disconnect"])
        assert other.exit_code == 0, other.output
        assert "This computer is not connected to the cloud." in other.output
        assert window.ends(20) == 0, window.said
    assert cloud.heard == []
    assert computer.state() == "not_connected"


def test_onex_connect_away_says_so_when_it_is_disconnected_as_soon_as_the_lock_is_taken(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The state file still names the run before: the new run is the one that must end."""
    from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_computer_state import (
        OwnComputerRecord,
        disconnect_own_computer,
    )

    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        first = computer.connect()
        first.stop()
        first.ended()
        write = OwnComputerRecord.write

        def slow(self: OwnComputerRecord, record: Any) -> None:
            if record.state == "connecting":
                time.sleep(1)
            write(self, record)

        monkeypatch.setattr(OwnComputerRecord, "write", slow)
        again = computer.connect(wait=False)
        assert until(OwnComputerRecord(computer.onex).held)
        assert disconnect_own_computer(computer.onex) is True
        assert again.ended().reason == "disconnected"
    assert computer.state() == "not_connected"


MAY_COUNT = "it may count this computer as connected for up to 900 seconds"


@pytest.mark.parametrize("how", ["ctrl_c", "disconnect"])
def test_onex_connect_away_says_so_when_the_cloud_did_not_confirm_the_disconnect(
    computer: Computer, cloud: StandInCloud, how: str
) -> None:
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        window = Terminal("connect")
        assert window.reads("Connect?"), window.said
        window.types("y\n")
        assert window.reads("can answer with"), window.said
        cloud.refuse["detach"] = 503
        if how == "ctrl_c":
            window.types("\x03")
        else:
            other = Terminal("disconnect", terminal=False)
            assert other.ends() == 1, other.said
            assert MAY_COUNT in " ".join(other.said.split())
        assert window.ends() == 1, window.said
        assert MAY_COUNT in " ".join(window.said.split())
        assert cloud.offered() == ["m"]
        assert MAY_COUNT in CliRunner().invoke(cloud_group, ["status"]).output
        # After that time the plain sentence is true again.
        path = computer.onex / "own-computer.json"
        kept = json.loads(path.read_text())
        assert len(kept["sessions"]) == 1
        for session, until_when in kept["sessions"].items():
            left = datetime.fromisoformat(until_when) - datetime.now(UTC)
            assert timedelta(seconds=800) < left <= timedelta(seconds=900)
            kept["sessions"][session] = datetime.now(UTC).isoformat()
        noted = path.read_text()
        path.write_text(json.dumps(kept))
        assert _words(computer) == "This computer is not connected to the cloud."
        # A new connection detaches the session that was left, and so clears the note.
        path.write_text(noted)
        del cloud.refuse["detach"]
        run = computer.connect()
        run.stop()
        run.ended()
        assert cloud.offered() == []
        assert _words(computer) == "This computer is not connected to the cloud."


def test_onex_connect_away_says_so_when_the_detach_gets_no_answer_in_time(
    computer: Computer, cloud: StandInCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    free = threading.Event()
    answer = StandInCloud.answer

    def silent(self: StandInCloud, method: str, path: str, *rest: Any) -> Any:
        if path.endswith("/detach") and self.offered():
            free.wait(20)
        return answer(self, method, path, *rest)

    monkeypatch.setattr(StandInCloud, "answer", silent)
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        run = computer.connect(detach_seconds=0.5)
        run.stop()
        run.ended()
        assert MAY_COUNT in _words(computer)
        free.set()


@pytest.mark.parametrize("who", ["another_person", "another_account"])
def test_onex_connect_away_says_so_when_another_account_is_signed_in(
    computer: Computer, cloud: StandInCloud, who: str
) -> None:
    """The yes was for one account: a person or an account that changed ends the connection."""
    cloud.attach_token_seconds = 6
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        run = computer.connect()
        if who == "another_person":
            computer.sign_in(subject="person-2")
        else:
            cloud.tenant = uuid.uuid4()
        assert run.ended().reason == "other_account"
    assert cloud.offered() == []
    assert "another account is signed in now" in _words(computer)


def test_onex_connect_away_says_so_not_for_a_look_that_began_during_a_task(
    computer: Computer, cloud: StandInCloud
) -> None:
    """The task ends before the look does: that look says nothing about a server that is free."""
    with StandInModelServer(["m"]) as server:
        server.chat_seconds = 1
        computer.save_server("mine", server.url, ["m"])
        computer.connect(missed_lists=1, server_check_timeout_seconds=5)
        task = cloud.send_task(computer.name)
        assert until(server.asked_now)
        server.lists, server.list_seconds = False, 2
        assert until(lambda: cloud.answer_to(task))
        assert until(lambda: cloud.offered() == [])
        assert len([h for h in server.heard if h.status == 500]) >= 2


def _saved(computer: Computer) -> dict[str, Any]:
    kept: dict[str, Any] = json.loads((computer.onex / "own-computer.json").read_text())
    return kept


def _left(computer: Computer) -> list[float]:
    """For how many seconds each remembered session still counts."""
    return [
        (datetime.fromisoformat(until_when) - datetime.now(UTC)).total_seconds()
        for until_when in _saved(computer)["sessions"].values()
    ]


@pytest.mark.parametrize("detach", ["confirmed", "refused"])
def test_onex_connect_away_says_so_for_every_session_after_a_renewal(
    computer: Computer, cloud: StandInCloud, detach: str
) -> None:
    """The cloud ends no earlier session by itself, and none at all after its end: each one is detached
    while it can be, or its note is kept."""
    cloud.session_seconds = 4
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        run = computer.connect()
        if detach == "refused":
            cloud.refuse["detach"] = 503
        assert until(lambda: cloud.story.count("attach 1") >= 3, 20)
        assert computer.state() == "connected"
        run.stop()
        run.ended()
    if detach == "refused":
        assert len(cloud.offered()) >= 2
        assert MAY_COUNT in _words(computer)
    else:
        assert cloud.too_late == 0
        assert cloud.offered() == []
        assert _words(computer) == "This computer is not connected to the cloud."


def test_onex_connect_away_says_so_not_after_a_renewal_whose_first_detach_failed(
    computer: Computer, cloud: StandInCloud
) -> None:
    """One bad answer of the cloud: the earlier session is detached at a later heartbeat, in time."""
    cloud.session_seconds = 6
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        cloud.refuse["detach"] = 503
        assert until(lambda: len(cloud.offered()) == 2, 20)
        assert until(lambda: cloud.heard_at("detach")[-1].status == 503)
        del cloud.refuse["detach"]
        assert until(lambda: len(cloud.offered()) == 1, 4)
        assert cloud.too_late == 0


def test_onex_connect_away_says_so_not_for_a_task_the_earlier_session_took(
    computer: Computer, cloud: StandInCloud
) -> None:
    """The task came before the renewal, and its answer goes out after the earlier session is gone."""
    cloud.session_seconds = 5
    with StandInModelServer(["m"]) as server:
        server.chat_seconds = 6
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        first = set(cloud.sessions)
        task = cloud.send_task(computer.name)
        assert until(server.asked_now)
        assert set(cloud.sessions) == first
        assert until(lambda: not first & set(cloud.sessions), 10)
        assert cloud.answer_to(task) is None
        assert until(lambda: cloud.answer_to(task) is not None, 15)
        assert "Paris" in json.dumps(cloud.answer_to(task))
        # Another renewal may be under way by now: two sessions for a moment.
        assert until(lambda: cloud.offered() == ["m"], 5)


@pytest.mark.parametrize("one_at_a_time", [False, True])
def test_onex_connect_away_says_so_not_for_a_task_during_one_bad_answer_of_the_cloud(
    computer: Computer, cloud: StandInCloud, one_at_a_time: bool
) -> None:
    """One 503 to a pull ends the session. The task that runs goes on, and the next session sends its answer.
    The broken session stays until then, as the cloud ends the task when its computer has none."""
    with StandInModelServer(["m"]) as server:
        server.one_at_a_time = one_at_a_time
        server.chat_seconds = 4
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        first = set(cloud.sessions)
        task = cloud.send_task(computer.name)
        assert until(server.asked_now)
        cloud.refuse_once.add("batch-pull")
        assert until(lambda: not first & set(cloud.sessions), 15)
        assert until(lambda: cloud.answer_to(task) is not None, 15)
        assert "Paris" in json.dumps(cloud.answer_to(task))
        assert len(server.asked()) == 1


def test_onex_connect_away_says_so_not_for_a_task_that_waits_when_a_pull_is_refused(
    computer: Computer, cloud: StandInCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cloud has a task for this computer and refuses the pull that would fetch it. onex knows nothing of
    the task, and a detach at that moment would end it."""
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        sent: list[str] = []
        answer = cloud.answer

        def refused_with_a_task(method: str, path: str, *rest: Any) -> Any:
            if "batch-pull" in path and not sent:
                sent.append(cloud.send_task(computer.name))
                return 503, b"{}"
            return answer(method, path, *rest)

        monkeypatch.setattr(cloud, "answer", refused_with_a_task)
        assert until(lambda: bool(sent), 10)
        assert until(lambda: cloud.answer_to(sent[0]) is not None, 15), cloud.story
        assert "Paris" in json.dumps(cloud.answer_to(sent[0]))
        assert len(server.asked()) == 1


def test_onex_connect_away_says_so_when_the_cloud_refuses_each_pull(
    computer: Computer, cloud: StandInCloud
) -> None:
    """No task runs, and the next try fails too: tasks must not wait for a computer that cannot fetch them."""
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        cloud.refuse["batch-pull"] = 503
        assert until(lambda: cloud.offered() == [], 10), cloud.story
        time.sleep(2)
        assert cloud.offered() == []
        del cloud.refuse["batch-pull"]
        assert until(lambda: cloud.offered() == ["m"], 15)


@pytest.mark.parametrize(
    ("fails", "pull_seconds"),
    [("gateway-token", 0.2), ("token", 0.2), ("gateway-token", 4)],
)
def test_onex_connect_away_says_so_when_there_is_no_new_token(
    computer: Computer, cloud: StandInCloud, fails: str, pull_seconds: float
) -> None:
    """The cloud gives no new token, or the sign-in is not renewed, and all else answers. A try then fails
    before it opens a session. The broken one must not stay on offer for that; later all works again.
    With a long pull the heartbeat meets it first, and no pull is made any more that could fail."""
    cloud.attach_token_seconds = 9
    cloud.pull_seconds = pull_seconds
    if fails == "token":
        cloud.sign_in_seconds = 5
        computer.sign_in()
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        cloud.refuse[fails] = 503
        assert until(lambda: computer.state() != "connected", 15), cloud.story
        assert until(lambda: cloud.offered() == [], 5), cloud.story
        time.sleep(2)
        assert cloud.offered() == []
        del cloud.refuse[fails]
        assert until(lambda: cloud.offered() == ["m"], 15), cloud.story
        task = cloud.send_task(computer.name)
        assert until(lambda: cloud.answer_to(task) is not None, 15)


def test_onex_connect_away_says_so_not_for_an_answer_that_a_broken_session_took_along(
    computer: Computer, cloud: StandInCloud
) -> None:
    """The cloud refuses the answer, then the pull: the next session sends the same answer again."""
    with StandInModelServer(["m"]) as server:
        server.chat_seconds = 1
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        tries = cloud.story.count("attach 0")
        task = cloud.send_task(computer.name)
        assert until(server.asked_now)
        before = len(cloud.heard_at("batch-ingest"))
        cloud.refuse["batch-ingest"] = 503
        assert until(lambda: len(cloud.heard_at("batch-ingest")) > before, 10)
        cloud.refuse_once.add("batch-pull")
        assert until(lambda: cloud.story.count("attach 0") > tries, 10)
        assert cloud.answer_to(task) is None
        del cloud.refuse["batch-ingest"]
        assert until(lambda: cloud.answer_to(task) is not None, 15)
        assert "Paris" in json.dumps(cloud.answer_to(task))
        assert len(server.asked()) == 1


def _broken_while_a_task_runs(cloud: StandInCloud, server: StandInModelServer) -> None:
    """The cloud refuses each pull from now on; the broken session is left open for the task."""
    assert until(server.asked_now)
    tries = cloud.story.count("attach 0")
    cloud.refuse["batch-pull"] = 503
    assert until(lambda: cloud.story.count("attach 0") > tries, 10)
    assert cloud.offered() == ["m"]


@pytest.mark.parametrize("killed", [False, True])
def test_onex_connect_away_says_so_when_it_ends_with_a_session_left_open(
    computer: Computer, cloud: StandInCloud, killed: bool
) -> None:
    """While it tries again there was no disconnect to confirm; after a kill the cloud still counts it."""
    with StandInModelServer(["m"]) as server:
        server.chat = "hang"
        computer.save_server("mine", server.url, ["m"])
        window = Terminal("connect")
        assert window.reads("Connect?"), window.said
        window.types("y\n")
        assert window.reads("can answer with"), window.said
        cloud.send_task(computer.name, timeout=60)
        _broken_while_a_task_runs(cloud, server)
        assert until(lambda: "onex keeps trying" in _words(computer), 10)
        assert MAY_COUNT not in _words(computer)
        if killed:
            window.process.kill()
            window.process.wait()
            assert "can still send it tasks" in _words(computer)
            assert "onex keeps trying" not in _words(computer)
            # Nobody holds the connection, so nothing stands in the way of a new one.
            cloud.refuse.clear()
            again = Terminal("connect")
            assert again.reads("can answer with"), again.said
            return
        window.types("\x03")
        assert window.ends(15) == 0, window.said
    assert cloud.offered() == []
    assert MAY_COUNT not in window.said


def test_onex_connect_away_says_so_when_the_server_stops_with_a_session_left_open(
    computer: Computer, cloud: StandInCloud
) -> None:
    with StandInModelServer(["m"]) as server:
        server.chat = "hang"
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        cloud.send_task(computer.name, timeout=60)
        _broken_while_a_task_runs(cloud, server)
        (left_open,) = [n for n, held in cloud.sessions.items() if held.models]
        cloud.refuse["detach"] = 503
        server.stop()

        def refused() -> bool:
            return any(
                json.loads(h.body)["session_id"] == left_open
                for h in cloud.heard_at("detach")
            )

        assert until(refused, 20)
        del cloud.refuse["detach"]  # one failed try is not the last
        assert until(lambda: cloud.offered() == [], 20)


def test_onex_connect_away_says_so_when_the_server_stops_while_its_answer_waits(
    computer: Computer, cloud: StandInCloud
) -> None:
    """The model has done its work: a waiting answer keeps its server on offer for one call at most."""
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect(exchange_timeout_seconds=2)
        cloud.refuse["batch-ingest"] = 503
        before = len(cloud.heard_at("batch-ingest"))
        cloud.send_task(computer.name, timeout=60)
        assert until(
            lambda: server.asked() and len(cloud.heard_at("batch-ingest")) > before
        )
        server.stop()
        assert until(lambda: cloud.offered() == [], 20)


def test_onex_connect_away_says_so_not_for_long_after_an_answer_the_cloud_refuses(
    computer: Computer, cloud: StandInCloud
) -> None:
    """The person hears it at once, the next task is answered, and the connection holds."""
    cloud.refuses_words = "much too long"
    with StandInModelServer(["m"]) as server:
        server.reply = "much too long"
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        attached = cloud.story.count("attach 1")
        large = cloud.send_task(computer.name, timeout=60)
        assert until(lambda: len(server.asked()) == 1)
        server.reply = "Paris"
        small = cloud.send_task(computer.name, timeout=60)
        assert until(lambda: cloud.answer_to(large) and cloud.answer_to(small), 25)
        assert "no usable answer" in cloud.answer_to(large)["error_message"]
        assert "Paris" in json.dumps(cloud.answer_to(small))
        beats = len(cloud.heard_at("heartbeat"))
        assert until(lambda: len(cloud.heard_at("heartbeat")) >= beats + 3, 10)
        assert cloud.story.count("attach 1") <= attached + 1


def test_onex_connect_away_says_so_not_for_the_answer_beside_a_refused_one() -> None:
    """The cloud refuses a whole batch for one bad record. When two answers meet in one cannot be timed
    from outside, so this asks the way out itself."""
    from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_computer_connect import (
        _TellingIngest,
    )

    def cloud(request: httpx.Request) -> httpx.Response:
        values = [
            base64.b64decode(r["value"]) for r in json.loads(request.content)["records"]
        ]
        return httpx.Response(422 if any(b"large" in v for v in values) else 200)

    async def token() -> str:
        return "a-token"

    taken: list[bytes] = []
    given_up: list[bytes] = []
    good = [json.dumps({"envelope_id": name}).encode() for name in ("before", "after")]
    large = b'{"envelope_id": "large"}'

    async def send() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(cloud)) as client:
            await _TellingIngest(
                taken=taken.append,
                given_up=lambda value: not given_up.append(value),
                config=ModelGatewayHttpsIngestConfig(
                    ingest_url="https://cloud.invalid/batch-ingest",
                    ingest_url_ref="cloud.ingest_url",
                    ingest_auth_ref="cloud.ingest_auth",
                    credential_ref="cloud.credential",
                    idempotency_key="event_id",
                    max_batch_records=10,
                    request_timeout_seconds=1,
                    retry_initial_seconds=1,
                    retry_max_seconds=1,
                ),
                tenant_slug="account",
                client=client,
                resolve_token=token,
            ).publish_batch(
                [("answers", None, value, None) for value in (good[0], large, good[1])]
            )

    asyncio.run(send())
    assert taken == good
    assert given_up == [large]


def test_onex_connect_away_says_so_not_after_a_heartbeat_answer_that_is_no_object(
    computer: Computer, cloud: StandInCloud
) -> None:
    """The heartbeats go on. Without them the cloud drops the computer while onex says connected."""
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        cloud.odd_heartbeat = b"[]"
        assert until(lambda: cloud.odd_heartbeat is None, 10)
        beats = len(cloud.heard_at("heartbeat"))
        assert until(lambda: len(cloud.heard_at("heartbeat")) >= beats + 3, 10)


def _full_disk(
    monkeypatch: pytest.MonkeyPatch, when: Callable[[Any], bool]
) -> list[int]:
    """The state file cannot be written while ``when`` says so; what comes back counts the failures."""
    write = OwnComputerRecord.write
    failed: list[int] = []

    def full(self: OwnComputerRecord, record: Any) -> None:
        if when(record):
            failed.append(1)
            raise ModelOnexError(
                "onex cannot write the file (No space left on device).",
                error_code=EnumCoreErrorCode.PERMISSION_DENIED,
            )
        write(self, record)

    monkeypatch.setattr(OwnComputerRecord, "write", full)
    return failed


def test_onex_connect_away_says_so_not_while_the_file_cannot_be_written_at_a_renewal(
    computer: Computer, cloud: StandInCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The renewals go on, the earlier sessions are detached, and the file is right again later."""
    cloud.session_seconds = 4
    full = threading.Event()
    failed = _full_disk(monkeypatch, lambda _: full.is_set())
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        full.set()
        assert until(lambda: cloud.story.count("attach 1") >= 3, 20)
        assert failed
        full.clear()
        assert until(
            lambda: set(_saved(computer)["sessions"]) == set(cloud.sessions), 10
        )
        assert computer.state() == "connected"
        assert cloud.too_late == 0


def test_onex_connect_away_says_so_when_the_first_session_cannot_be_noted(
    computer: Computer, cloud: StandInCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a kill nobody would know of that session: the connection ends, and says why."""
    _full_disk(monkeypatch, lambda record: bool(record.sessions))
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        run = computer.connect(wait=False)
        with pytest.raises(ModelOnexError, match="cannot write"):
            run.ended()
    assert cloud.offered() == []
    assert cloud.story.count("attach 1") == 1


def test_onex_connect_tui_matches_cli_without_a_terminal_command_on_a_full_disk(
    computer: Computer, cloud: StandInCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The onex TUI holds the connection: also a state that cannot be written names its own keys."""
    from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_own_computer_cli import (
        _Held,
    )

    failed = _full_disk(monkeypatch, lambda record: record.reason is not None)
    told: list[str] = []
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        connection = choose_own_computer(computer.onex).connection
    held = _Held(computer.onex, connection, lambda words, _: told.append(words))
    held.thread.join(30)
    assert not held.thread.is_alive()
    assert failed
    assert "onex cannot write" in told[-1], told
    assert "mine does not answer" in told[-1], told
    assert "press n in /config" in told[-1], told
    assert "onex --dev" not in told[-1], told


@pytest.mark.parametrize("confirmed", [True, False])
def test_onex_connect_away_says_so_in_a_folder_nobody_can_write_while_the_model_hangs(
    computer: Computer, cloud: StandInCloud, confirmed: bool
) -> None:
    """Ctrl+C still ends it: the cloud is told, the person is told, and the terminal is free."""
    with StandInModelServer(["m"]) as server:
        server.chat = "hang"
        computer.save_server("mine", server.url, ["m"])
        window = Terminal("connect")
        assert window.reads("Connect?"), window.said
        window.types("y\n")
        assert window.reads("can answer with"), window.said
        cloud.send_task(computer.name, timeout=60)
        assert until(server.asked_now)
        if not confirmed:
            cloud.refuse["detach"] = 503
        computer.onex.chmod(0o500)
        try:
            window.types("\x03")
            assert window.ends(15) == 1, window.said
        finally:
            computer.onex.chmod(0o700)
    assert "onex cannot write" in window.said
    assert "This computer is not connected to the cloud." in window.said
    assert (MAY_COUNT in window.said) is not confirmed
    assert cloud.offered() == ([] if confirmed else ["m"])


@pytest.mark.parametrize("then", ["choice", "sign_out"])
def test_onex_connect_away_says_so_also_later_after_a_damaged_file(
    computer: Computer, cloud: StandInCloud, then: str
) -> None:
    """A question answered with no, or a sign-out, does not wipe out that the cloud may still count it."""
    path = OwnComputerRecord(computer.onex).path
    path.write_text('{"computer_id": "onex-')
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        if then == "choice":
            choose_own_computer(computer.onex)
        else:
            window = Terminal(group="logout", terminal=False)
            assert window.ends() == 0, window.said
            assert MAY_COUNT in window.said
    said = CliRunner().invoke(cloud_group, ["status"]).output
    assert MAY_COUNT in " ".join(said.split())


def test_onex_connect_away_says_so_not_by_a_choice_over_a_held_damaged_file(
    computer: Computer,
) -> None:
    """The choice writes the file, so it must not write over that of a connection that is held."""
    state = OwnComputerRecord(computer.onex)
    state.named()
    with StandInModelServer(["m"]) as server, state.only_one(1) as alone:
        assert alone
        computer.save_server("mine", server.url, ["m"])
        state.path.write_text('{"computer_id": "onex-')
        with pytest.raises(ModelOnexError, match="damaged"):
            choose_own_computer(computer.onex)
        assert state.path.read_text() == '{"computer_id": "onex-'


@pytest.mark.parametrize("trouble", ["damaged", "no_access"])
def test_onex_connect_away_says_so_not_by_a_file_that_cannot_be_read(
    computer: Computer, trouble: str
) -> None:
    """While an onex holds a connection, neither the status nor the sign-out says there is none."""
    state = OwnComputerRecord(computer.onex)
    state.named()
    with state.only_one(1) as alone:
        assert alone
        if trouble == "damaged":
            state.path.write_text('{"computer_id": "onex-')
        else:
            state.path.chmod(0)
        said = CliRunner().invoke(cloud_group, ["status"]).output
        window = Terminal(group="logout", terminal=False)
        assert window.ends() == 0, window.said
    assert "not connected to the cloud" not in said
    assert str(state.path) in said
    # A file without its rights is whole: the person has to give them back, not to end the connection.
    assert ("is damaged" in said) is (trouble == "damaged")
    assert "may still be connected to the cloud" in window.said
    assert "Signed out" in window.said


def test_onex_connect_away_says_so_for_900_seconds_after_a_damaged_file(
    computer: Computer,
) -> None:
    """After a kill the file is all that is left: damaged, it still says when it was written."""
    state = OwnComputerRecord(computer.onex)
    state.path.write_text('{"computer_id": "onex-')
    assert MAY_COUNT in _words(computer)
    long_ago = time.time() - 1000
    os.utime(state.path, (long_ago, long_ago))
    assert MAY_COUNT not in _words(computer)


def test_onex_connect_away_says_so_at_a_sign_out_the_cloud_did_not_confirm(
    computer: Computer, cloud: StandInCloud
) -> None:
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        cloud.refuse["detach"] = 503
        window = Terminal(group="logout", terminal=False)
        assert window.ends() == 0, window.said
    assert cloud.offered() == ["m"]
    assert MAY_COUNT in window.said
    assert "Signed out" in window.said


def test_onex_connect_away_says_so_at_a_sign_out_without_a_way_to_connect(
    computer: Computer, cloud: StandInCloud
) -> None:
    """Who signs out is not told to connect again, whatever ended the connection before."""
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        run = computer.connect()
        cloud.refuse["detach"] = 503
        computer.save_server("mine", f"{server.url}/moved", ["m"])
        assert run.ended(40).reason == "server_changed"
        window = Terminal(group="logout", terminal=False)
        assert window.ends() == 0, window.said
    assert MAY_COUNT in window.said
    assert "cloud connect" not in window.said, window.said


def test_onex_connect_away_says_so_with_each_session_in_the_file_at_once(
    computer: Computer, cloud: StandInCloud
) -> None:
    """A kill can come at any moment: the file names the session as soon as the cloud has it, and how
    long it counts moves on with every sign of life."""
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        assert set(_saved(computer)["sessions"]) == set(cloud.sessions)
        before = _saved(computer)["sessions"]
        assert until(lambda: _saved(computer)["sessions"] != before, 10)
        assert set(_saved(computer)["sessions"]) == set(before)
        after = _saved(computer)["sessions"]
        assert all(after[name] > at for name, at in before.items())


def test_onex_connect_away_says_so_with_an_unknown_session_in_the_file_at_once(
    computer: Computer, cloud: StandInCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Before the connection stands, too: a kill now would leave a session that only the file knows of."""
    attach = StandInCloud._attach

    def cut(self: StandInCloud, asked: dict[str, Any]) -> Any:
        reply = attach(self, asked)
        return (503, b"{}") if asked.get("served_models") else reply

    monkeypatch.setattr(StandInCloud, "_attach", cut)
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect(wait=False)
        assert until(lambda: "attach 1" in cloud.story)
        assert until(lambda: len(_saved(computer)["sessions"]) >= 1, 5)
        assert _saved(computer)["state"] == "connecting"


def test_onex_connect_away_says_so_not_for_a_look_during_which_a_task_began(
    computer: Computer, cloud: StandInCloud
) -> None:
    """The server was free when the look began, and is busy with the task when it ends."""
    with StandInModelServer(["m"]) as server:
        server.chat_seconds = 4
        computer.save_server("mine", server.url, ["m"])
        computer.connect(missed_lists=1, server_check_timeout_seconds=20)
        first = set(cloud.sessions)
        server.list_free.clear()
        server.lists = False
        time.sleep(0.3)  # a look that began before this is over
        assert until(server.listing.is_set)
        task = cloud.send_task(computer.name)
        assert until(server.asked_now)
        assert server.listing.is_set()
        server.list_free.set()
        assert until(lambda: any(h.status == 500 for h in server.heard))
        server.lists = True
        assert until(lambda: cloud.answer_to(task) is not None, 15)
        assert set(cloud.sessions) == first


def test_onex_connect_away_says_so_not_while_a_task_waits_for_the_settings(
    computer: Computer, cloud: StandInCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another program holds the settings when a task arrives: the silent server may be busy with it."""
    from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_model_server import (
        HandlerOwnModelServer,
    )

    reads, waits, free = (
        HandlerOwnModelServer.saved,
        threading.Event(),
        threading.Event(),
    )
    free.set()

    def saved(self: HandlerOwnModelServer) -> Any:
        if not free.is_set():
            waits.set()
            free.wait(20)
        return reads(self)

    monkeypatch.setattr(HandlerOwnModelServer, "saved", saved)
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect(missed_lists=1, server_check_timeout_seconds=20)
        first = set(cloud.sessions)
        server.list_free.clear()
        server.lists = False
        time.sleep(0.3)  # a look that began before this is over
        assert until(server.listing.is_set)
        free.clear()
        task = cloud.send_task(computer.name)
        assert until(waits.is_set)
        assert server.listing.is_set()
        server.list_free.set()
        assert until(lambda: any(h.status == 500 for h in server.heard))
        server.lists = True
        time.sleep(0.5)  # the look that failed has been judged
        free.set()
        assert until(lambda: cloud.answer_to(task) is not None, 15)
        assert set(cloud.sessions) == first


@pytest.mark.parametrize("killed", ["just_now", "yesterday"])
def test_onex_connect_away_says_so_counted_from_the_last_sign_of_life(
    computer: Computer, cloud: StandInCloud, killed: str
) -> None:
    """The 900 seconds after a kill begin at the kill, not at the next start of onex."""
    ago = timedelta(seconds=100) if killed == "just_now" else timedelta(days=1)
    server = StandInModelServer(["m"])
    server.start()
    computer.save_server("mine", server.url, ["m"])
    window = Terminal("connect")
    assert window.reads("Connect?"), window.said
    window.types("y\n")
    assert window.reads("can answer with"), window.said
    window.process.kill()
    window.process.wait(10)
    server.stop()
    kept = _saved(computer)
    assert kept["state"] == "connected"
    kept["sessions"] = {
        name: (datetime.fromisoformat(at) - ago).isoformat()
        for name, at in kept["sessions"].items()
    }
    (computer.onex / "own-computer.json").write_text(json.dumps(kept))
    status = _words(computer)
    again = Terminal("connect", terminal=False)
    assert again.ends() == 1
    said = " ".join(again.said.split())
    assert "mine does not answer" in said
    if killed == "just_now":
        assert "900 seconds" in status
        assert MAY_COUNT in said
        assert all(700 < left < 801 for left in _left(computer))
        assert len(_left(computer)) == 1
    else:
        assert "900 seconds" not in status
        assert "900 seconds" not in said


@pytest.mark.parametrize("answer", [None, (503, b"{}")], ids=["nothing", "503"])
def test_onex_connect_away_says_so_when_the_answer_to_an_attach_is_lost(
    computer: Computer,
    cloud: StandInCloud,
    monkeypatch: pytest.MonkeyPatch,
    answer: tuple[int, bytes] | None,
) -> None:
    """The cloud has the session, and this computer never learned its name."""
    attach = StandInCloud._attach
    lost: list[int] = []

    def cut(self: StandInCloud, asked: dict[str, Any]) -> Any:
        reply = attach(self, asked)
        if asked.get("served_models") and not lost:
            lost.append(1)
            return answer
        return reply

    monkeypatch.setattr(StandInCloud, "_attach", cut)
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        run = computer.connect()
        run.stop()
        run.ended()
    assert cloud.offered() == ["m"]
    assert MAY_COUNT in _words(computer)


def test_onex_connect_away_says_so_when_a_new_connect_finds_the_server_stopped(
    computer: Computer, cloud: StandInCloud
) -> None:
    """The connection before was killed: the cloud still counts it, whatever the new one finds."""
    server = StandInModelServer(["m"])
    server.start()
    computer.save_server("mine", server.url, ["m"])
    window = Terminal("connect")
    assert window.reads("Connect?"), window.said
    window.types("y\n")
    assert window.reads("can answer with"), window.said
    window.process.kill()
    window.process.wait(10)
    server.stop()
    again = Terminal("connect", terminal=False)
    assert again.ends() == 1
    assert cloud.offered() == ["m"]
    for said in (" ".join(again.said.split()), _words(computer)):
        assert "mine does not answer" in said
        assert MAY_COUNT in said
    # The next one that reaches the cloud ends the session the killed one left.
    server.start()
    run = computer.connect()
    run.stop()
    run.ended()
    server.stop()
    assert cloud.offered() == []
    assert _words(computer) == "This computer is not connected to the cloud."


@pytest.mark.parametrize("before", ["never_connected", "connected_before"])
def test_onex_connect_away_says_so_in_status_with_a_damaged_environments_file(
    computer: Computer, cloud: StandInCloud, tmp_path: Path, before: str
) -> None:
    if before == "connected_before":
        with StandInModelServer(["m"]) as server:
            computer.save_server("mine", server.url, ["m"])
            run = computer.connect()
            run.stop()
            run.ended()
    (tmp_path / "environments.json").write_text('{"environments": {')
    status = Terminal("status", terminal=False)
    status.ends()
    assert status.said.strip()
    assert "Traceback" not in status.said, status.said[-600:]
    if before == "connected_before":
        assert "This computer is not connected to the cloud." in status.said


def test_onex_connect_away_says_so_at_once_when_the_sign_in_ends_during_a_look(
    computer: Computer, cloud: StandInCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The look at the server is over, the session is lost and the sign-in too: nothing to wait for."""
    monkeypatch.setattr(
        "omnibase_infra.nodes.node_bus_forwarder_effect.services."
        "service_gateway_attach_keeper._RETRY_SECONDS",
        0.1,
    )
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        run = computer.connect(server_check_seconds=1.0)
        server.list_seconds = 1.5
        cloud.refuse["heartbeat"] = 503
        # The sign-in ends while _watch already waits for the next attach.
        assert until(lambda: any(h.status == 503 for h in cloud.heard_at("heartbeat")))
        cloud.sign_ins.clear()
        cloud.realm_refuses = True
        began = time.monotonic()
        assert run.ended(40).reason == "sign_in_ended"
        assert time.monotonic() - began < 12


class _LostStop:
    """A cancel that comes while the next call of ``route`` opens its connection is lost.

    anyio does this: its own cancel, at the moment the connection stands, hides the one from outside.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.route: str | None = None
        #: Only a call with this in its body.
        self.holds = b""
        self.held = 0
        self.lost = 0
        chosen: ContextVar[bool] = ContextVar("chosen", default=False)
        call = httpx.AsyncHTTPTransport.handle_async_request
        connect = httpcore.AnyIOBackend.connect_tcp

        async def called(
            transport: httpx.AsyncHTTPTransport, request: httpx.Request
        ) -> httpx.Response:
            if (
                self.route is not None
                and request.url.path.endswith(f"/{self.route}")
                and self.holds in request.content
            ):
                self.route = None
                chosen.set(True)
            return await call(transport, request)

        async def connected(
            backend: httpcore.AnyIOBackend, *to: Any, **how: Any
        ) -> httpcore.AsyncNetworkStream:
            stream = await connect(backend, *to, **how)
            if chosen.get():
                chosen.set(False)
                self.held += 1
                try:
                    await asyncio.sleep(60)
                except asyncio.CancelledError:
                    self.lost += 1
            return stream

        monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", called)
        monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", connected)


def test_onex_connect_away_says_so_not_when_a_broken_session_loses_its_stop(
    computer: Computer, cloud: StandInCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cloud refuses the answer, then the pull, and the end of the session is lost in the sender."""
    stop = _LostStop(monkeypatch)
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        tries = cloud.story.count("attach 0")
        cloud.refuse["batch-ingest"] = 503
        stop.route = "batch-ingest"
        task = cloud.send_task(computer.name)
        assert until(lambda: stop.held, 20)
        cloud.refuse_once.add("batch-pull")
        assert until(lambda: cloud.story.count("attach 0") > tries, 20), cloud.story
        assert stop.lost == 1
        del cloud.refuse["batch-ingest"]
        assert until(lambda: cloud.answer_to(task) is not None, 20)


@pytest.mark.parametrize("route", ["batch-pull", "heartbeat"])
def test_onex_connect_away_says_so_when_a_call_loses_its_stop(
    route: str,
    computer: Computer,
    cloud: StandInCloud,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The model server stops, and the cloud must hear of it all the same."""
    stop = _LostStop(monkeypatch)
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect(missed_lists=3)
        stop.route = route
        assert until(lambda: stop.held, 20)
        # Only now: an earlier pull that nobody watches would hold up the next one for as long.
        cloud.pull_seconds = 20  # as the real one, longer than a session has to end
        server.lists = False
        assert until(lambda: computer.state() == "not_connected")
        assert stop.lost == 1
        assert until(lambda: cloud.offered() == [], 2)


@pytest.mark.parametrize("route", ["batch-pull", "batch-ingest", "attach", "heartbeat"])
def test_onex_connect_away_says_so_after_leaving_when_a_call_loses_its_stop(
    route: str,
    computer: Computer,
    cloud: StandInCloud,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The connection ends, and the cloud holds no session of this computer any more."""
    stop = _LostStop(monkeypatch)
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        if route == "attach":  # the one that announces the model
            stop.route, stop.holds = route, b"served_models"
        run = computer.connect(wait=route != "attach")
        stop.route = route
        if route == "batch-ingest":
            cloud.refuse[route] = 503
            cloud.send_task(computer.name)
        assert until(lambda: stop.held, 20)
        if route == "batch-pull":
            cloud.pull_seconds = 20
        run.stop()
        run.ended(20)
        assert stop.lost == 1
        assert not cloud.sessions


def test_onex_connect_away_says_so_and_keeps_the_names_of_failed_checks(
    computer: Computer,
) -> None:
    """The orchestrator writes them behind the refusal, and so behind the words about the computer."""
    now = datetime.now(UTC).isoformat()
    told = told_plainly(
        ModelCloudDelegationReceipt.model_validate(
            {
                "workflow_id": str(uuid.uuid4()),
                "tenant_id": str(uuid.uuid4()),
                "correlation_id": str(uuid.uuid4()),
                "workflow_type": "delegation",
                "submitted_at": now,
                "completed_at": now,
                "terminal_model_used": "m",
                "terminal_total_tokens": 1,
                "terminal_latency_ms": 1,
                "result_content": None,
                "event_count": 1,
                "projection_row_hash": "a",
                "terminal_event_hash": "b",
                "verifier": "v",
                "status": "failed",
                "terminal_failure_reason": "no provider key. Own machine away: The connected "
                "machine was away when this request was routed.; failed_checks=length,tone",
            }
        ),
        computer.onex,
    )
    assert told.terminal_failure_reason == (
        "no provider key.; failed_checks=length,tone"
    )
    assert told.own_machine_away == (
        "Your connected computer was away, and this task failed."
    )


def test_onex_connect_away_says_so_when_it_does_not_end_in_time(
    computer: Computer, cloud: StandInCloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        handler_own_computer_cli, "disconnect_own_computer", lambda _: False
    )
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        said, failed = handler_own_computer_cli.end_own_computer(computer.onex)
    assert failed
    assert said.endswith("then run onex --dev cloud status."), said
