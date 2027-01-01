# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC2: neither the key nor the address of the person's server leaves the computer (OMN-28703)."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import socket
import stat
import uuid

import pytest
from omnibase_core.models.delegation.wire import (
    ModelDelegationRawResponse,
    ModelInferenceIntent,
)
from omnibase_core.models.delegation.wire.model_delegation_contract_evidence import (
    EnumDelegationOutputShape,
)

from omnimarket.models.model_own_computer import ModelOwnServer, ModelOwnTask
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_inference_intent,
)
from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_computer_cli import (
    _own_model_servers,
)
from tests.nodes.node_own_computer_connect_effect.conftest import Computer
from tests.nodes.node_own_computer_connect_effect.stand_ins import (
    StandInCloud,
    StandInModelServer,
    until,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]

KEY = "-".join(("planted", "key", "7f3a9c"))
OTHER_KEY = "-".join(("another", "key"))


def _told_to_the_cloud(cloud: StandInCloud) -> str:
    """Every request to the cloud, with each encoded record also in plain text."""
    lines: list[str] = []
    for heard in cloud.heard:
        lines += [heard.path, json.dumps(heard.headers), heard.body.decode()]
        if heard.path.endswith("/batch-ingest") and heard.body:
            lines += [
                base64.b64decode(record["value"]).decode()
                for record in json.loads(heard.body)["records"]
            ]
    return "\n".join(lines)


def _kept_files(computer: Computer) -> str:
    """Every file the connection writes; the saved server itself is in another folder."""
    return "\n".join(
        path.read_bytes().decode("latin-1")
        for path in sorted(computer.onex.rglob("*"))
        if path.is_file()
    )


@pytest.mark.parametrize("outcome", ["good", "refused_key", "down", "error"])
def test_onex_connect_keeps_key_local_on_every_outcome(
    computer: Computer,
    cloud: StandInCloud,
    caplog: pytest.LogCaptureFixture,
    outcome: str,
) -> None:
    caplog.set_level(logging.DEBUG)
    with StandInModelServer(["m"], key=KEY) as server:
        computer.save_server("mine", server.url, ["m"], key=KEY)
        # Slow checks: the task meets the trouble before the next look at the server does.
        run = computer.connect(server_check_seconds=5)
        if outcome == "refused_key":
            server.key = OTHER_KEY
        if outcome == "error":
            server.chat = "error"
        if outcome == "down":
            server.stop()
        task = cloud.send_task(computer.name)
        assert until(lambda: cloud.answer_to(task))
        answer = cloud.answer_to(task)
        assert answer is not None
        if outcome == "good":
            assert answer["content"] == "Paris"
        else:
            assert answer["error_message"] == (
                "The connected computer gave no usable answer to this task."
            )
            # One failed answer from a server that still lists its models is not "away".
            away = "connected" if outcome == "error" else "not_connected"
            assert until(lambda: computer.state() == away)
        run.stop()
        run.ended()
        # The search works: the key is in the one place it may be.
        assert any(KEY in h.headers.get("authorization", "") for h in server.heard)
    planted = {
        "key": KEY,
        "address": f"127.0.0.1:{server.port}",
        "host name": socket.gethostname(),
    }
    places = {
        "the cloud": _told_to_the_cloud(cloud),
        "a log": caplog.text,
        "a file": _kept_files(computer),
        "a state": "\n".join(r.model_dump_json() for r in run.records),
    }
    for place, text in places.items():
        assert text, place
        for what, value in planted.items():
            assert value not in text, f"the {what} is in {place}"


def test_onex_connect_keeps_key_local_when_the_server_refuses_it(
    computer: Computer, cloud: StandInCloud, caplog: pytest.LogCaptureFixture
) -> None:
    from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_computer_state import (
        own_computer_words,
    )

    caplog.set_level(logging.DEBUG)
    with StandInModelServer(["m"], key=OTHER_KEY) as server:
        computer.save_server("mine", server.url, ["m"], key=KEY)
        assert computer.connect(wait=False).ended().reason == "server_refused_key"
        said = own_computer_words(computer.record())
        assert said == (
            "This computer is not connected: mine refused its saved key. "
            "Save mine again with its new key. To try again, run onex --dev cloud connect."
        )
        assert KEY not in caplog.text
        assert server.url not in caplog.text
    assert cloud.heard == []


def test_onex_connect_keeps_key_local_and_gives_the_computer_a_random_name(
    computer: Computer, cloud: StandInCloud
) -> None:
    with StandInModelServer(["m"], key=KEY) as server:
        computer.save_server("mine", server.url, ["m"], key=KEY)
        computer.connect().stop()
        computer.running[0].ended()
        first = cloud.computers()
        computer.connect().stop()
        computer.running[1].ended()
    # The name stays the computer's own, and says nothing about it.
    assert cloud.computers() == first == {computer.name}
    assert computer.name.startswith("onex-")
    assert len(bytes.fromhex(computer.name.removeprefix("onex-"))) == 8


def test_onex_connect_keeps_key_local_in_files_only_this_person_can_read(
    computer: Computer, cloud: StandInCloud
) -> None:
    before = os.umask(0o022)
    try:
        with StandInModelServer(["m"]) as server:
            computer.save_server("mine", server.url, ["m"])
            computer.connect()
            task = cloud.send_task(computer.name)
            assert until(lambda: cloud.answer_to(task))
            modes = {
                path.name: stat.S_IMODE(path.stat().st_mode)
                for path in computer.onex.glob("own-computer*")
            }
    finally:
        os.umask(before)
    assert {
        "own-computer.json",
        "own-computer.lock",
        "own-computer-delivery.sqlite3",
    } <= set(modes)
    assert set(modes.values()) == {0o600}, modes


@pytest.mark.parametrize("late", ["answer", "list"])
def test_onex_connect_keeps_key_local_in_a_log_line_after_the_end(
    computer: Computer, cloud: StandInCloud, caplog: pytest.LogCaptureFixture, late: str
) -> None:
    """The person disconnects while the server still works; its error comes when nothing is connected."""
    caplog.set_level(logging.DEBUG)
    before = logging.getLogRecordFactory()
    with StandInModelServer(["m"], key=KEY) as server:
        computer.save_server("mine", server.url, ["m"], key=KEY)
        if late == "answer":
            server.chat, server.chat_seconds = "error", 2
            run = computer.connect()
            cloud.send_task(computer.name)
            assert until(server.asked_now)
        else:
            server.list_seconds = 2
            run = computer.connect(wait=False, server_check_timeout_seconds=10)
            # Only now the server has its question; "connecting" is said before the files are read.
            assert until(server.listing.is_set)
        lines = len(caplog.records)
        answered = len(server.heard)
        run.stop()
        run.ended()
        assert until(lambda: len(server.heard) > answered)
        # The search works: the call did write lines after the end.
        assert until(lambda: "your model server" in _said(caplog, lines))
        assert until(lambda: logging.getLogRecordFactory() is before)
        said = _said(caplog, 0)
    assert KEY not in said
    assert f"127.0.0.1:{server.port}" not in said


def _said(caplog: pytest.LogCaptureFixture, start: int) -> str:
    return "\n".join(r.getMessage() for r in caplog.records[start:])


def test_onex_connect_keeps_key_local_and_names_only_the_chosen_model(
    computer: Computer, cloud: StandInCloud
) -> None:
    """Some servers write the path of the model's file, or their own address, into an answer."""
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        server.names_itself = f"/srv/planted-person/models/m.gguf@{server.url}"
        computer.connect()
        task = cloud.send_task(computer.name)
        assert until(lambda: cloud.answer_to(task))
        answer = cloud.answer_to(task)
    assert answer is not None
    assert (answer["content"], answer["model_used"]) == ("Paris", "m")
    assert "planted-person" not in _told_to_the_cloud(cloud)
    assert server.url not in _told_to_the_cloud(cloud)


class _RecordWithOrigin(ModelDelegationRawResponse):
    """The record of an answer as a later omnibase_core has it. onex fills these two fields by itself
    as soon as the installed record has them (OMN-28794)."""

    provider_response_id: str | None = None
    provider_reported_model: str | None = None


def test_onex_connect_keeps_key_local_in_the_record_of_an_answer(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record goes to the cloud with the answer. It must hold the answer only, not what the server calls
    itself, also when omnibase_core gets fields for that."""
    monkeypatch.setattr(
        handler_inference_intent, "ModelDelegationRawResponse", _RecordWithOrigin
    )
    asked = "Answer in one word."
    with StandInModelServer(["m"]) as server:
        server.names_itself = f"/srv/planted-person/models/m@{server.url[7:]}"
        answer = _own_model_servers().handle(
            ModelOwnTask(
                intent=ModelInferenceIntent(
                    base_url="https://a-cloud-provider.invalid/v1/chat/completions",
                    model="the-model-the-task-named",
                    system_prompt=asked,
                    prompt="What is the capital of France?",
                    max_tokens=64,
                    timeout_seconds=20,
                    correlation_id=uuid.uuid4(),
                    route="own-machine",
                    provider="onex-stand-in",
                    tenant_id=str(uuid.uuid4()),
                    response_contract_instruction=asked,
                    response_contract_sha256=hashlib.sha256(asked.encode()).hexdigest(),
                    response_contract_output_shape=EnumDelegationOutputShape.PLAIN_TEXT,
                ),
                server=ModelOwnServer(
                    kind="local",
                    name="mine",
                    url=server.url,
                    secret_ref=None,
                    models=("m",),
                ),
                model="m",
                seconds=20,
                failed_answer="no answer",
            )
        )
    evidence = answer.response_contract_evidence
    assert evidence is not None
    assert evidence.raw_response is not None
    assert evidence.raw_response.text == "Paris"
    assert "planted-person" not in repr(answer)


def test_onex_connect_keeps_key_local_and_drops_the_headers_a_task_carries(
    computer: Computer, cloud: StandInCloud
) -> None:
    with StandInModelServer(["m"], key=KEY) as server:
        computer.save_server("mine", server.url, ["m"], key=KEY)
        computer.connect()
        task = cloud.send_task(
            computer.name,
            extra_headers={"x-planted": "value", "authorization": "Bearer other"},
        )
        assert until(lambda: cloud.answer_to(task))
        answer = cloud.answer_to(task)
        assert answer is not None
        assert answer["content"] == "Paris"
        assert all("x-planted" not in heard.headers for heard in server.heard)
