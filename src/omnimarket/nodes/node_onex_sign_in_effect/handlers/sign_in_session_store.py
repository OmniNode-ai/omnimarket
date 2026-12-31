# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""StoreSignInSession -- a person's sign-in under ``~/.onex`` (OMN-25070 AC8, AC9, AC11).

The same two files as the machine credential of ``onex auth login``, split on
the same axis:

``~/.onex/config.yaml`` gets a ``sign_in:`` block: the chosen environment and,
per environment, the account and endpoints plus two references. No token value
is ever written there.

``~/.onex/credentials.json`` holds the two token values under their own
references (``sign-in-<environment>-access-token`` and ``-refresh-token``),
written and read through the handler's ``SignInTokenFile`` (0600 on write,
refused when looser on read). The gateway entry and every lane entry in that file are never
touched, so a sign-in never replaces or is confused with a machine credential,
and ``onex auth logout`` never signs a person out.
"""

from __future__ import annotations

import contextlib
import fcntl
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Final

import yaml
from omnibase_core.enums.enum_core_error_code import EnumCoreErrorCode
from omnibase_core.errors.model_onex_error import ModelOnexError
from pydantic import SecretStr, ValidationError

from omnimarket.handlers.cli_failure import log_detail, say, shown_path
from omnimarket.nodes.node_onex_sign_in_effect.handlers.environment_choice import (
    sign_in_command,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.handler_onex_sign_in import (
    SignInTokenFile,
    write_whole,
)
from omnimarket.nodes.node_onex_sign_in_effect.models.model_sign_in_session import (
    ModelSignInSession,
)

__all__ = ["StoreSignInSession"]

_BLOCK: Final[str] = "sign_in"
_ENVIRONMENT_KEY: Final[str] = "environment"
_SESSIONS_KEY: Final[str] = "sessions"
_ACCESS_REF_KEY: Final[str] = "access_ref"
_REFRESH_REF_KEY: Final[str] = "refresh_ref"
#: OMN-27629 AC15: environments whose short sign-in the realm refused after a break.
_ENDED_KEY: Final[str] = "ended_after_break"


def _sign_in_again(environment: str) -> str:
    return f"Run {sign_in_command(environment)} to sign in again."


def _access_ref(environment: str) -> str:
    return f"sign-in-{environment}-access-token"


def _refresh_ref(environment: str) -> str:
    return f"sign-in-{environment}-refresh-token"


class StoreSignInSession:
    """Reads and writes the ``sign_in:`` block and its two 0600 token entries."""

    def __init__(self, *, onex_home: Path) -> None:
        self._onex_home = onex_home
        self._secrets = SignInTokenFile(onex_home=onex_home)

    @property
    def config_path(self) -> Path:
        return self._onex_home / "config.yaml"

    @property
    def credentials_path(self) -> Path:
        return self._secrets.path

    def set_aside_damaged(self) -> Path | None:
        """Move a damaged credentials file aside; None when there is none."""
        return self._secrets.set_aside_damaged()

    @contextlib.contextmanager
    def one_at_a_time(self) -> Iterator[None]:
        """Hold off another onex on this machine while the sign-in changes.

        A refresh token may work only once, so two at once would lose one. A
        folder that takes no lock file is not a reason to stop.
        """
        try:
            held = (self._onex_home / "sign-in.lock").open("a", encoding="utf-8")
        except OSError:
            yield
            return
        with held:
            with contextlib.suppress(OSError):
                fcntl.flock(held, fcntl.LOCK_EX)
            yield

    # -- the chosen environment -------------------------------------------

    def chosen_environment(self) -> str | None:
        """The environment chosen with ``onex settings --environment``, if any."""
        value = self._block().get(_ENVIRONMENT_KEY)
        return value if isinstance(value, str) and value else None

    def choose_environment(self, environment: str) -> None:
        document = self._config_document()
        block = self._block(document)
        block[_ENVIRONMENT_KEY] = environment
        document[_BLOCK] = block
        self._write_config(document)

    # -- sessions ----------------------------------------------------------

    def load(self, environment: str) -> ModelSignInSession | None:
        """The stored session for ``environment``, or None when signed out.

        Raises ModelOnexError when an entry exists but cannot be trusted: a
        group- or world-readable credentials file, or a reference with no value.
        """
        entry = self._sessions().get(environment)
        if not isinstance(entry, dict):
            return None
        # Only this environment's own two entries are ever read, so an edited
        # config.yaml cannot make the sign-in carry another stored secret.
        access = refresh = None
        if entry.get(_ACCESS_REF_KEY) == _access_ref(environment):
            access = self._secrets.read(_access_ref(environment))
        if entry.get(_REFRESH_REF_KEY) == _refresh_ref(environment):
            refresh = self._secrets.read(_refresh_ref(environment))
        if not access or not refresh:
            raise ModelOnexError(
                f"{self.config_path} names a sign-in for {environment} whose tokens "
                f"are missing from {self.credentials_path}. {_sign_in_again(environment)}",
                error_code=EnumCoreErrorCode.CONFIGURATION_NOT_FOUND,
            )
        try:
            return ModelSignInSession(
                environment=environment,
                issuer=entry.get("issuer"),
                client_id=entry.get("client_id"),
                email=entry.get("email"),
                name=name if isinstance(name := entry.get("name"), str) else None,
                subject=entry.get("subject"),
                token_endpoint=entry.get("token_endpoint"),
                revocation_endpoint=entry.get("revocation_endpoint"),
                access_token=SecretStr(access),
                refresh_token=SecretStr(refresh),
                access_expires_at=datetime.fromisoformat(
                    str(entry.get("access_expires_at"))
                ),
                long_lived=entry.get("long_lived") is True,
            )
        except (ValidationError, ValueError) as exc:
            raise ModelOnexError(
                f"{self.config_path}: the sign-in for {environment} is incomplete. "
                f"{_sign_in_again(environment)}",
                error_code=EnumCoreErrorCode.INVALID_CONFIGURATION,
            ) from exc

    def save(self, session: ModelSignInSession) -> None:
        """Write the two tokens at 0600, then the reference-only entry.

        Tokens first: a process killed between the two writes leaves values no
        reference names (overwritten by the next sign-in, since the references
        are fixed per environment), never a reference to nothing.
        """
        environment = session.environment
        self._secrets.save(
            {
                _access_ref(environment): session.access_token.get_secret_value(),
                _refresh_ref(environment): session.refresh_token.get_secret_value(),
            }
        )
        document = self._config_document()
        block = self._block(document)
        sessions = block.get(_SESSIONS_KEY)
        sessions = sessions if isinstance(sessions, dict) else {}
        sessions[environment] = {
            "issuer": session.issuer,
            "client_id": session.client_id,
            "email": session.email,
            **({"name": session.name} if session.name else {}),
            "subject": session.subject,
            "token_endpoint": session.token_endpoint,
            "revocation_endpoint": session.revocation_endpoint,
            "access_expires_at": session.access_expires_at.isoformat(),
            **({"long_lived": True} if session.long_lived else {}),
            _ACCESS_REF_KEY: _access_ref(environment),
            _REFRESH_REF_KEY: _refresh_ref(environment),
        }
        block[_SESSIONS_KEY] = sessions
        ended = block.get(_ENDED_KEY)
        if isinstance(ended, list) and environment in ended:
            # A new sign-in: the one that ended is no longer the news (OMN-27629 AC15).
            block[_ENDED_KEY] = [name for name in ended if name != environment]
        document[_BLOCK] = block
        self._write_config(document)

    def note_ended(self, environment: str) -> None:
        """Note that ``environment``'s short sign-in ended after a break, for the onex TUI to say why."""
        document = self._config_document()
        block = self._block(document)
        ended = block.get(_ENDED_KEY)
        ended = (
            [name for name in ended if isinstance(name, str)]
            if isinstance(ended, list)
            else []
        )
        if environment not in ended:
            block[_ENDED_KEY] = [*ended, environment]
            document[_BLOCK] = block
            self._write_config(document)

    def ended(self, environment: str) -> bool:
        """Whether ``environment``'s short sign-in ended after a break and nobody has signed in since."""
        ended = self._block().get(_ENDED_KEY)
        return isinstance(ended, list) and environment in ended

    def clear(self, environment: str) -> None:
        """Remove the tokens first, then the entry naming them."""
        self._secrets.remove([_access_ref(environment), _refresh_ref(environment)])
        document = self._config_document()
        block = self._block(document)
        sessions = block.get(_SESSIONS_KEY)
        if isinstance(sessions, dict) and environment in sessions:
            del sessions[environment]
            block[_SESSIONS_KEY] = sessions
            document[_BLOCK] = block
            self._write_config(document)

    # -- config.yaml -------------------------------------------------------

    def _sessions(self) -> dict[str, object]:
        sessions = self._block().get(_SESSIONS_KEY)
        return sessions if isinstance(sessions, dict) else {}

    def _block(self, document: dict[str, object] | None = None) -> dict[str, object]:
        source = self._config_document() if document is None else document
        block = source.get(_BLOCK)
        return block if isinstance(block, dict) else {}

    def _config_document(self) -> dict[str, object]:
        try:
            document = yaml.safe_load(self.config_path.read_text())
        except (FileNotFoundError, NotADirectoryError):
            return {}
        except OSError as exc:
            log_detail("onex sign-in", repr(exc))
            raise ModelOnexError(
                say("cli_failed_read_file", file=shown_path(self.config_path)),
                error_code=EnumCoreErrorCode.PERMISSION_DENIED,
            ) from exc
        except (yaml.YAMLError, ValueError) as exc:
            raise self._damaged(exc) from exc
        if document is None:
            return {}
        if not isinstance(document, dict):
            raise self._damaged(document)
        return document

    def _damaged(self, found: object) -> ModelOnexError:
        """The file is left as it is: it may hold what the person still needs. The log gets
        only the type of what was found, a list or the error of the reader: the text of
        either can quote the file, and a gateway address with it."""
        log_detail("onex sign-in", f"{self.config_path}: {type(found).__name__}")
        return ModelOnexError(
            say("cli_failed_damaged_file", file=shown_path(self.config_path)),
            error_code=EnumCoreErrorCode.CONFIGURATION_PARSE_ERROR,
        )

    def _write_config(self, document: dict[str, object]) -> None:
        # Every other top-level key survives the round trip (OMN-16037).
        write_whole(self.config_path, yaml.safe_dump(document, sort_keys=False))
