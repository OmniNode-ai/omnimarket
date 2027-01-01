# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC1: this computer connects, announces the chosen model only, and answers its account's tasks (OMN-28703).

The real node over HTTPS against a stand-in cloud, and over HTTP against a stand-in model server.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

import omnimarket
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

MODELS = ["alpha-7b", "chosen-14b", "zeta-70b"]


def test_onex_connect_this_computer_announces_only_the_chosen_model_and_answers(
    computer: Computer, cloud: StandInCloud
) -> None:
    with StandInModelServer(MODELS) as server:
        computer.save_server("mine", server.url, MODELS)
        run = computer.connect("mine", "chosen-14b")
        assert cloud.offered() == ["chosen-14b"]
        # One full exchange without a model came first.
        assert cloud.attached_models == [(), ("chosen-14b",)]
        task = cloud.send_task(computer.name)
        assert until(lambda: cloud.answer_to(task))
        answer = cloud.answer_to(task)
        assert answer is not None
        assert (answer["content"], answer["model_used"]) == ("Paris", "chosen-14b")
        assert (answer["route"], answer["provider"]) == ("own-machine", computer.name)
        assert not answer["error_message"]
        assert [asked["model"] for asked in server.asked()] == ["chosen-14b"]
        run.stop()
        assert run.ended().reason == "disconnected"
    assert cloud.offered() == []


@pytest.mark.parametrize("trouble", ["down", "not_listed"])
def test_onex_connect_this_computer_never_attaches_before_the_server_lists_the_model(
    computer: Computer, cloud: StandInCloud, trouble: str
) -> None:
    server = StandInModelServer(["alpha-7b"])
    server.start()
    computer.save_server("mine", server.url, ["chosen-14b"])
    if trouble == "down":
        server.stop()
    run = computer.connect(wait=False)
    ended = run.ended()
    server.stop()
    from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_computer_state import (
        own_computer_words,
    )

    assert ended.reason == ("server_away" if trouble == "down" else "not_served")
    assert "mine" in own_computer_words(computer.record())
    assert server.url not in own_computer_words(computer.record())
    assert cloud.heard == []


def test_onex_connect_this_computer_renews_an_ended_sign_in_once_and_stays(
    computer: Computer, cloud: StandInCloud
) -> None:
    cloud.attach_token_seconds = 9
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        cloud.sign_ins.clear()  # the cloud no longer takes the present sign-in
        before = len(cloud.heard_at("gateway-token"))
        assert until(lambda: len(cloud.heard_at("gateway-token")) >= before + 3, 40)
        assert len(cloud.heard_at("token")) == 1
        assert computer.state() == "connected"
        assert cloud.offered() == ["m"]


@pytest.mark.parametrize(
    ("said", "reason"),
    [
        ("this sign-in owns no account", "no_account"),
        ("tenant is not active", "account_not_active"),
    ],
)
def test_onex_connect_this_computer_says_which_account_trouble_and_does_not_retry(
    computer: Computer, cloud: StandInCloud, said: str, reason: str
) -> None:
    cloud.refuse["gateway-token"], cloud.refusal_text = 403, said
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        assert computer.connect(wait=False).ended().reason == reason
    assert len(cloud.heard_at("gateway-token")) == 1
    assert cloud.heard_at("attach") == []


@pytest.mark.parametrize("route", ["batch-pull", "batch-ingest"])
def test_onex_connect_this_computer_never_announces_a_model_before_one_full_exchange(
    computer: Computer, cloud: StandInCloud, route: str
) -> None:
    cloud.refuse[route] = 403
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect(wait=False)
        assert until(lambda: len(cloud.attached_models) >= 2)
        assert set(cloud.attached_models) == {()}
        # The way is open again: now, and only now, the model is announced.
        del cloud.refuse[route]
        assert until(lambda: computer.state() == "connected")
        assert cloud.offered() == ["m"]


def test_onex_connect_this_computer_leaves_a_task_for_another_computer(
    computer: Computer, cloud: StandInCloud
) -> None:
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        other = cloud.send_task(computer.name, addressed_to="onex-someone-else")
        mine = cloud.send_task(computer.name)
        assert until(lambda: cloud.answer_to(mine))
        assert cloud.answer_to(other) is None
        assert len(server.asked()) == 1


def test_onex_connect_this_computer_asks_the_model_once_for_a_task_that_comes_twice(
    computer: Computer, cloud: StandInCloud
) -> None:
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        cloud.send_task(computer.name, twice=True)
        after = cloud.send_task(computer.name, prompt="the next one")
        assert until(lambda: cloud.answer_to(after))
        assert len(server.asked()) == 2


def test_onex_connect_this_computer_takes_a_new_attach_token_before_the_old_one_ends(
    computer: Computer, cloud: StandInCloud
) -> None:
    # Renewed after 6 of 9 seconds. The session is attached again after 12, so in between only the
    # renewal keeps the heartbeats and pulls from using an ended token.
    cloud.attach_token_seconds = 9
    cloud.session_seconds = 20
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        assert until(lambda: cloud.story.count("attach 1") >= 2, 40)
        task = cloud.send_task(computer.name)
        assert until(lambda: cloud.answer_to(task))
    refused = [h.path for h in cloud.heard if h.status == 401]
    assert refused == []
    assert computer.state() == "connected"


def test_onex_connect_this_computer_answers_from_a_real_onex_process(
    computer: Computer, cloud: StandInCloud
) -> None:
    """With nothing of this test run's own settings: a person's computer has none of them."""
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        window = Terminal("connect")
        assert window.reads("Connect?"), window.said
        window.types("y\n")
        assert window.reads("answers the cloud tasks"), window.said
        task = cloud.send_task(computer.name)
        assert until(lambda: cloud.answer_to(task), 40), window.said
        answer = cloud.answer_to(task)
        assert answer is not None
        assert answer["content"] == "Paris", (answer, window.said)
        window.types("\x03")
        assert window.ends() == 0, window.said


def test_onex_connect_this_computer_names_both_ways_to_start_it_in_its_contract() -> (
    None
):
    """Whoever looks for what holds a connection open reads it there: the CLI, and the TUI's /config."""
    node = Path(omnimarket.__file__).parent / "nodes/node_own_computer_connect_effect"
    text = (node / "contract.yaml").read_text(encoding="utf-8")
    trigger = yaml.safe_load(text)["runtime_dispatch"]["external_trigger"]
    assert "onex cloud connect" in trigger
    assert "/config" in trigger
    assert "TUI will" not in text
