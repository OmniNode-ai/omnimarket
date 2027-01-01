# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC5 of OMN-28703: onex names the true cause, and says that it keeps trying only while it does.

The faults these tests were written for: a settings file nobody can read ended a live connection and blamed
the cloud; a damaged delivery file did the same without end; a sentence asked the person to connect again
while onex was already doing so; and after a kill the state still said that onex keeps trying.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import sqlite3
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.models.model_own_computer import (
    EnumOwnComputerReason,
    ModelOwnComputerConnectResult,
    ModelOwnComputerRecord,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
    StoreSignInSession,
)
from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_computer_cli import (
    how_it_ended,
)
from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_computer_connect import (
    _file_failed,
)
from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_computer_state import (
    OwnComputerRecord,
    own_computer_words,
)
from tests.nodes.node_own_computer_connect_effect.conftest import Computer, Terminal
from tests.nodes.node_own_computer_connect_effect.stand_ins import (
    StandInCloud,
    StandInModelServer,
    until,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]

TRYING = "onex keeps trying"
RIGHTS = "that only you may read and write them"


def _once(
    computer: Computer, reason: str, seconds: float = 40
) -> ModelOwnComputerRecord:
    """The record that held ``reason``: a later read can find onex at its next try."""
    read: list[ModelOwnComputerRecord] = []

    def there() -> bool:
        read.append(computer.record())
        return read[-1].reason == reason

    assert until(there, seconds), read[-1]
    return read[-1]


@contextlib.contextmanager
def _damaged(computer: Computer) -> Iterator[None]:
    good = computer.store.read_bytes()
    computer.store.write_bytes(b"no database" * 500)
    try:
        yield
    finally:
        computer.store.write_bytes(good)


@contextlib.contextmanager
def _held_by_another_program(computer: Computer) -> Iterator[None]:
    with contextlib.closing(
        sqlite3.connect(computer.store, isolation_level=None)
    ) as other:
        other.execute("BEGIN EXCLUSIVE")
        yield
        other.execute("ROLLBACK")


def _models_file(computer: Computer) -> Path:
    from omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup import (
        HandlerModelSetup,
    )

    path = HandlerModelSetup().overrides_path()
    assert path.is_relative_to(computer.home), path
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


@contextlib.contextmanager
def _odd_models_file(computer: Computer) -> Iterator[None]:
    path = _models_file(computer)
    path.write_bytes(b"\xff\xfe not text")
    try:
        yield
    finally:
        path.unlink()


Trouble = Callable[[Computer], contextlib.AbstractContextManager[None]]


@pytest.mark.parametrize(
    "trouble", [_damaged, _held_by_another_program, _odd_models_file]
)
def test_onex_connect_away_says_so_and_lives_on_without_its_settings(
    computer: Computer, cloud: StandInCloud, trouble: Trouble
) -> None:
    """The connection comes back by itself, and the cloud is not blamed."""
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        with trouble(computer):
            assert until(lambda: computer.state() == "not_connected", 40)
            said = own_computer_words(computer.record())
            assert "could not read your saved servers" in said, said
            assert TRYING in said, said
        assert until(lambda: computer.state() == "connected", 40), computer.record()


def test_onex_connect_asks_first_only_when_its_settings_can_be_read(
    computer: Computer, cloud: StandInCloud
) -> None:
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        with _damaged(computer):
            window = Terminal("connect")
            assert window.ends() == 1
    said = " ".join(window.said.split())
    # The file and the way out are named: another try alone would not help.
    assert "It may be damaged. Move it aside" in said, said
    assert computer.store.name in "".join(window.said.split()), said
    assert "Traceback" not in window.said
    assert cloud.heard == []


@pytest.mark.parametrize("mode", [0o644, 0o000], ids=["others_read", "nobody_reads"])
def test_onex_connect_away_says_so_when_the_settings_have_wrong_permissions(
    computer: Computer, cloud: StandInCloud, mode: int
) -> None:
    """No other program holds the file and it is not damaged: the person hears what to look at."""
    with StandInModelServer(["m"], key="a-key") as server:
        computer.save_server("mine", server.url, ["m"], key="a-key")
        computer.store.chmod(mode)
        try:
            window = Terminal("connect")
            if mode:
                assert window.reads("Connect?"), window.said
                window.types("y\n")
            assert window.ends() == 1, window.said
        finally:
            computer.store.chmod(0o600)
    said = " ".join(window.said.split())
    assert RIGHTS in said, said
    assert "a-key" not in said, said
    assert cloud.offered() == []


def test_onex_connect_away_says_so_not_for_a_window_that_has_ended(
    computer: Computer,
) -> None:
    """Another onex still tries; this one has ended, so it does not say that it does. Nor does it say
    that a disconnect was not confirmed: the session in the file is the other one's."""
    state = OwnComputerRecord(computer.onex)
    trying = state.named().model_copy(
        update={
            "reason": EnumOwnComputerReason.CLOUD_AWAY,
            "retrying": True,
            "sessions": {"alive": datetime.now(UTC) + timedelta(seconds=900)},
        }
    )
    with state.only_one(1) as alone:
        assert alone
        state.write(trying)
        assert TRYING in own_computer_words(computer.record())
        said, failed = how_it_ended(
            computer.onex,
            ModelOwnComputerConnectResult(
                reason=EnumOwnComputerReason.ALREADY_CONNECTED, was_connected=False
            ),
        )
    assert "already holds the connection" in said, said
    assert TRYING not in said, said
    assert "did not confirm" not in said, said
    assert failed
    # An onex from before this field refuses a file that names it, so it stands there only while true.
    assert "retrying" in state.path.read_text()
    state.write(trying.model_copy(update={"retrying": False}))
    assert "retrying" not in state.path.read_text()


def test_onex_connect_away_says_so_when_its_own_delivery_file_is_damaged(
    computer: Computer, cloud: StandInCloud
) -> None:
    """The file is on this computer, so the cloud is not blamed, and the file is not thrown away."""
    path = computer.onex / "own-computer-delivery.sqlite3"
    damaged = b"no database" * 500
    path.write_bytes(damaged)
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        ended = computer.connect(wait=False).ended()
        assert ended.reason == "delivery_file_damaged", computer.record()
        said = own_computer_words(computer.record())
        assert path.name in said, said
        assert path.read_bytes() == damaged
        path.unlink()
        computer.connect()


def test_onex_connect_away_says_so_and_what_it_does_by_itself(
    computer: Computer, cloud: StandInCloud
) -> None:
    """While onex tries again the person has nothing to connect; afterwards onex says how."""
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        run = computer.connect()
        server.lists = False
        assert until(lambda: computer.state() == "not_connected")
        said = own_computer_words(computer.record())
        assert TRYING in said, said
        assert "cloud connect" not in said, said
        second = Terminal("connect")
        assert second.ends() == 1
        heard = " ".join(second.said.split())
        assert "already holds the connection" in heard, heard
        assert "Connect?" not in heard, heard
        run.stop()
        run.ended()
        assert TRYING not in own_computer_words(computer.record())


def test_onex_connect_away_says_so_not_after_onex_was_killed(
    computer: Computer, cloud: StandInCloud
) -> None:
    """Nobody tries any more, so the state must not say it."""
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        window = Terminal("connect")
        assert window.reads("Connect?"), window.said
        window.types("y\n")
        assert window.reads("This computer is connected to"), window.said
        cloud.refuse["attach"] = 503
        server.stop()
        assert until(lambda: computer.state() == "not_connected", 40)
        assert TRYING in own_computer_words(computer.record())
        os.kill(window.process.pid, signal.SIGKILL)
        window.process.wait(20)
        said = own_computer_words(computer.record())
        assert TRYING not in said, said
        assert "onex --dev cloud connect" in said, said


def test_onex_connect_away_says_so_when_the_server_wants_a_key_it_never_got(
    computer: Computer, cloud: StandInCloud
) -> None:
    with StandInModelServer(["m"], key="a-key") as server:
        computer.save_server("mine", server.url, ["m"])
        ended = computer.connect(wait=False).ended()
        assert ended.reason == "server_wants_key"
        said = own_computer_words(computer.record())
        assert "refused its saved key" not in said, said
        assert "asks for a key" in said, said


def test_onex_connect_away_says_so_when_something_else_refuses_the_account(
    computer: Computer, cloud: StandInCloud
) -> None:
    """A proxy on the way says 403 too. That says nothing about the account."""
    cloud.refuse["gateway-token"], cloud.refusal_text = 403, "blocked by the proxy"
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        run = computer.connect(wait=False)
        assert until(lambda: computer.record().reason == "cloud_away")
        del cloud.refuse["gateway-token"]
        assert until(lambda: computer.state() == "connected")
        run.stop()
        run.ended()


@pytest.mark.parametrize("damaged", ["config_path", "credentials_path"])
def test_onex_connect_away_says_so_when_the_sign_in_cannot_be_read(
    computer: Computer, cloud: StandInCloud, damaged: str
) -> None:
    """The sign-in may be good: only one of its two files cannot be read, and the sentence names it."""
    cloud.attach_token_seconds = 6
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        run = computer.connect()
        path = getattr(StoreSignInSession(onex_home=computer.onex), damaged)
        assert path.is_file()
        path.write_bytes(b"{")
        assert run.ended(40).reason == "sign_in_unreadable"
        said = own_computer_words(computer.record())
        assert "has ended" not in said, said
        assert "onex --dev login" in said, said
        assert path.name in said, said
        assert "move only that one aside" in said, said


def test_onex_connect_away_says_so_not_by_unreadable_settings_during_a_task(
    computer: Computer, cloud: StandInCloud
) -> None:
    """The server, the model and the cloud are fine: the running task gets its answer, and one that
    arrives now ends at once instead of when its time is up."""
    with StandInModelServer(["m"]) as server:
        server.chat_seconds = 8
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        running = cloud.send_task(computer.name)
        assert until(server.asked_now)
        with _damaged(computer):
            late = cloud.send_task(computer.name, timeout=60)
            assert until(lambda: cloud.answer_to(late), 6), "the late task waits"
            assert until(lambda: cloud.answer_to(running), 20), computer.record()
        ended, answered = cloud.answer_to(late), cloud.answer_to(running)
        assert ended is not None
        assert answered is not None
        assert answered["content"] == "Paris"
        assert not answered["error_message"]
        assert ended["error_message"] == (
            "The connected computer gave no usable answer to this task."
        )
        assert until(lambda: computer.state() == "connected", 40), computer.record()


@pytest.mark.parametrize("trouble", ["broken", "locked_away"])
def test_onex_connect_away_says_so_when_the_models_file_cannot_be_read(
    computer: Computer, cloud: StandInCloud, trouble: str
) -> None:
    """The server stands in that file: it was not removed, onex only cannot read it."""
    path = _models_file(computer)
    with StandInModelServer(["m"]) as server:
        good = json.dumps(
            {
                "backends": [
                    {
                        "backend_id": "local-url",
                        "endpoint_url": server.url,
                        "model_name": "m",
                    }
                ]
            }
        )
        path.write_text(good)
        run = computer.connect(server="local")
        if trouble == "broken":
            path.write_text("backends: [")
        else:
            path.chmod(0)
        try:
            said = own_computer_words(_once(computer, "settings_unreadable"))
            assert TRYING in said, said
            assert RIGHTS in said, said
        finally:
            path.chmod(0o600)
        path.write_text(good)
        assert until(lambda: computer.state() == "connected", 40), computer.record()
        run.stop()
        run.ended()
        path.write_text("backends: [")
        window = Terminal("connect", "local", terminal=False)
        assert window.ends() == 1
        assert path.name in "".join(window.said.split()), window.said


def test_onex_connect_away_says_so_when_its_delivery_file_breaks_later(
    computer: Computer, cloud: StandInCloud
) -> None:
    """The connection stood, so onex keeps trying, and comes back once the file is moved away."""
    path = computer.onex / "own-computer-delivery.sqlite3"
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        for part in computer.onex.glob(f"{path.name}*"):
            part.write_bytes(b"no database" * 500)
            part.chmod(
                0o644
            )  # as SQLite makes it when it was moved away while connected
        cloud.sessions.clear()
        assert TRYING in own_computer_words(_once(computer, "delivery_file_damaged"))
        assert until(lambda: path.stat().st_mode & 0o777 == 0o600, 40), "open to others"
        for part in computer.onex.glob(f"{path.name}*"):
            part.unlink()
        assert until(lambda: computer.state() == "connected", 40), computer.record()
        assert path.stat().st_mode & 0o777 == 0o600, "made again, others can read it"


def test_onex_connect_away_says_so_and_a_circle_of_causes_ends() -> None:
    """Python lets two errors name each other as their cause; the search must not go round for ever."""
    first, second = ValueError("a"), KeyError("b")
    first.__cause__, second.__cause__ = second, first
    assert _file_failed(first) is False
    second.__cause__ = sqlite3.OperationalError("database or disk is full")
    assert _file_failed(first) is True


def test_onex_connect_away_says_so_when_the_network_is_gone(
    computer: Computer, cloud: StandInCloud
) -> None:
    """No answer at all, not an error of the cloud: the connection waits for the network."""
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        cloud.stop()
        said = own_computer_words(_once(computer, "cloud_away"))
        assert "cloud dev did not take the connection" in said, said
        assert TRYING in said, said


@pytest.mark.parametrize(
    ("change", "reason", "words"),
    [
        ("no_list", "server_no_list", "does not list its models"),
        ("model_gone", "not_served", "does not serve m now"),
    ],
)
def test_onex_connect_away_says_so_when_the_model_is_no_longer_there(
    computer: Computer,
    cloud: StandInCloud,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
    reason: str,
    words: str,
) -> None:
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        listed = server.answer
        if change == "no_list":
            monkeypatch.setattr(server, "answer", lambda *_: (404, b"no such page"))
        else:
            server.models = ["another"]
        said = own_computer_words(_once(computer, reason))
        assert words in said, said
        assert TRYING in said, said
        assert cloud.offered() == []
        monkeypatch.setattr(server, "answer", listed)
        server.models = ["m"]
        assert until(lambda: computer.state() == "connected")


def test_onex_connect_away_says_so_to_a_disconnect_after_onex_was_killed(
    computer: Computer, cloud: StandInCloud
) -> None:
    """There is nothing left to end, but the cloud may still count the session: it is said."""
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        window = Terminal("connect")
        assert window.reads("Connect?"), window.said
        window.types("y\n")
        assert window.reads("This computer is connected to"), window.said
        os.kill(window.process.pid, signal.SIGKILL)
        window.process.wait(20)
        end = Terminal("disconnect", terminal=False)
        assert end.ends() == 1, end.said
        assert "onex ended without a disconnect" in " ".join(end.said.split())
        assert "900 seconds" in end.said
