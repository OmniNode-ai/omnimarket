# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex login``, ``onex logout`` and ``onex settings`` -- a person's sign-in (OMN-25070).

    onex login                 sign in to the chosen environment (browser, or a code)
    onex login --no-browser    sign in with a short code typed on a web page
    onex logout                sign out of the chosen environment
    onex settings              the signed-in account, the environment, the dashboard
    onex settings --environment dev|staging|prod

These are a PERSON's sign-in, kept beside -- never replacing -- the machine
credential ``onex auth login`` stores for CI and services. The environments
and their addresses come from ``onex_environments.yaml``
(``service_sign_in_environments``); this file names none.

Other commands that need a signed-in person call
:func:`signed_in_session`, which refreshes an expired access token by itself
and, when it cannot, stops with "run onex login" instead of a stack trace.
"""

from __future__ import annotations

import json
import os
import sys
import webbrowser
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Final

import click
import httpx
from omnibase_core.enums.enum_core_error_code import EnumCoreErrorCode
from omnibase_core.errors.model_onex_error import ModelOnexError

from omnimarket.nodes.node_onex_sign_in_effect.handlers.handler_onex_sign_in import (
    HandlerOnexSignIn,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
    load_sign_in_environments,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
    StoreSignInSession,
)
from omnimarket.nodes.node_onex_sign_in_effect.models.model_sign_in_environment import (
    ModelSignInEnvironment,
)
from omnimarket.nodes.node_onex_sign_in_effect.models.model_sign_in_session import (
    ModelSignInSession,
)

__all__ = [
    "browser_can_open",
    "login_command",
    "logout_command",
    "settings_command",
    "settings_view",
    "signed_in_account",
    "signed_in_session",
]

_ENVIRONMENT_CHOICES: Final[tuple[str, ...]] = ("dev", "staging", "prod")
_HTTP_TIMEOUT_SECONDS: Final[float] = 10.0
_DAMAGED_SIGN_IN: Final = frozenset(
    {
        EnumCoreErrorCode.CONFIGURATION_NOT_FOUND,
        EnumCoreErrorCode.INVALID_CONFIGURATION,
    }
)
_RUN_LOGIN: Final[str] = "Not signed in. Run onex login first."


def _plain(exc: ModelOnexError) -> str:
    """The message a person reads: no error-code prefix, no traceback."""
    return str(exc.message)


def _onex_home() -> Path:
    return Path.home() / ".onex"


def _store() -> StoreSignInSession:
    return StoreSignInSession(onex_home=_onex_home())


def _http() -> httpx.Client:
    return httpx.Client(timeout=_HTTP_TIMEOUT_SECONDS, follow_redirects=False)


def _current_environment(store: StoreSignInSession) -> ModelSignInEnvironment:
    default, environments = load_sign_in_environments()
    chosen = store.chosen_environment() or default
    if chosen not in environments:
        raise click.ClickException(
            f"the chosen environment {chosen!r} is not available; onex can sign "
            f"in to: {', '.join(sorted(environments))}. Run onex settings "
            f"--environment {default}."
        )
    return environments[chosen]


def browser_can_open(
    *, no_browser: bool, environ: Mapping[str, str], platform: str
) -> bool:
    """Whether to try a browser at all, before trying to open one.

    No browser over ssh, on Linux with no display, or when asked; a browser
    that then fails to open falls back to the code sign-in as well.
    """
    if no_browser:
        return False
    if environ.get("SSH_CONNECTION") or environ.get("SSH_TTY"):
        return False
    if platform.startswith("linux") and not (
        environ.get("DISPLAY") or environ.get("WAYLAND_DISPLAY")
    ):
        return False
    return True


def signed_in_account() -> str | None:
    """The signed-in email for the chosen environment, read from disk only.

    No network and no refresh: the TUI header and its /dashboard gate read it.
    Returns None when nobody is signed in or the sign-in cannot be read.
    """
    store = _store()
    try:
        session = store.load(_current_environment(store).name)
    except (click.ClickException, ModelOnexError):
        return None
    return session.email if session is not None else None


def signed_in_session(
    *,
    store: StoreSignInSession | None = None,
    http: httpx.Client | None = None,
) -> tuple[ModelSignInEnvironment, ModelSignInSession]:
    """The signed-in person's session, refreshed if its access token expired.

    Raises ``click.ClickException`` saying to run ``onex login`` when nobody is
    signed in or the refresh is refused (a revoked or expired refresh token);
    the stale entry is removed in that case so the next login starts clean.
    """
    store = store or _store()
    environment = _current_environment(store)
    try:
        session = store.load(environment.name)
    except ModelOnexError as exc:
        raise click.ClickException(_plain(exc)) from exc
    if session is None:
        raise click.ClickException(_RUN_LOGIN)
    client = http or _http()
    try:
        fresh = HandlerOnexSignIn(environment=environment, http=client).fresh(session)
    except ModelOnexError as exc:
        if exc.error_code == EnumCoreErrorCode.AUTHENTICATION_ERROR:
            # Refused, not unreachable: this entry can never work again.
            store.clear(environment.name)
        raise click.ClickException(_plain(exc)) from exc
    finally:
        if http is None:
            client.close()
    if fresh is not session:
        store.save(fresh)
    return environment, fresh


@click.command("login")
@click.option(
    "--no-browser",
    is_flag=True,
    default=False,
    help="Sign in with a short code typed on a web page instead of a browser here.",
)
@click.option(
    "--timeout",
    "timeout_seconds",
    type=float,
    default=300.0,
    hidden=True,
    help="Seconds to wait for the browser sign-in.",
)
def login_command(no_browser: bool, timeout_seconds: float) -> None:
    """Sign in to OmniNode in your browser, or with a code over ssh."""
    store = _store()
    environment = _current_environment(store)
    with _http() as client:
        service = HandlerOnexSignIn(environment=environment, http=client)
        try:
            try:
                existing = store.load(environment.name)
            except ModelOnexError as exc:
                if exc.error_code not in _DAMAGED_SIGN_IN:
                    raise
                # It says "run onex login": this is that login.
                store.clear(environment.name)
                existing = None
        except ModelOnexError as exc:
            raise click.ClickException(_plain(exc)) from exc
        if existing is not None:
            try:
                fresh = service.fresh(existing)
            except ModelOnexError as exc:
                if exc.error_code != EnumCoreErrorCode.AUTHENTICATION_ERROR:
                    raise click.ClickException(_plain(exc)) from exc
                store.clear(environment.name)
            else:
                if fresh is not existing:
                    store.save(fresh)
                click.echo(
                    f"Already signed in to {environment.name} as {fresh.email}. "
                    "Run onex logout first to sign in as someone else."
                )
                return
        try:
            session = None
            if browser_can_open(
                no_browser=no_browser, environ=os.environ, platform=sys.platform
            ):
                click.echo(f"Opening your browser to sign in to {environment.name}...")
                session = service.sign_in_with_browser(
                    open_browser=webbrowser.open, timeout_seconds=timeout_seconds
                )
                if session is None:
                    click.echo("No browser could be opened; signing in with a code.")
            if session is None:
                device = service.start_device_sign_in()
                click.echo(
                    f"To sign in to {environment.name}, open "
                    f"{device.verification_uri} and enter the code {device.user_code}"
                )
                click.echo(f"Or open {device.verification_uri_complete}")
                click.echo("Waiting for you to approve the sign-in...")
                session = service.finish_device_sign_in(device)
        except ModelOnexError as exc:
            raise click.ClickException(f"sign-in failed: {_plain(exc)}") from exc
        except KeyboardInterrupt:
            raise click.ClickException(
                "sign-in cancelled; nothing was stored."
            ) from None
    try:
        store.save(session)
    except ModelOnexError as exc:
        raise click.ClickException(_plain(exc)) from exc
    click.echo(f"Signed in to {environment.name} as {session.email}.")


def _sign_out(
    store: StoreSignInSession,
    environment: ModelSignInEnvironment,
    session: ModelSignInSession,
) -> str | None:
    """Revoke, then always remove locally; the reason when the revoke failed."""
    reason = None
    with _http() as client:
        try:
            HandlerOnexSignIn(environment=environment, http=client).revoke(session)
        except ModelOnexError as exc:
            reason = _plain(exc)
    store.clear(environment.name)
    return reason


@click.command("logout")
def logout_command() -> None:
    """Sign out of OmniNode on this machine and at the sign-in server."""
    store = _store()
    environment = _current_environment(store)
    try:
        session = store.load(environment.name)
    except ModelOnexError:
        # An entry that cannot be read is still removed locally.
        store.clear(environment.name)
        click.echo(f"Signed out of {environment.name} on this machine.")
        return
    if session is None:
        click.echo(f"Not signed in to {environment.name}.")
        return
    reason = _sign_out(store, environment, session)
    click.echo(f"Signed out of {environment.name} ({session.email}).")
    if reason is not None:
        click.echo(
            "The sign-out was done on this machine, but the server-side sign-out "
            f"could not be confirmed: {reason}"
        )


def _settings_lines(
    environment: ModelSignInEnvironment, session: ModelSignInSession | None
) -> dict[str, object]:
    return {
        "signed_in": session is not None,
        "account": session.email if session is not None else None,
        "environment": environment.name,
        "dashboard": environment.dashboard,
        "gateway": environment.gateway,
        # What --environment can switch to: the environments the file ships.
        "environments": sorted(load_sign_in_environments()[1]),
    }


def settings_view(
    *,
    new_environment: str | None = None,
    say: Callable[[str], None] = click.echo,
) -> dict[str, object]:
    """The account, environment and addresses ``onex settings`` shows.

    With ``new_environment`` it first signs out of the current environment
    (saying so through ``say``) and switches. The TUI's /settings calls this
    same function, so the two never differ.
    """
    store = _store()
    default, environments = load_sign_in_environments()
    current = store.chosen_environment() or default
    if new_environment in environments and current not in environments:
        # Nothing can be asked to sign out there; leave it so dev is reachable.
        store.clear(current)
        say(f"Signed out of {current} on this machine; it is not available.")
        store.choose_environment(new_environment)
    environment = _current_environment(store)
    if new_environment is not None and new_environment != environment.name:
        if new_environment not in environments:
            raise click.ClickException(
                f"{new_environment} is not available yet; onex can sign in to: "
                f"{', '.join(sorted(environments))}."
            )
        try:
            old_session = store.load(environment.name)
        except ModelOnexError:
            old_session = None
            store.clear(environment.name)
        if old_session is not None:
            reason = _sign_out(store, environment, old_session)
            say(f"Signed out of {environment.name} ({old_session.email}) first.")
            if reason is not None:
                say(f"The server-side sign-out could not be confirmed: {reason}")
        store.choose_environment(new_environment)
        environment = environments[new_environment]
    try:
        session = store.load(environment.name)
    except ModelOnexError as exc:
        raise click.ClickException(_plain(exc)) from exc
    return _settings_lines(environment, session)


@click.command("settings")
@click.option(
    "--environment",
    "new_environment",
    type=click.Choice(_ENVIRONMENT_CHOICES),
    default=None,
    help="Switch environment; signs you out of the current one first.",
)
@click.option("--json", "as_json", is_flag=True, default=False, help="Print JSON.")
def settings_command(new_environment: str | None, as_json: bool) -> None:
    """Show your signed-in account, environment and dashboard address."""
    lines = settings_view(
        new_environment=new_environment,
        say=lambda line: click.echo(line, err=as_json),
    )
    if as_json:
        click.echo(json.dumps(lines, sort_keys=True))
        return
    click.echo(f"Account:      {lines['account'] or 'Not signed in'}")
    click.echo(f"Environment:  {lines['environment']}")
    click.echo(f"Dashboard:    {lines['dashboard']}")
