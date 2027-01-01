# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex cloud connect`` and ``onex cloud disconnect``, and the parts they put together (OMN-28703).

The onex TUI calls the same functions: ``choose_own_computer`` for the question,
``hold_own_computer`` for the connection and ``end_own_computer`` for its end.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import os
import signal
import sqlite3
import sys
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import click
from omnibase_core.cli.cli_user_config import user_config_path
from omnibase_core.container import ModelONEXContainer
from omnibase_core.enums.enum_core_error_code import EnumCoreErrorCode
from omnibase_core.errors.model_onex_error import ModelOnexError
from omnibase_core.models.delegation.wire import (
    ModelInferenceIntent,
    ModelInferenceResponseData,
)
from omnibase_core.utils.util_run_coro_sync import run_coro_sync

from omnimarket.cloud.model_cloud_delegation import ModelCloudDelegationReceipt
from omnimarket.handlers.cli_failure import log_detail, shown_path
from omnimarket.models.model_own_computer import (
    EnumOwnComputerReason,
    EnumOwnComputerState,
    ModelOwnComputerChoice,
    ModelOwnComputerCommand,
    ModelOwnComputerConnectRequest,
    ModelOwnComputerConnectResult,
    ModelOwnComputerRecord,
    ModelOwnComputerSettings,
    ModelOwnComputerStateRequest,
    ModelOwnComputerYes,
    ModelOwnServer,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.environment_choice import (
    chosen_environment_name,
    sign_in_command,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
    load_sign_in_environments,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
    StoreSignInSession,
)
from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_computer_state import (
    HandlerOwnComputerState,
    OwnComputerRecord,
    cloud_command_for,
    disconnect_own_computer,
    own_computer_lines,
    own_computer_state,
    own_computer_words,
    reason_words,
    still_counted,
)
from omnimarket.nodes.node_own_computer_connect_effect.protocols.protocol_own_computer import (
    ProtocolLocalModelsFile,
    ProtocolModelAnswer,
    ProtocolModelList,
    ProtocolOwnComputerRecord,
    ProtocolOwnModelServers,
    ProtocolSignedIn,
    ProtocolSignIns,
)

if TYPE_CHECKING:
    from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_computer_connect import (
        OwnComputerSwitch,
    )

_STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
_ONEX_HOME = click.option(
    "--onex-home",
    type=click.Path(path_type=Path),
    default=None,
    help="Override the ~/.onex root.",
)


class HandlerOwnComputerCli:
    """What a person asks for in a terminal, and what is said back."""

    def handle(self, request: ModelOwnComputerCommand) -> ModelOwnComputerRecord:
        """Do it and say how it went; the state afterwards comes back."""
        try:
            return self._done(request)
        except ModelOnexError as exc:  # such as a connection file nobody can read
            raise click.ClickException(str(exc.message)) from exc

    def _done(self, request: ModelOwnComputerCommand) -> ModelOwnComputerRecord:
        if request.action == "connect":
            _connect(request.onex_home, request.server, request.model)
        elif request.action == "disconnect":
            words, failed = end_own_computer(request.onex_home)
            if failed:
                raise click.ClickException(words)
            click.echo(words)
        else:
            click.echo(own_computer_words(own_computer_state(request.onex_home)))
        reader = HandlerOwnComputerState()
        return reader.handle(ModelOwnComputerStateRequest(onex_home=request.onex_home))

    def add_to(self, group: click.Group) -> None:
        """Add the connect and disconnect commands to the group."""
        group.add_command(connect_command)
        group.add_command(disconnect_command)

    def show_state(self, onex_home: Path) -> None:
        """The one line ``onex cloud status`` says about this computer.

        Nothing for a signed-out person whose computer was never connected: there is no state yet.
        """
        try:
            state = own_computer_state(onex_home)
            never = state.agreed is None and not still_counted(state)
        except ModelOnexError as exc:  # said, and the command goes on with the rest
            click.echo(str(exc.message))
            return
        if never and not signed_in_here(onex_home):
            return
        self.handle(ModelOwnComputerCommand(action="status", onex_home=onex_home))

    def say_own_computer(
        self, receipt: ModelCloudDelegationReceipt, onex_home: Path | None
    ) -> None:
        """Under a receipt: the one sentence of a task that needed the person's own computer."""
        for line in own_computer_lines(receipt, onex_home):
            click.echo(line, err=True)


@click.command("connect")
@click.argument("server", required=False)
@click.option("--model", default=None, help="The one model that answers cloud tasks.")
@_ONEX_HOME
def connect_command(
    server: str | None, model: str | None, onex_home: Path | None
) -> None:
    """Let your own model server answer this account's cloud tasks.

    SERVER is a saved Local Provider or OpenAI-Compatible server; leave it out
    when you have one. onex asks before the first connection. Cloud tasks of the
    account can then come to this computer; when several are connected, only one
    of them gets the tasks. The server's address and key stay on this computer.

    The connection lasts while this command runs: Ctrl+C, onex cloud disconnect
    or onex logout ends it. It works in cloud dev only for now: run
    onex --dev cloud connect. A computer that is switched off, asleep or cut off
    without a disconnect still counts as connected for up to 900 seconds; tasks
    sent to it in that time end with an error.
    """
    asked = HandlerOwnComputerCli()
    asked.handle(
        ModelOwnComputerCommand(
            action="connect",
            onex_home=onex_home or user_config_path().parent,
            server=server,
            model=model,
        )
    )


@click.command("disconnect")
@_ONEX_HOME
def disconnect_command(onex_home: Path | None) -> None:
    """Stop this computer from answering cloud tasks."""
    asked = HandlerOwnComputerCli()
    asked.handle(
        ModelOwnComputerCommand(
            action="disconnect", onex_home=onex_home or user_config_path().parent
        )
    )


def signed_in_here(onex_home: Path) -> bool:
    """Whether somebody is signed in to the environment this onex uses."""
    sign_ins = StoreSignInSession(onex_home=onex_home)
    try:
        default = load_sign_in_environments()[0]
        environment = chosen_environment_name(sign_ins.chosen_environment(), default)
        return sign_ins.load(environment) is not None
    except ModelOnexError:  # a sign-in or a file nobody can read is none
        return False


def choose_own_computer(
    onex_home: Path, *, server: str | None = None, model: str | None = None
) -> ModelOwnComputerChoice:
    """The connection these words mean. Reads this computer only; sends nothing."""
    default, environments = load_sign_in_environments()
    sign_ins = StoreSignInSession(onex_home=onex_home)
    environment = chosen_environment_name(sign_ins.chosen_environment(), default)
    settings = ModelOwnComputerSettings.model_validate({})
    if environment not in settings.environments:
        raise _refused(settings.reasons[EnumOwnComputerReason.NOT_OFFERED_HERE])
    if environment not in environments:
        raise _refused(f"onex knows no environment named {environment}.")
    session = sign_ins.load(environment)
    if session is None:
        raise _refused(
            f"Sign in first: run {sign_in_command(environment)}. Nothing was sent."
        )
    servers = _own_model_servers()
    try:
        saved = servers.saved()
        if not saved or server not in (None, *(one.name for one in saved)):
            servers.check_models_file()  # it may stand in a file that cannot be read
    except Exception as exc:  # whatever is wrong with the files, one sentence says it
        log_detail("onex cloud connect", type(exc).__name__)
        raise _refused(servers_unread_words(exc)) from exc
    chosen = _chosen_server(saved, server, cloud_command_for(environment))
    named = _chosen_model(chosen, model)
    held = OwnComputerRecord(onex_home).named()
    connection = ModelOwnComputerYes(
        environment=environment,
        account=session.subject,
        server=chosen.name,
        server_fingerprint=servers.fingerprint(chosen, held.computer_id),
        model=named,
    )
    return ModelOwnComputerChoice(
        connection=connection,
        question=settings.question.format(model=named),
        already_agreed=held.agreed == connection,
    )


def servers_unread_words(error: Exception, *, app: bool = False) -> str:
    """Which file cannot be read and what to do, as far as onex can tell."""
    # Loaded only here: they bring the inference package, which slows the start of the onex TUI.
    from omnimarket.handlers.local_settings_file import (
        LocalSettingsUnreadableError,
        is_settings_damage,
        settings_unreadable_words,
    )
    from omnimarket.inference.local_byok_credential_adapter import (
        LocalByokCredentialStore,
    )
    from omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup import (
        HandlerModelSetup,
    )

    if isinstance(error, LocalSettingsUnreadableError) or (
        isinstance(error, sqlite3.DatabaseError) and is_settings_damage(error)
    ):
        return settings_unreadable_words(LocalByokCredentialStore().db_path)
    try:
        _own_model_servers().check_models_file()
    except ModelOnexError as exc:
        return str(exc.message)
    settings = ModelOwnComputerSettings.model_validate({})
    by_hand = HandlerModelSetup().overrides_path()
    files = (
        f"{shown_path(LocalByokCredentialStore().db_path)} and {shown_path(by_hand)}"
    )
    said = (
        f"{settings.reasons[EnumOwnComputerReason.SETTINGS_UNREADABLE]} "
        f"The files are {files}."
    )
    if not app:
        return said
    step = settings.try_again.format(connect=settings.steps["app"]["connect"])
    return f"{said} {step}"


def own_servers() -> tuple[ModelOwnServer, ...]:
    """The saved model servers of this person that can answer cloud tasks."""
    return _own_model_servers().saved()


def end_own_computer(onex_home: Path, *, app: bool = False) -> tuple[str, bool]:
    """Disconnect, whichever onex holds the connection: what to say, and whether it failed."""
    ended = disconnect_own_computer(onex_home)
    now = own_computer_state(onex_home)
    if ended is False:
        return (
            "The connection did not end in time. Close the onex that holds it."
            if app
            else "The connection did not end in time. Close the onex that holds it, then "
            f"run {cloud_command_for(now.environment, 'status')}."
        ), True
    return own_computer_words(now, app=app), still_counted(now)


def how_it_ended(
    onex_home: Path, ended: ModelOwnComputerConnectResult, *, app: bool = False
) -> tuple[str, bool]:
    """What to say after a connection of this onex, and whether it failed."""
    after = own_computer_state(onex_home)
    # The file can hold the state of another onex, which still tries; this one does not.
    now: dict[str, object] = {
        "state": EnumOwnComputerState.NOT_CONNECTED,
        "reason": ended.reason,
        "retrying": False,
    }
    if ended.reason is EnumOwnComputerReason.ALREADY_CONNECTED:
        now["sessions"] = {}  # those of the other onex are alive: nobody disconnected
    said = after.model_copy(update=now)
    asked_to = ended.reason is EnumOwnComputerReason.DISCONNECTED
    return own_computer_words(said, app=app), not asked_to or still_counted(after)


def disconnect_before_sign_out(onex_home: Path, *, environment: str) -> None:
    """End a connection to ``environment``; whatever happens here, the sign-out goes on.

    Says so when the connection did not end in time, when the cloud did not confirm its end, or when
    its file cannot be used. It cannot say that
    another onex still holds a lock file that was replaced since: nothing here can see that.
    """
    try:
        ended = disconnect_own_computer(onex_home, environment=environment)
        why = "the connection did not end in time: close the onex that holds it."
        now = own_computer_state(onex_home)
        # After a damaged file nobody knows the environment.
        same = now.environment in (environment, None)
        if ended is not False and same and still_counted(now):
            if now.reason is not EnumOwnComputerReason.STOPPED_ABRUPTLY:
                # Who signs out is not told how to connect again.
                now = now.model_copy(
                    update={"reason": EnumOwnComputerReason.DISCONNECTED}
                )
            click.echo(own_computer_words(now))
    except ModelOnexError as exc:
        ended, why = False, str(exc.message)
    if ended is False:
        click.echo(f"This computer may still be connected to the cloud, as {why}")


def _chosen_server(
    servers: tuple[ModelOwnServer, ...], name: str | None, connect: str
) -> ModelOwnServer:
    if not servers:
        raise _refused(
            "No model server of your own is saved. Add one with: "
            "onex models add local --url <address> --model <model>"
        )
    known = ", ".join(server.name for server in servers)
    if name is None:
        if len(servers) > 1:
            raise _refused(f"Name the server: {connect} <server>. Yours are: {known}.")
        return servers[0]
    for server in servers:
        if server.name == name:
            return server
    raise _refused(
        f"{name} is not one of your saved model servers. Yours are: {known}."
    )


def _chosen_model(server: ModelOwnServer, model: str | None) -> str:
    known = ", ".join(server.models) or "none"
    if model is None:
        if len(server.models) != 1:
            raise _refused(
                f"Name the model with --model. Saved for {server.name}: {known}."
            )
        return server.models[0]
    if model not in server.models:
        raise _refused(
            f"{model} is not a saved model of {server.name}. Saved: {known}."
        )
    return model


def _connect(onex_home: Path, server: str | None, model: str | None) -> None:
    """Ask, connect, and stay until the person ends it."""
    now = own_computer_state(onex_home)
    if now.retrying or now.state is not EnumOwnComputerState.NOT_CONNECTED:
        settled = now.model_copy(update={"retrying": False})
        already = reason_words(EnumOwnComputerReason.ALREADY_CONNECTED, settled)
        raise click.ClickException(f"{own_computer_words(now)} {already}")
    choice = choose_own_computer(onex_home, server=server, model=model)
    if not choice.already_agreed:
        if not sys.stdin.isatty():
            connect = cloud_command_for(choice.connection.environment)
            raise click.ClickException(
                "onex asks before it connects this computer, and there is no terminal to ask "
                f"in. Run {connect} in a terminal. Nothing was sent."
            )
        if not click.confirm(choice.question, default=False):
            click.echo(reason_words(EnumOwnComputerReason.NOT_AGREED, now))
            return
    try:
        ended = hold_own_computer(
            onex_home, choice.connection, on_change=_tell, begin=_stop_on_signals
        )
        sentence, failed = how_it_ended(onex_home, ended)
    except ModelOnexError as exc:
        # Said here: a model call that still hangs must not keep the terminal.
        sentence, failed = str(exc.message), True
    with contextlib.suppress(OSError):
        click.echo(f"Error: {sentence}" if failed else sentence, err=failed)
    let_threads_end(failed=failed)
    if failed:
        sys.exit(1)


def _stop_on_signals(
    loop: asyncio.AbstractEventLoop, switch: OwnComputerSwitch
) -> None:
    for one in _STOP_SIGNALS:
        loop.add_signal_handler(one, switch.stop)


def hold_own_computer(
    onex_home: Path,
    connection: ModelOwnComputerYes,
    *,
    on_change: Callable[[ModelOwnComputerRecord], None],
    begin: Callable[[asyncio.AbstractEventLoop, OwnComputerSwitch], None],
    app: bool = False,
) -> ModelOwnComputerConnectResult:
    """Hold the connection in an event loop of its own until it ends.

    ``begin`` gets that loop and the switch that ends the connection, before it starts.
    """
    # Imported here: the other cloud commands need none of the gateway code.
    from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_computer_connect import (
        HandlerOwnComputerConnect,
        OwnComputerSwitch,
    )

    switch = OwnComputerSwitch(on_change=on_change)
    handler = HandlerOwnComputerConnect(
        create_own_computer_container(onex_home, switch, app=app)
    )
    loop = asyncio.new_event_loop()
    try:
        begin(loop, switch)
        return loop.run_until_complete(
            handler.handle(
                ModelOwnComputerConnectRequest(onex_home=onex_home, yes=connection)
            )
        )
    finally:
        loop.close()


def _tell(record: ModelOwnComputerRecord) -> None:
    if record.reason is EnumOwnComputerReason.DISCONNECTED:
        return  # said once, at the end
    with contextlib.suppress(OSError):  # the terminal may be closed already
        click.echo(own_computer_words(record))
        if record.state is EnumOwnComputerState.CONNECTED:
            click.echo("Keep this window open. Press Ctrl+C to disconnect.")


def let_threads_end(*, failed: bool) -> None:
    """The last step of a process: a model call that still hangs must not keep the terminal."""
    settings = ModelOwnComputerSettings.model_validate({})
    until = time.monotonic() + settings.threads_end_seconds
    for thread in threading.enumerate():
        if thread is not threading.current_thread() and not thread.daemon:
            thread.join(max(until - time.monotonic(), 0.0))
            if thread.is_alive():
                with contextlib.suppress(OSError):
                    sys.stdout.flush()
                    sys.stderr.flush()
                os._exit(int(failed))


class _SignIns:
    """The sign-in kept by onex, renewed the way every other onex command renews it."""

    def __init__(self, onex_home: Path) -> None:
        self._store = StoreSignInSession(onex_home=onex_home)
        # Read once: a connection stays with the addresses it began with.
        self._environments = functools.cache(load_sign_in_environments)

    def session(self, environment: str, refused: str | None) -> ProtocolSignedIn | None:
        from omnimarket.nodes.node_onex_sign_in_effect.cli import _refreshed
        from omnimarket.nodes.node_onex_sign_in_effect.handlers.handler_onex_sign_in import (
            HandlerOnexSignIn,
            open_sign_in_client,
        )

        with self._store.one_at_a_time(), open_sign_in_client() as client:
            session = self._store.load(environment)
            if session is None:
                return None
            if session.access_token.get_secret_value() == refused:
                # The cloud ended it before its time: from now on it counts as run out.
                session = session.model_copy(
                    update={"access_expires_at": datetime.now(UTC)}
                )
            service = HandlerOnexSignIn(
                environment=self._environments()[1][environment], http=client
            )
            return _refreshed(self._store, service, session)

    def gateway(self, environment: str) -> str:
        """The address of the environment's cloud, from the same one read."""
        return self._environments()[1][environment].gateway


class _ModelAnswer:
    """One inference call for each task; the task's own time is its limit."""

    def answer(self, intent: ModelInferenceIntent) -> ModelInferenceResponseData:
        from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_inference_intent import (
            HandlerInferenceIntent,
        )

        handler = HandlerInferenceIntent()
        handler.stated_ceiling_s = intent.timeout_seconds
        return handler.handle(intent)


def _holding(parts: dict[type, object]) -> ModelONEXContainer:
    container = ModelONEXContainer()
    for interface, instance in parts.items():
        run_coro_sync(
            container.service_registry.register_instance(
                interface=interface, instance=instance
            )
        )
    return container


def _own_model_servers() -> ProtocolOwnModelServers:
    from omnimarket.handlers.handler_endpoint_catalog import HandlerEndpointCatalog
    from omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup import (
        HandlerModelSetup,
    )
    from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_model_server import (
        HandlerOwnModelServer,
    )

    return HandlerOwnModelServer(
        _holding(
            {
                ProtocolModelAnswer: _ModelAnswer(),
                ProtocolModelList: HandlerEndpointCatalog(),
                ProtocolLocalModelsFile: HandlerModelSetup(),
            }
        )
    )


def create_own_computer_container(
    onex_home: Path,
    switch: OwnComputerSwitch,
    settings: ModelOwnComputerSettings | None = None,
    *,
    app: bool = False,
) -> ModelONEXContainer:
    """What the connection needs, for the command or the app that holds it."""
    if settings is None:
        settings = ModelOwnComputerSettings.model_validate({})
    return _holding(
        {
            type(switch): switch,
            ModelOwnComputerSettings: settings,
            ProtocolOwnComputerRecord: OwnComputerRecord(onex_home, app=app),
            ProtocolOwnModelServers: _own_model_servers(),
            ProtocolSignIns: _SignIns(onex_home),
        }
    )


def _refused(sentence: str) -> ModelOnexError:
    return ModelOnexError(sentence, error_code=EnumCoreErrorCode.INVALID_CONFIGURATION)


__all__ = [
    "HandlerOwnComputerCli",
    "choose_own_computer",
    "connect_command",
    "create_own_computer_container",
    "disconnect_before_sign_out",
    "disconnect_command",
    "end_own_computer",
    "hold_own_computer",
    "how_it_ended",
    "let_threads_end",
    "own_servers",
    "servers_unread_words",
    "signed_in_here",
]
