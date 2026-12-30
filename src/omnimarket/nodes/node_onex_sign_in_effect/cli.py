# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex login``, ``onex logout`` and ``onex settings`` -- a person's sign-in (OMN-25070).

    onex login                 sign in to the chosen environment (browser, or a code)
    onex login --no-browser    sign in with a short code typed on a web page
    onex login --api-key-stdin sign in with an OmniNode API key, no browser (OMN-26044)
    onex login --create-token  make a long-lived token with a link and a code opened on any device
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

import contextlib
import json
import os
import re
import sys
import webbrowser
from collections.abc import Callable, Mapping
from importlib import metadata
from pathlib import Path
from typing import Final

import click
import httpx
from omnibase_core.enums.enum_core_error_code import EnumCoreErrorCode
from omnibase_core.errors.model_onex_error import ModelOnexError
from packaging.version import InvalidVersion, Version

from omnimarket.nodes.node_onex_sign_in_effect.handlers.api_key_sign_in import (
    BROWSER_REQUIRED,
    api_key_sign_in_present,
    key_from_environment,
    key_from_stdin,
    key_needs_account_words,
    sign_in_with_api_key,
    stored_api_key_tenant,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.environment_choice import (
    chosen_environment_name,
    sign_in_command,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.handler_onex_sign_in import (
    HandlerOnexSignIn,
    open_sign_in_client,
    same_server_session,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
    load_sign_in_environments,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
    StoreSignInSession,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_settings import (
    browser_login_required,
    read_sign_in_settings,
)
from omnimarket.nodes.node_onex_sign_in_effect.models.model_sign_in_environment import (
    ModelSignInEnvironment,
)
from omnimarket.nodes.node_onex_sign_in_effect.models.model_sign_in_session import (
    ModelSignInSession,
)

__all__ = [
    "LONG_LIVED_OFFER",
    "browser_can_open",
    "login_command",
    "logout_command",
    "offer_long_lived_token",
    "settings_command",
    "settings_view",
    "sign_in_ended",
    "sign_in_required",
    "signed_in_account",
    "signed_in_dashboard",
    "signed_in_name",
    "signed_in_session",
    "stay_signed_in_offered",
]

_ONEX_PACKAGE: Final[str] = "omninode-onex"
#: The one question for the long-lived token: ``onex setup`` asks it, and the onex TUI shows it
#: (OMN-26044; OMN-27629 AC15 keeps the two word for word).
LONG_LIVED_OFFER: Final[str] = (
    "Create a long-lived sign-in token, so later onex commands need no new sign-in? "
    "You get a link and a code to open on any device."
)
_FIRST_GATED_RELEASE: Final = (0, 0, 2)

_ENVIRONMENT_CHOICES: Final[tuple[str, ...]] = ("dev", "staging", "prod")
_DAMAGED_SIGN_IN: Final = frozenset(
    {
        EnumCoreErrorCode.CONFIGURATION_NOT_FOUND,
        EnumCoreErrorCode.INVALID_CONFIGURATION,
    }
)
#: Never used, and kept as they are until a new sign-in is there to store.
_REPLACED_BY_LOGIN: Final = frozenset(
    {
        EnumCoreErrorCode.PERMISSION_DENIED,
        EnumCoreErrorCode.CONFIGURATION_PARSE_ERROR,
    }
)
_RUN_LOGIN: Final[str] = "Not signed in. Run onex login first."


def _next_sign_in(environment: str) -> str:
    """The next step for someone signed out of ``environment``."""
    return f"Run {sign_in_command(environment)} to sign in."


#: OMN-26044: `onex login` with nothing to sign in with and nobody to ask: the one command that gets a sign-in.
_NO_CREDENTIAL: Final[str] = (
    "No sign-in found on this computer. Run onex login --no-browser, open the link it prints on any "
    "device and enter the code. With an API key instead: printf '%s' \"$ONEX_API_KEY\" | onex login --api-key-stdin"
)
_NO_LONG_LIVED: Final[str] = (
    "OmniNode's sign-in server did not make a long-lived token, so nothing was stored and your current "
    "sign-in is unchanged. An API key still signs you in: printf '%s' \"$ONEX_API_KEY\" | onex login --api-key-stdin"
)
_NO_KEY_ON_STDIN: Final[str] = (
    "no API key on stdin. Pipe it, e.g.: printf '%s' \"$ONXK\" | onex login --api-key-stdin"
)


#: `onex login` with no connection: the onex TUI's sentence, with the command;
#: the service by its name, as no address is written in this code.
_WAITING_FOR_APPROVAL = "Waiting for you to approve the sign-in..."

_OFFLINE = (
    "Could not reach {service}. Check your connection, then run onex login again."
)
#: The name a customer knows the service by; never the environment's own name
#: ("dev") and never an address.
_SERVICE_NAME: Final[str] = "OmniNode"


def _plain(exc: ModelOnexError) -> str:
    """The message a person reads: no error-code prefix, no traceback."""
    return str(exc.message)


#: A23 f8 (AC134): a server error or a cancel says what to do, with no
#: environment name, address or error code.
_SERVER_ERROR: Final[str] = (
    "OmniNode could not sign you in just now. Wait a minute, then run onex login again."
)
_CANCELLED: Final[str] = (
    "The sign-in was cancelled. Nothing was stored. Run onex login to try again."
)
_SERVER_DOWN = re.compile(
    r"answered HTTP (?:5\d\d|408|429)|refused the sign-in \((?:5\d\d|408|429)\)"
)


def _login_words(exc: ModelOnexError) -> str:
    said = _plain(exc)
    if _SERVER_DOWN.search(said):
        return _SERVER_ERROR
    if "cancelled in the browser" in said:
        return _CANCELLED
    return f"sign-in failed: {said}"


def _onex_home() -> Path:
    return Path.home() / ".onex"


def _store() -> StoreSignInSession:
    return StoreSignInSession(onex_home=_onex_home())


def _http() -> httpx.Client:
    return open_sign_in_client()


def _named(environments: Mapping[str, ModelSignInEnvironment]) -> str:
    return ", ".join(environments[n].explained_name for n in sorted(environments))


def _current_environment(store: StoreSignInSession) -> ModelSignInEnvironment:
    try:
        default, environments = load_sign_in_environments()
        chosen = chosen_environment_name(store.chosen_environment(), default)
    except ModelOnexError as exc:
        raise click.ClickException(_plain(exc)) from exc
    if chosen not in environments:
        raise click.ClickException(
            f"the chosen environment {chosen!r} is not available; onex can sign "
            f"in to: {_named(environments)}. Run onex settings "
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


#: The onex TUI's "Continue without signing in" choice, kept under ~/.onex
#: (OMN-27629, ruling 2026-12-15: sign-in is optional for local work).
LOCAL_ONLY_MARKER = "sign-in-later"


def choose_local_only() -> None:
    """Remember that this person works locally without signing in."""
    home = _onex_home()
    home.mkdir(parents=True, exist_ok=True)
    (home / LOCAL_ONLY_MARKER).write_text(
        "Chosen on the onex sign-in screen: work on this computer without an account.\n",
        encoding="utf-8",
    )


def local_only_chosen() -> bool:
    """Whether "Continue without signing in" was chosen on this computer."""
    try:
        return (_onex_home() / LOCAL_ONLY_MARKER).is_file()
    except OSError:
        return False


def sign_in_required() -> bool:
    """Whether this install opens the sign-in screen used by onex-latest.

    The beta and 0.0.2 onward use that screen. Older stable installs keep their
    existing startup behavior. A version that cannot be read asks for a sign-in:
    the rule fails closed (OMN-25070 amendment 8). The settings-store flag
    ``account_optional_for_local_use`` (OMN-27470) turns the gate off: local use needs no account.
    """
    from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_settings import (
        account_optional_for_local_use,
    )

    if account_optional_for_local_use():
        return False
    if local_only_chosen():  # OMN-27629: local work needs no account
        return False
    if (
        api_key_sign_in_present()
    ):  # OMN-26044: a key is a complete sign-in unless the contract needs a browser
        return False
    try:
        version = Version(metadata.version(_ONEX_PACKAGE))
    except (metadata.PackageNotFoundError, InvalidVersion):
        return True
    return version.is_prerelease or version.release >= _FIRST_GATED_RELEASE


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


def stay_signed_in_offered() -> bool:
    """Whether the onex TUI offers the long-lived token now, read from disk only (OMN-27629 AC15).

    True only for a stored short sign-in while the contract's ``offer_long_lived_token_at_setup`` is on:
    signed out, a long-lived sign-in or an unreadable one gets no offer.
    """
    store = _store()
    try:
        session = store.load(_current_environment(store).name)
    except (click.ClickException, ModelOnexError):
        return False
    if session is None or session.long_lived:
        return False
    return read_sign_in_settings().offer_long_lived_token_at_setup


def sign_in_ended() -> bool:
    """Whether this environment's short sign-in ended after a break, read from disk only (OMN-27629 AC15)."""
    store = _store()
    try:
        return store.ended(_current_environment(store).name)
    except (click.ClickException, ModelOnexError):
        return False


def signed_in_name() -> str | None:
    """The signed-in person's name, read from disk only; None when unknown."""
    store = _store()
    try:
        session = store.load(_current_environment(store).name)
    except (click.ClickException, ModelOnexError):
        return None
    return session.name if session is not None else None


def signed_in_dashboard() -> tuple[str, str] | None:
    """The chosen environment's dashboard and its sign-in page, for a signed-in person.

    Read from disk only; None when nobody is signed in.
    """
    if signed_in_account() is None:
        return None
    environment = _current_environment(_store())
    base = environment.dashboard.rstrip("/")
    return base, environment.dashboard_sign_in or base + "/"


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
    with store.one_at_a_time():
        return environment, _fresh_session(store, environment, http)


def _fresh_session(
    store: StoreSignInSession,
    environment: ModelSignInEnvironment,
    http: httpx.Client | None,
) -> ModelSignInSession:
    try:
        session = store.load(environment.name)
    except ModelOnexError as exc:
        raise click.ClickException(_plain(exc)) from exc
    if session is None:
        raise click.ClickException(_RUN_LOGIN)
    client = http or _http()
    try:
        return _refreshed(
            store, HandlerOnexSignIn(environment=environment, http=client), session
        )
    except ModelOnexError as exc:
        raise click.ClickException(_plain(exc)) from exc
    finally:
        if http is None:
            client.close()


def _refreshed(
    store: StoreSignInSession, service: HandlerOnexSignIn, session: ModelSignInSession
) -> ModelSignInSession:
    """The session, refreshed and saved if it expired; removed if it was refused."""
    try:
        fresh = service.fresh(session)
    except ModelOnexError as exc:
        if exc.error_code == EnumCoreErrorCode.AUTHENTICATION_ERROR:
            # A sign-in made meanwhile (another onex) is another one: use it.
            now = store.load(session.environment)
            if now is not None and now.refresh_token != session.refresh_token:
                return now
            # Refused, not unreachable: this entry can never work again.
            store.clear(session.environment)
            if not session.long_lived:
                # OMN-27629 AC15: a short sign-in ends after a break; the onex TUI says so.
                store.note_ended(session.environment)
        raise
    if fresh is not session:
        store.save(fresh)
    return fresh


@click.command("login")
@click.option(
    "--no-browser",
    is_flag=True,
    default=False,
    help="Sign in with a short code typed on a web page instead of a browser here.",
)
@click.option(
    "--code",
    "with_code",
    is_flag=True,
    hidden=True,
    help="Sign in with a code whose page opens in the browser (the TUI's sign-in).",
)
@click.option(
    "--again",
    is_flag=True,
    hidden=True,
    help="Sign in again; the current sign-in stays until the new one is stored.",
)
@click.option(
    "--timeout",
    "timeout_seconds",
    type=float,
    default=300.0,
    hidden=True,
    help="Seconds to wait for the browser sign-in.",
)
@click.option(
    "--api-key-stdin",
    "api_key_stdin",
    is_flag=True,
    default=False,
    help="Sign in with an OmniNode API key piped on stdin. No browser is opened.",
)
@click.option(
    "--create-token",
    "create_token",
    is_flag=True,
    default=False,
    help=(
        "Make a long-lived sign-in token so later commands need no new sign-in. Prints a link and a "
        "code to open on any device; no browser is opened here."
    ),
)
def login_command(
    no_browser: bool,
    with_code: bool,
    again: bool,
    timeout_seconds: float,
    api_key_stdin: bool,
    create_token: bool,
) -> None:
    """Sign in to OmniNode with an API key (no browser), or with a code, or in your browser."""
    store = _store()
    environment = _current_environment(store)
    if create_token:
        _create_long_lived_token(store, environment)
        return
    if _key_sign_in(environment, api_key_stdin=api_key_stdin):
        return
    # OMN-26044: asking for a code or a fresh sign-in is choosing an OAuth sign-in; nothing else is.
    chose_oauth = no_browser or with_code or again
    # OMN-26044: a browser only when the contract requires one, and never with no terminal on stdin.
    no_browser = no_browser or not browser_login_required() or not _stdin_is_terminal()
    with _http() as client:
        service = HandlerOnexSignIn(environment=environment, http=client)
        try:
            try:
                existing = store.load(environment.name)
            except ModelOnexError as exc:
                existing = None
                if exc.error_code in _DAMAGED_SIGN_IN:
                    # It says "run onex login": this is that login.
                    with store.one_at_a_time():
                        store.clear(environment.name)
                elif exc.error_code not in _REPLACED_BY_LOGIN:
                    raise
                elif exc.error_code == EnumCoreErrorCode.PERMISSION_DENIED:
                    click.echo(
                        "Note: other users could read your sign-in file. Signing in "
                        "replaces it with a private one."
                    )
        except ModelOnexError as exc:
            raise click.ClickException(_plain(exc)) from exc
        if existing is not None and not again:
            try:
                with store.one_at_a_time():
                    # Signed out meanwhile by another onex: sign in, never revive it.
                    current = store.load(environment.name)
                    fresh = current and _refreshed(store, service, current)
            except ModelOnexError as exc:
                if exc.error_code != EnumCoreErrorCode.AUTHENTICATION_ERROR:
                    raise click.ClickException(_plain(exc)) from exc
            else:
                if fresh is not None:
                    click.echo(
                        f"Already signed in to {environment.display_name} as {fresh.email}. "
                        "Run onex logout first to sign in as someone else."
                    )
                    return
        if not chose_oauth and not browser_login_required():
            # OMN-26044: a stored API key works for onex with no new sign-in; with none and nobody at a
            # terminal, say what to run. OMN-27629 Amendment 10: a stored key is not the sign-in cloud
            # work asks for (E17), so login never claims one; at a terminal it signs the person in.
            tenant = stored_api_key_tenant(_onex_home())
            if tenant is not None and not _stdin_is_terminal():
                click.echo(
                    f"Your saved API key for tenant '{tenant}' works for onex here. Cloud work from "
                    f"this computer needs {sign_in_command(environment.name)} at a terminal, or "
                    "--api-key-file."
                )
                return
            if tenant is not None:
                click.echo(
                    "Your saved cloud key stays. Signing you in so cloud work can run."
                )
            elif not _stdin_is_terminal():
                raise click.ClickException(_NO_CREDENTIAL)
        try:
            session = None
            can_open = browser_can_open(
                no_browser=no_browser, environ=os.environ, platform=sys.platform
            )
            if with_code:
                session = _code_sign_in(service, open_pages=can_open)
            elif can_open:
                click.echo(
                    f"Opening your browser to sign in to {environment.display_name}..."
                )
                session = service.sign_in_with_browser(
                    open_browser=webbrowser.open, timeout_seconds=timeout_seconds
                )
                if session is None:
                    click.echo("No browser could be opened; signing in with a code.")
            if session is None:
                device = service.start_device_sign_in()
                click.echo(
                    f"To sign in to {environment.display_name}, open "
                    f"{device.verification_uri} and enter the code {device.user_code}"
                )
                click.echo(f"Or open {device.verification_uri_complete}")
                click.echo(_WAITING_FOR_APPROVAL)
                session = service.finish_device_sign_in(device)
        except ModelOnexError as exc:
            if exc.error_code == EnumCoreErrorCode.NETWORK_ERROR:
                # A23 item 22 (AC134): what to do, not the exception's name.
                raise click.ClickException(
                    _OFFLINE.format(service=_SERVICE_NAME)
                ) from exc
            raise click.ClickException(_login_words(exc)) from exc
        except KeyboardInterrupt:
            raise click.ClickException(
                "sign-in cancelled; nothing was stored."
            ) from None
    try:
        with store.one_at_a_time():
            _say_kept(store.set_aside_damaged())
            store.save(session)
    except ModelOnexError as exc:
        raise click.ClickException(_plain(exc)) from exc
    if (
        again
        and existing is not None
        and not same_server_session(
            existing.access_token.get_secret_value(),
            session.access_token.get_secret_value(),
        )
    ):
        _revoke_replaced(environment, existing)
    click.echo(f"Signed in to {environment.display_name} as {session.email}.")


def _create_long_lived_token(
    store: StoreSignInSession,
    environment: ModelSignInEnvironment,
    *,
    say: Callable[[str], None] = click.echo,
) -> str:
    """Make a long-lived (offline) sign-in token with the device grant; "created" or "already".

    A link and a code are printed to open on any device, so no browser is needed here. The scope that asks
    for the long-lived token is the contract's ``long_lived_token_scope``. A server that does not make one
    leaves the stored sign-in as it was.
    """
    scope = read_sign_in_settings().long_lived_token_scope
    with _http() as client:
        service = HandlerOnexSignIn(environment=environment, http=client)
        try:
            existing = store.load(environment.name)
        except ModelOnexError:
            existing = None
        if existing is not None and existing.long_lived:
            try:
                with store.one_at_a_time():
                    current = store.load(environment.name)
                    fresh = current and _refreshed(store, service, current)
            except ModelOnexError as exc:
                if exc.error_code != EnumCoreErrorCode.AUTHENTICATION_ERROR:
                    raise click.ClickException(_plain(exc)) from exc
            else:
                if fresh is not None and fresh.long_lived:
                    say(
                        f"You already have a long-lived token for {environment.display_name} as "
                        f"{fresh.email}. Run onex logout to remove it."
                    )
                    return "already"
        try:
            device = service.start_device_sign_in(extra_scope=scope)
            say(
                f"To create a long-lived sign-in for {environment.display_name}, open "
                f"{device.verification_uri} on any device and enter the code {device.user_code}"
            )
            say(f"Or open {device.verification_uri_complete}")
            say(_WAITING_FOR_APPROVAL)
            session = service.finish_device_sign_in(device)
        except ModelOnexError as exc:
            if exc.error_code == EnumCoreErrorCode.NETWORK_ERROR:
                raise click.ClickException(
                    _OFFLINE.format(service=_SERVICE_NAME)
                ) from exc
            if exc.error_code == EnumCoreErrorCode.AUTHENTICATION_ERROR and (
                "refused a code sign-in" in _plain(exc)
            ):
                raise click.ClickException(_NO_LONG_LIVED) from exc
            raise click.ClickException(_login_words(exc)) from exc
        except KeyboardInterrupt:
            raise click.ClickException(
                "sign-in cancelled; nothing was stored."
            ) from None
        if not session.long_lived:
            with contextlib.suppress(ModelOnexError):
                service.revoke(session)
            raise click.ClickException(_NO_LONG_LIVED)
    try:
        with store.one_at_a_time():
            _say_kept(store.set_aside_damaged())
            store.save(session)
    except ModelOnexError as exc:
        raise click.ClickException(_plain(exc)) from exc
    if existing is not None and not same_server_session(
        existing.access_token.get_secret_value(),
        session.access_token.get_secret_value(),
    ):
        _revoke_replaced(environment, existing)
    say(
        f"Created a long-lived sign-in for {environment.display_name} as {session.email}. "
        "It renews itself; run onex logout to remove it."
    )
    return "created"


def offer_long_lived_token(*, interactive: bool) -> str:
    """Offer the long-lived token as a yes or no question, default no (OMN-26044); what happened.

    "not-asked": setup is not interactive or stdin is not a terminal, so the answer is no. "not-offered": the
    contract's ``offer_long_lived_token_at_setup`` is false. "already": one is stored. "declined", "created"
    or "failed" (said in a sentence, never an error: setup does not fail over this).
    """
    if not interactive or not _stdin_is_terminal():
        return "not-asked"
    try:
        if not read_sign_in_settings().offer_long_lived_token_at_setup:
            return "not-offered"
        store = _store()
        environment = _current_environment(store)
        existing = store.load(environment.name)
    except (click.ClickException, ModelOnexError):
        return "not-offered"
    if existing is not None and existing.long_lived:
        return "already"
    if not click.confirm(LONG_LIVED_OFFER, default=False):
        click.echo("Skipped. Run onex login --create-token any time.")
        return "declined"
    try:
        return _create_long_lived_token(store, environment)
    except click.ClickException as exc:
        click.echo(exc.message)
        return "failed"


def _stdin_is_terminal() -> bool:
    """Whether a person is typing at this command; a piped or closed stdin is no one."""
    try:
        return sys.stdin.isatty()
    except (AttributeError, ValueError):
        return False


def _key_sign_in(environment: ModelSignInEnvironment, *, api_key_stdin: bool) -> bool:
    """Sign in with an API key when the contract lets a key sign in (OMN-26044); True when it did.

    The key is the one piped with ``--api-key-stdin`` or the one in the variable the contract names. With the
    contract requiring a browser, a piped key is refused and a key in the variable is ignored.
    """
    if browser_login_required():
        if api_key_stdin:
            raise click.ClickException(BROWSER_REQUIRED)
        return False
    key = key_from_stdin(sys.stdin) if api_key_stdin else key_from_environment()
    if key is None:
        if api_key_stdin:
            raise click.ClickException(_NO_KEY_ON_STDIN)
        return False
    try:
        tenant = sign_in_with_api_key(
            api_key=key, base_url=environment.gateway, onex_home=_onex_home()
        )
    except ModelOnexError as exc:
        raise click.ClickException(_login_words(exc)) from exc
    click.echo(
        f"Signed in to {environment.display_name} with an API key for tenant '{tenant}'."
    )
    if not _account_signed_in(
        environment
    ):  # OMN-27813: say what the key does not cover
        click.echo(key_needs_account_words(sign_in_command(environment.name)))
    return True


def _account_signed_in(environment: ModelSignInEnvironment) -> bool:
    """Whether an account sign-in is stored for ``environment``; disk only, trouble reads as no."""
    try:
        return _store().load(environment.name) is not None
    except (click.ClickException, ModelOnexError):
        return False


def _say_kept(kept: Path | None) -> None:
    if kept is not None:
        click.echo(
            f"The sign-in file was damaged. It was kept as {kept} and may hold old "
            "sign-ins; delete it when you no longer need it."
        )


def _revoke_replaced(
    environment: ModelSignInEnvironment, session: ModelSignInSession
) -> None:
    """Revoke a sign-in that a new one replaced; the new one is already stored."""
    with _http() as client:
        try:
            HandlerOnexSignIn(environment=environment, http=client).revoke(session)
        except ModelOnexError as exc:
            click.echo(f"The earlier sign-in was not revoked: {_plain(exc)}")


def _open_page(address: str) -> bool:
    """Open a page in the browser; a browser that fails is not an error."""
    try:
        return webbrowser.open(address)
    except (OSError, webbrowser.Error):
        return False


def _code_sign_in(
    service: HandlerOnexSignIn, *, open_pages: bool
) -> ModelSignInSession:
    """Show the link and the code, open the link, and wait for the approval."""
    device = service.start_device_sign_in()
    click.echo(
        "If the link does not open automatically, please visit "
        f"{device.verification_uri_complete} and enter code "
        f"{device.user_code} to complete sign-in."
    )
    click.echo("Waiting for sign-in to complete...")
    if open_pages:
        _open_page(device.verification_uri_complete)
    return service.finish_device_sign_in(device)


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
    with store.one_at_a_time():
        store.clear(environment.name)
    return reason


def _warn_server_sign_out_unconfirmed(reason: str) -> None:
    click.echo(
        "The sign-out was done on this machine, but the server-side sign-out "
        f"could not be confirmed: {reason}"
    )


@click.command("logout")
def logout_command() -> None:
    """Sign out of OmniNode on this computer and at the sign-in server."""
    store = _store()
    environment = _current_environment(store)
    # OMN-28703: a connected computer detaches while its access still works. Imported here, as that
    # node reads the sign-in from this file.
    from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_computer_cli import (
        disconnect_before_sign_out,
    )

    disconnect_before_sign_out(_onex_home(), environment=environment.name)
    try:
        session = store.load(environment.name)
    except ModelOnexError as unreadable:
        # An entry that cannot be read is still removed locally.
        try:
            with store.one_at_a_time():
                _say_kept(store.set_aside_damaged())
                store.clear(environment.name)
        except ModelOnexError as exc:
            raise click.ClickException(_plain(exc)) from exc
        click.echo(f"Signed out of {environment.display_name} on this machine.")
        _warn_server_sign_out_unconfirmed(_plain(unreadable))
        return
    if session is None:
        click.echo(
            f"Not signed in to {environment.display_name}. "
            f"{_next_sign_in(environment.name)}"
        )
        return
    try:
        reason = _sign_out(store, environment, session)
    except ModelOnexError as exc:
        raise click.ClickException(_plain(exc)) from exc
    click.echo(f"Signed out of {environment.display_name} ({session.email}).")
    if reason is not None:
        _warn_server_sign_out_unconfirmed(reason)


def _settings_lines(
    environment: ModelSignInEnvironment, session: ModelSignInSession | None
) -> dict[str, object]:
    lines: dict[str, object] = {
        "signed_in": session is not None,
        "account": session.email if session is not None else None,
        "environment": environment.name,
        "environment_label": environment.label,
        "dashboard": environment.dashboard,
        "gateway": environment.gateway,
        # What --environment can switch to: the environments the file ships.
        "environments": sorted(load_sign_in_environments()[1]),
    }
    if session is None and api_key_sign_in_present(_onex_home()):
        # OMN-27813: a key-only machine; an account sign-in machine reads exactly as before.
        lines["api_key_tenant"] = stored_api_key_tenant(_onex_home())
        lines["cloud_needs"] = key_needs_account_words(
            sign_in_command(environment.name)
        )
    return lines


def settings_view(
    *,
    new_environment: str | None = None,
    say: Callable[[str], None] = click.echo,
) -> dict[str, object]:
    """The account, environment and addresses ``onex settings`` shows.

    With ``new_environment`` it switches to that environment and signs nobody out:
    each environment keeps its own sign-in (OMN-27629 AC2). The TUI's /settings
    calls this same function, so the two never differ.
    """
    try:
        return _settings_view(new_environment, say)
    except ModelOnexError as exc:
        raise click.ClickException(_plain(exc)) from exc


def _settings_view(
    new_environment: str | None, say: Callable[[str], None]
) -> dict[str, object]:
    store = _store()
    default, environments = load_sign_in_environments()
    current = chosen_environment_name(store.chosen_environment(), default)
    if new_environment in environments and current not in environments:
        # Nothing can be asked to sign out there; leave it so dev is reachable.
        with store.one_at_a_time():
            store.clear(current)
        say(f"Signed out of {current} on this machine; it is not available.")
        store.choose_environment(new_environment)
    environment = _current_environment(store)
    if new_environment is not None and new_environment != environment.name:
        if new_environment not in environments:
            raise click.ClickException(
                f"{new_environment} is not available yet; onex can sign in to: "
                f"{_named(environments)}."
            )
        # OMN-27629 AC2: each environment keeps its own sign-in; leaving one signs
        # nobody out, so coming back finds it still valid.
        try:
            store.load(environment.name)
        except ModelOnexError:  # a damaged sign-in cannot be kept: clear it here only
            with store.one_at_a_time():
                store.clear(environment.name)
        store.choose_environment(new_environment)
        environment = environments[new_environment]
    return _settings_lines(environment, store.load(environment.name))


@click.command("settings")
@click.option(
    "--environment",
    "new_environment",
    type=click.Choice(_ENVIRONMENT_CHOICES),
    default=None,
    help=(
        "Switch environment (dev is the OmniNode development service). "
        "Each environment keeps its own sign-in."
    ),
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
    label = lines["environment_label"]
    meaning = f" ({label})" if label else ""
    click.echo(f"Environment:  {lines['environment']}{meaning}")
    click.echo(f"Dashboard:    {lines['dashboard']}")
    if "cloud_needs" in lines:
        tenant = lines.get("api_key_tenant")
        has = f"Signed in for tenant '{tenant}'" if tenant else "Signed in"
        click.echo(f"API key:      {has}. {lines['cloud_needs']}")
    elif not lines["signed_in"]:
        click.echo(_next_sign_in(str(lines["environment"])))
