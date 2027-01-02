# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether this computer is connected, said the same everywhere, and how any onex on it ends that (OMN-28703).

``own-computer.json`` is written only by the process that holds ``own-computer.lock``. A state without
a holder is not believed: that process was killed. The lock file's text is the run asked to stop, so
any onex on this computer can end the connection without knowing which process holds it.
"""

from __future__ import annotations

import contextlib
import fcntl
import secrets
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import IO

from omnibase_core.cli.cli_user_config import user_config_path
from omnibase_core.enums.enum_core_error_code import EnumCoreErrorCode
from omnibase_core.errors.model_onex_error import ModelOnexError
from pydantic import ValidationError

from omnimarket.cloud.model_cloud_delegation import ModelCloudDelegationReceipt
from omnimarket.models.model_own_computer import (
    EnumOwnComputerReason,
    EnumOwnComputerState,
    ModelOwnComputerRecord,
    ModelOwnComputerSettings,
    ModelOwnComputerStateRequest,
)
from omnimarket.models.model_tenant_machine_model import (
    OWN_MACHINE_AWAY_MARKER,
    OWN_MACHINE_AWAY_RULE,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.environment_choice import (
    FLAG_OFF_PROD,
    badge_for,
    sign_in_command,
)

#: The session in place of those that were lost with a damaged file.
_DAMAGED = "unknown-damaged"
_LOCK_TRIES = 20


class HandlerOwnComputerState:
    """Reads the state. It asks nobody and sends nothing."""

    def handle(self, request: ModelOwnComputerStateRequest) -> ModelOwnComputerRecord:
        return OwnComputerRecord(request.onex_home).read()


class OwnComputerRecord:
    """Reads, writes and guards this computer's connection state."""

    def __init__(self, onex_home: Path, *, app: bool = False) -> None:
        #: Whether the onex TUI holds this connection: its sentences name no terminal command.
        self._app = app
        self.path = onex_home / "own-computer.json"
        self.delivery_store = onex_home / "own-computer-delivery.sqlite3"
        self._lock = onex_home / "own-computer.lock"

    def read(self) -> ModelOwnComputerRecord:
        """What is true now; a computer never connected gets a new random name, not saved yet."""
        record = self._saved() or self._not_readable() or _never_connected()
        if (_ended(record) and not record.retrying) or self.held():
            return record
        # Read again: the holder may have ended properly between the two looks. Nobody tries now.
        record = (self._saved() or record).model_copy(update={"retrying": False})
        if _ended(record):
            return record
        return record.model_copy(
            update={
                "left_open": False,
                "state": EnumOwnComputerState.NOT_CONNECTED,
                "reason": EnumOwnComputerReason.STOPPED_ABRUPTLY,
            }
        )

    def named(self) -> ModelOwnComputerRecord:
        """The state, with this computer's random name kept from now on, also after a damaged file."""
        if self._saved() is None:
            self.write(self._not_readable() or _never_connected())
        return self.read()

    def write(self, record: ModelOwnComputerRecord) -> None:
        """Replace the file in one step: a crash leaves the old state or the new one."""
        part = self.path.with_name(f".{self.path.name}.{secrets.token_hex(6)}")
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            part.touch(mode=0o600)
            part.write_text(record.model_dump_json(indent=2), encoding="utf-8")
            part.replace(self.path)
        except OSError as exc:
            part.unlink(missing_ok=True)
            raise ModelOnexError(
                f"onex cannot write {self.path} ({exc.strerror or exc}). Check the folder's "
                "permissions and free space.",
                error_code=EnumCoreErrorCode.PERMISSION_DENIED,
            ) from exc

    @contextlib.contextmanager
    def only_one(self, wait_seconds: float) -> Iterator[bool]:
        """True while this process alone may connect; False when another onex is connected."""
        path = self._lock
        try:
            self._lock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            # Made here, for this person only: SQLite gives its side files the mode of the store.
            for path in (self.delivery_store, self._lock):
                path.touch(mode=0o600)
                path.chmod(0o600)
            lock = self._lock.open("a+", encoding="utf-8")
        except OSError as exc:
            raise self._no_access("open", exc, path) from exc
        with lock:
            yield self._take(lock, wait_seconds)

    @staticmethod
    def _take(lock: IO[str], wait_seconds: float) -> bool:
        for _ in range(_LOCK_TRIES):
            # A look at the state holds the lock for a moment; a connection holds it on.
            with contextlib.suppress(BlockingIOError):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return True
            time.sleep(wait_seconds / _LOCK_TRIES)
        return False

    def words(self, record: ModelOwnComputerRecord) -> str:
        """One sentence for a state that the file may not hold."""
        return own_computer_words(record, app=self._app)

    def held(self) -> bool:
        """Whether some onex on this computer holds the connection."""
        try:
            with self._lock.open("r", encoding="utf-8") as lock:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        except FileNotFoundError:
            return False
        except OSError as exc:
            raise self._no_access("read", exc) from exc
        return False

    def ask_to_stop(self, run_id: str) -> None:
        try:
            self._lock.write_text(run_id, encoding="utf-8")
        except OSError as exc:
            raise self._no_access("write", exc) from exc

    def _no_access(
        self, what: str, exc: OSError, path: Path | None = None
    ) -> ModelOnexError:
        return ModelOnexError(
            f"onex cannot {what} the connection file {path or self._lock} "
            f"({exc.strerror or exc}): check its owner and its permissions.",
            error_code=EnumCoreErrorCode.PERMISSION_DENIED,
        )

    def asked_to_stop(self, run_id: str) -> bool:
        try:
            return self._lock.read_text(encoding="utf-8") == run_id
        except OSError:
            # The folder is gone, and the sign-in with it: end the connection.
            return True

    def _saved(self) -> ModelOwnComputerRecord | None:
        """None: there is no file, or it is damaged."""
        try:
            return ModelOwnComputerRecord.model_validate_json(self.path.read_bytes())
        except (FileNotFoundError, ValidationError):
            return None
        except OSError as exc:
            raise self._no_access("read", exc, self.path) from exc

    def _not_readable(self) -> ModelOwnComputerRecord | None:
        """What is known when the file is damaged: until when the cloud can count what was in it."""
        try:
            written = datetime.fromtimestamp(self.path.stat().st_mtime, UTC)
        except FileNotFoundError:
            return None
        if self.held():
            raise ModelOnexError(
                f"the connection file {self.path} is damaged, and an onex on this computer holds a "
                "connection. Press Ctrl+C where it runs, or try again later.",
                error_code=EnumCoreErrorCode.CONFIGURATION_PARSE_ERROR,
            )
        settings = ModelOwnComputerSettings.model_validate({})
        until = written + timedelta(seconds=settings.still_counted_seconds)
        return _never_connected().model_copy(update={"sessions": {_DAMAGED: until}})


def _ended(record: ModelOwnComputerRecord) -> bool:
    """Whether the run in the file has said how it ended; else only its lock tells that it lives."""
    return record.state is EnumOwnComputerState.NOT_CONNECTED and not record.left_open


def _never_connected() -> ModelOwnComputerRecord:
    return ModelOwnComputerRecord(computer_id=f"onex-{secrets.token_hex(8)}")


def own_computer_state(onex_home: Path) -> ModelOwnComputerRecord:
    reader = HandlerOwnComputerState()
    return reader.handle(ModelOwnComputerStateRequest(onex_home=onex_home))


def disconnect_own_computer(
    onex_home: Path, *, environment: str | None = None
) -> bool | None:
    """End the connection, whichever onex on this computer holds it, and wait for its detach.

    None: nothing was connected (to ``environment``, when one is named). False: it did not end in time.
    """
    state = OwnComputerRecord(onex_home)
    record = state.read()
    if not state.held():
        return None
    if environment is not None and record.environment != environment:
        return None
    settings = ModelOwnComputerSettings.model_validate({})
    asked: str | None = None
    until = time.monotonic() + settings.stop_check_seconds + 2 * settings.detach_seconds
    while time.monotonic() < until:
        if not state.held():
            return True
        # A connection that has just taken the lock writes its run next: until then the file names
        # the run before it, so look again and ask each run that is named.
        run_id = state.read().run_id
        if run_id is not None and run_id != asked:
            state.ask_to_stop(run_id)
            asked = run_id
        time.sleep(settings.stop_check_seconds / 5)
    return False


def own_computer_words(record: ModelOwnComputerRecord, *, app: bool = False) -> str:
    """The state in words, the same wherever it is shown but for the steps: ``app`` is the onex TUI.
    It names the environment."""
    if record.state is EnumOwnComputerState.NOT_CONNECTED:
        reason = record.reason or EnumOwnComputerReason.DISCONNECTED
        # That sentence names the 900 seconds itself, so it is said only while they run.
        abrupt = reason is EnumOwnComputerReason.STOPPED_ABRUPTLY
        if abrupt and not still_counted(record):
            reason = EnumOwnComputerReason.DISCONNECTED
        said = reason_words(reason, record, app=app)
        if abrupt or record.left_open or not still_counted(record):
            return said
        settings = ModelOwnComputerSettings.model_validate({})
        note = settings.still_counted.format(
            seconds=f"{settings.still_counted_seconds:.0f}"
        )
        return f"{said} {note}"
    where = _where(record.environment)
    if record.state is EnumOwnComputerState.CONNECTING:
        return f"This computer is connecting to {where}; it gets no cloud tasks yet."
    return (
        f"This computer is connected to {where} and can answer with {record.model} on "
        f"{record.server}. If another computer of this account is connected too, only "
        "one of them gets the tasks."
    )


def still_counted(record: ModelOwnComputerRecord) -> bool:
    """Whether the cloud can still send tasks here after a disconnect it did not confirm."""
    return any(datetime.now(UTC) < until for until in record.sessions.values())


def cloud_command_for(environment: str | None, command: str = "connect") -> str:
    """The cloud command as it is typed for ``environment``: plain onex means prod."""
    return f"onex{FLAG_OFF_PROD.get(environment or 'prod', '')} cloud {command}"


def reason_words(
    reason: EnumOwnComputerReason, record: ModelOwnComputerRecord, *, app: bool = False
) -> str:
    """Why, and then either that onex keeps trying or how the person tries again."""
    settings = ModelOwnComputerSettings.model_validate({})
    steps = settings.steps["app" if app else "terminal"]
    sign_in = sign_in_command(record.environment or "prod")
    connect = cloud_command_for(record.environment)
    said = settings.reasons[reason]
    if record.retrying:
        said = f"{said} {settings.keeps_trying}"
    elif reason in settings.try_again_after:
        said = f"{said} {settings.try_again}"
    return said.format(
        server=record.server,
        model=record.model,
        where=_where(record.environment),
        sign_in=steps["sign_in"].format(command=sign_in),
        sign_in_other=steps["sign_in_other"].format(command=sign_in),
        connect=steps["connect"].format(command=connect),
        disconnect=steps["disconnect"].format(
            command=cloud_command_for(record.environment, "disconnect")
        ),
    )


def told_plainly(
    receipt: ModelCloudDelegationReceipt, onex_home: Path | None
) -> ModelCloudDelegationReceipt:
    """The receipt as it is shown: one sentence where the cloud wrote a code of a person's own computer.

    The same object comes back when no own computer was involved. The saved receipt stays as it came.
    """
    notes = ModelOwnComputerSettings.model_validate({}).task_notes
    said = " ".join(
        text
        for text in (
            receipt.terminal_failure_code,
            receipt.terminal_failure_class,
            receipt.terminal_failure_reason,
            receipt.terminal_remediation,
        )
        if text
    )
    code = next((code for code in notes if code in said), None)
    if code is not None:
        return receipt.model_copy(
            update={
                "terminal_failure_code": None,
                "terminal_failure_class": None,
                "terminal_failure_reason": None,
                "terminal_remediation": notes[code],
            }
        )
    if _answered_elsewhere(receipt, onex_home):
        return receipt.model_copy(
            update={"own_machine_away": notes["another_computer"]}
        )
    # A failed task says it at the end of its reason, where the computer can stand with its internal
    # name. The cause before it stays, with its own next step, and so do the names of failed checks,
    # which the orchestrator writes behind a refusal.
    reason, away, behind = (receipt.terminal_failure_reason or "").partition(
        OWN_MACHINE_AWAY_MARKER
    )
    reason += "".join(behind.partition("; failed_checks=")[1:])
    if away:
        return receipt.model_copy(
            update={
                "own_machine_away": notes["own_machine_away_failed"],
                "terminal_failure_reason": reason or None,
            }
        )
    if receipt.own_machine_away is None:
        return receipt
    return receipt.model_copy(
        update={
            "own_machine_away": notes[OWN_MACHINE_AWAY_RULE],
            "rule_evaluations": tuple(
                evaluation
                for evaluation in receipt.rule_evaluations
                if evaluation.rule != OWN_MACHINE_AWAY_RULE
            ),
        }
    )


def causes(
    told: ModelCloudDelegationReceipt, lines: tuple[str, ...]
) -> tuple[str, ...]:
    """``lines`` about why a task failed; none when one sentence stands in place of the cause."""
    notes = ModelOwnComputerSettings.model_validate({}).task_notes
    return () if told.terminal_remediation in notes.values() else lines


def _answered_elsewhere(
    receipt: ModelCloudDelegationReceipt, onex_home: Path | None
) -> bool:
    """Whether another computer of the account answered. Unknown while this one's own name
    cannot be read or was lost with a damaged file; then nothing is said."""
    if receipt.target_runtime_id is None:
        return False
    try:
        mine = own_computer_state(onex_home or user_config_path().parent)
    except ModelOnexError:
        return False
    return (
        _DAMAGED not in mine.sessions and receipt.target_runtime_id != mine.computer_id
    )


def own_computer_lines(
    receipt: ModelCloudDelegationReceipt, onex_home: Path | None
) -> tuple[str, ...]:
    """The sentence of a task that needed a person's own computer; none for every other task."""
    told = told_plainly(receipt, onex_home)
    if told is receipt:
        return ()
    return (str(told.own_machine_away or told.terminal_remediation),)


def _where(environment: str | None) -> str:
    badge = badge_for(environment) if environment else ""
    return f"cloud {environment}" if badge else "the cloud"


__all__ = [
    "HandlerOwnComputerState",
    "OwnComputerRecord",
    "causes",
    "cloud_command_for",
    "disconnect_own_computer",
    "own_computer_lines",
    "own_computer_state",
    "own_computer_words",
    "reason_words",
    "still_counted",
    "told_plainly",
]
