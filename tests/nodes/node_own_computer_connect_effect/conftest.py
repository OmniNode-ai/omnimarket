# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A temporary home, a stand-in cloud, saved servers, and the connection run beside the test (OMN-28703)."""

from __future__ import annotations

import asyncio
import os
import pty
import re
import select
import subprocess
import sys
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar

import pytest
from pydantic import SecretStr

from omnimarket.nodes.node_model_setup_effect.connection_storage import (
    register_named_connection,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
    StoreSignInSession,
)
from omnimarket.nodes.node_onex_sign_in_effect.models.model_sign_in_session import (
    ModelSignInSession,
)
from tests.nodes.node_own_computer_connect_effect.stand_ins import (
    EMAIL,
    SUBJECT,
    StandInCloud,
    make_certificate,
    until,
    write_environments,
)

#: Short waits, so a test of a wait is short. The shape of each wait stays the contract's.
FAST: dict[str, float] = {
    "server_check_seconds": 0.3,
    "server_check_timeout_seconds": 2,
    "retry_seconds": 0.2,
    "retry_max_seconds": 0.8,
    "stop_check_seconds": 0.05,
    "detach_seconds": 5,
}


@dataclass
class Running:
    """One connection held in this process, in its own thread as in an app."""

    handler: Any
    switch: Any
    request: Any
    result: Any = None
    failure: BaseException | None = None
    records: list[Any] = field(default_factory=list)
    _thread: threading.Thread | None = None
    _loop: asyncio.AbstractEventLoop | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        self._loop = asyncio.new_event_loop()
        try:
            self.result = self._loop.run_until_complete(
                self.handler.handle(self.request)
            )
        except BaseException as exc:
            self.failure = exc

    def stop(self) -> None:
        assert self._loop is not None
        if self._thread is not None and self._thread.is_alive():
            self._loop.call_soon_threadsafe(self.switch.stop)

    def ended(self, seconds: float = 20.0) -> Any:
        """How the connection ended by itself or after ``stop``."""
        assert self._thread is not None
        self._thread.join(seconds)
        assert not self._thread.is_alive(), "the connection did not end"
        if self.failure is not None:
            raise self.failure
        return self.result


@dataclass
class Computer:
    """This computer, as the tests set it up: its home, its cloud and its connections."""

    home: Path
    cloud: StandInCloud
    running: list[Running] = field(default_factory=list)

    @property
    def onex(self) -> Path:
        return self.home / ".onex"

    @property
    def store(self) -> Path:
        return self.home / ".omninode" / "delegation" / "delegation.sqlite"

    def sign_in(
        self,
        environment: str = "dev",
        cloud: StandInCloud | None = None,
        *,
        subject: str = SUBJECT,
    ) -> None:
        cloud = cloud or self.cloud
        StoreSignInSession(onex_home=self.onex).save(
            ModelSignInSession(
                environment=environment,
                issuer=cloud.issuer,
                client_id="onex-cli",
                email=EMAIL,
                subject=subject,
                token_endpoint=f"{cloud.issuer}/token",
                revocation_endpoint=f"{cloud.issuer}/revoke",
                access_token=SecretStr(cloud.new_sign_in(subject=subject)),
                refresh_token=SecretStr("refresh-0"),
                access_expires_at=datetime.now(UTC)
                + timedelta(seconds=cloud.sign_in_seconds),
            )
        )

    def save_server(
        self,
        name: str,
        url: str,
        models: list[str],
        *,
        key: str | None = None,
        provider: str | None = None,
    ) -> None:
        register_named_connection(
            name,
            provider or ("openai_compatible" if key else "local"),
            url,
            models,
            key,
            db_path=self.store,
        )

    def connect(
        self,
        server: str | None = None,
        model: str | None = None,
        *,
        wait: bool = True,
        environment: str | None = None,
        **settings: Any,
    ) -> Running:
        """Say yes and connect, through the functions the onex CLI and TUI use."""
        from omnimarket.models.model_own_computer import (
            ModelOwnComputerConnectRequest,
            ModelOwnComputerSettings,
        )
        from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_computer_cli import (
            choose_own_computer,
            create_own_computer_container,
        )
        from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_computer_connect import (
            HandlerOwnComputerConnect,
            OwnComputerSwitch,
        )

        choice = choose_own_computer(self.onex, server=server, model=model)
        connection = choice.connection
        if environment is not None:
            connection = connection.model_copy(update={"environment": environment})
        records: list[Any] = []
        switch = OwnComputerSwitch(on_change=records.append)
        fast = ModelOwnComputerSettings.model_validate({**FAST, **settings})
        run = Running(
            handler=HandlerOwnComputerConnect(
                create_own_computer_container(self.onex, switch, fast)
            ),
            switch=switch,
            request=ModelOwnComputerConnectRequest(onex_home=self.onex, yes=connection),
            records=records,
        )
        self.running.append(run)
        run.start()
        if wait:
            assert until(lambda: self.state() == "connected"), records
        return run

    def record(self) -> Any:
        from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_computer_state import (
            own_computer_state,
        )

        return own_computer_state(self.onex)

    def state(self) -> str:
        return str(self.record().state)

    @property
    def name(self) -> str:
        return str(self.record().computer_id)


#: What a person's own shell would give onex, and which source this run tests; no other setting.
_KEPT = (
    "PATH",
    "PYTHONPATH",
    "HOME",
    "ONEX_ENVIRONMENTS_FILE",
    "SSL_CERT_FILE",
    "NO_PROXY",
    "ONEX_ENV",
)


#: What a terminal draws with: colors, places, titles.
_DRAWING = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))")


class Terminal:
    """A real ``onex cloud`` process on its own pseudo-terminal, or with no terminal at all."""

    #: Every process of the present test, so that a failed test leaves none behind.
    started: ClassVar[list[subprocess.Popen[bytes]]] = []

    def __init__(
        self,
        *words: str,
        terminal: bool = True,
        group: str = "cloud",
        code: str | None = None,
    ) -> None:
        code = (
            code
            or {
                "cloud": "from omnimarket.cli.cli_cloud import cloud_group as c; c()",
                "logout": "from omnimarket.nodes.node_onex_sign_in_effect.cli import logout_command as c; c()",
            }[group]
        )
        self.said = ""
        self._mine: int | None = None
        theirs: int | None = None
        if terminal:
            self._mine, theirs = pty.openpty()
        self.process = subprocess.Popen(
            [sys.executable, "-c", code, *words],
            stdin=theirs if terminal else subprocess.DEVNULL,
            stdout=theirs if terminal else subprocess.PIPE,
            stderr=theirs if terminal else subprocess.STDOUT,
            env={"TERM": "xterm-256color"}
            | {k: os.environ[k] for k in _KEPT if k in os.environ},
            start_new_session=True,
            preexec_fn=_own_terminal if terminal else None,
        )
        self.started.append(self.process)
        if theirs is not None:
            os.close(theirs)

    def reads(self, words: str, seconds: float = 40.0) -> bool:
        """Whether the person sees ``words`` in time."""
        return until(lambda: words in _DRAWING.sub("", self._screen()), seconds)

    def _screen(self) -> str:
        while self._mine is not None and select.select([self._mine], [], [], 0)[0]:
            try:
                more = os.read(self._mine, 4096)
            except OSError:
                break
            if not more:
                break
            self.said += more.decode(errors="replace").replace("\r\n", "\n")
        return self.said

    def types(self, words: str) -> None:
        assert self._mine is not None
        os.write(self._mine, words.encode())

    def close_window(self) -> None:
        assert self._mine is not None
        os.close(self._mine)
        self._mine = None

    def ends(self, seconds: float = 60.0) -> int:
        """The exit code; what was said is in ``said``."""
        if self._mine is None and self.process.stdout is not None:
            self.said += self.process.communicate(timeout=seconds)[0].decode()
        else:
            assert until(
                lambda: (self._screen(), self.process.poll())[1] is not None, seconds
            ), f"still running: {self.said}"
            self._screen()
        return int(self.process.wait(1))


def _own_terminal() -> None:
    """The terminal on stdin is this process's own, so closing it reaches the process."""
    import fcntl
    import termios

    fcntl.ioctl(0, termios.TIOCSCTTY, 0)


@pytest.fixture(scope="session")
def certificate(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    return make_certificate(tmp_path_factory.mktemp("cloud-certificate"))


@pytest.fixture
def cloud(certificate: tuple[Path, Path]) -> Iterator[StandInCloud]:
    with StandInCloud(certificate) as stand_in:
        yield stand_in


@pytest.fixture
def computer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cloud: StandInCloud,
    certificate: tuple[Path, Path],
) -> Iterator[Computer]:
    """Signed in to the stand-in ``dev``, with nothing connected."""
    mine = Computer(home=tmp_path / "home", cloud=cloud)
    mine.onex.mkdir(parents=True, mode=0o700)
    mine.store.parent.mkdir(parents=True)
    environments = tmp_path / "environments.json"
    write_environments(environments, {"dev": cloud})
    monkeypatch.setenv("HOME", str(mine.home))
    monkeypatch.setenv("ONEX_ENVIRONMENTS_FILE", str(environments))
    monkeypatch.setenv("SSL_CERT_FILE", str(certificate[0]))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.delenv("ONEX_ENV", raising=False)
    # Computed from the real home when the module is first imported, before HOME changed above.
    monkeypatch.setattr(
        "omnimarket.projection.sqlite_database._DEFAULT_EVIDENCE_DB_PATH", mine.store
    )
    # The root conftest gives the key store a file of its own; a real process has one for both.
    monkeypatch.setattr(
        "omnimarket.inference.local_byok_credential_adapter.default_evidence_db_path",
        lambda: mine.store,
    )
    mine.sign_in()
    yield mine
    while Terminal.started:
        process = Terminal.started.pop()
        if process.poll() is None:
            process.kill()
            process.wait(10)
    for run in mine.running:
        run.stop()
    for run in mine.running:
        if run.failure is None and run.result is None:
            run.ended()
