# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerCloudCallFailure: what onex says when a cloud call fails (OMN-27629 AC7).

A key the gateway refuses is one sentence, and any other refusal keeps its words. When the
gateway does not answer, the line depends on what is known, so that nobody is told to send
a task twice: the task was not sent, it may have started, the gateway accepted it and
then went quiet, or it said that the task ended and only the result did not come. JSON
that is not the gateway's own answer counts as no answer. These lines do not say the
cause, so its names and numbers are kept in ~/.onex/logs/onex.log.

This is also the one place that decides what onex may say of a gateway address. One that a
person typed can hold a password, in more ways than a rule can list, so nothing of it is
shown or logged. An error can quote an address too: the launcher asks here (``kept``) what
its log may keep of an error that nobody expected.
"""

from __future__ import annotations

import re
import shlex
import traceback
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, Final
from urllib.parse import urlsplit
from uuid import UUID

import click
import httpx
from omnibase_core.cli.cli_user_config import user_config_path
from omnibase_core.enums.enum_core_error_code import EnumCoreErrorCode
from omnibase_core.errors.model_onex_error import ModelOnexError
from pydantic import ValidationError

from omnimarket.handlers.cli_failure import log_detail, say
from omnimarket.nodes.node_onex_setup_effect.handlers.cloud_receipt import (
    _Environment,
    _named_by_gateway,
    _needs_a_key,
    _onex,
    _refusal_line,
    _same_gateway,
    _where,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_cloud_call_failure import (
    ModelCloudCallFailure,
    ModelCloudCallFailureRequest,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.environment_choice import (
    chosen_environment_name,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
    load_sign_in_environments,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
    StoreSignInSession,
)

__all__ = ["HandlerCloudCallFailure", "environment_in_use"]

#: httpx errors raised before a request leaves this computer. Any other one can come
#: after the gateway already has the task.
_NOT_SENT: Final[frozenset[str]] = frozenset(
    {
        "ConnectError",
        "ConnectTimeout",
        "InvalidURL",
        "PoolTimeout",
        "UnsupportedProtocol",
    }
)
#: The numbers that stand for no answer: a proxy's 502, 503 and 504, and those Cloudflare
#: sends when it cannot reach the gateway, or waits too long for it (520 to 526, 530).
_NO_ANSWER_NUMBER: Final[str] = "(?:50[234]|52[0-6]|530)"
#: The task client's own words for no answer. Read from the start of the text, so words that
#: the gateway sent are never matched.
_NO_ANSWER_TEXT: Final[re.Pattern[str]] = re.compile(
    rf"the gateway failed to [a-z ]+ with {_NO_ANSWER_NUMBER}\."
)
#: The same at login, or an answer that is not the gateway's: a web page. These texts start
#: with the address, and any character can stand in one. Read only for a command that asks:
#: a wrong match there only says to try again.
_NO_ANSWER_AT_LOGIN: Final[re.Pattern[str]] = re.compile(
    rf".+?( answered HTTP {_NO_ANSWER_NUMBER};| answered 200 "
    r"| to verify the stored credential\.)",
    re.DOTALL,
)
#: The code that reads, saves or calls a gateway address, and the libraries it uses for it.
#: The text of any error out of it can quote the address, so a log keeps kind and place.
_GATEWAY_CODE: Final[re.Pattern[str]] = re.compile(
    r"(httpx|httpcore|idna|yaml|urllib|ipaddress|omnimarket\.cli\.cli_cloud"
    r"|omnibase_infra\.gateway"
    r"|omnimarket\.nodes\.node_onex_sign_in_effect\.(cli|handlers)"
    r"|omnimarket\.nodes\.node_onex_setup_effect\.(cli_cloud_mode|doctor_check_cloud)"
    r")[.:]"
)
#: The HTTP number in onex's own words, from the task client and from the check at login.
_HTTP_NUMBER: Final[re.Pattern[str]] = re.compile(
    r"the gateway failed to [a-z ]+ with (\d{3})\."
    r"|.* answered (?:HTTP )?(\d{3})(?:; the stored credential| with a | carrying )",
    re.DOTALL,
)


def _causes(error: BaseException | None) -> Iterator[BaseException]:
    """The error and what it was raised from: a status check that fails as the time limit
    ends is a TIMEOUT_EXCEEDED with the real failure below it."""
    while error is not None:
        yield error
        error = error.__cause__


def environment_in_use(
    onex_home: Path | None,
) -> tuple[_Environment | None, Mapping[str, _Environment]]:
    """The environment this run uses, and every one the environments file names.

    OMN-27629: plain onex is prod, ``onex --dev``/``--staging`` pick the others. None
    when the file cannot be read or names no such environment; the cloud commands
    then need ``--base-url``, and a line names no environment.
    """
    try:
        default, environments = load_sign_in_environments()
        home = onex_home or user_config_path().parent
        saved = StoreSignInSession(onex_home=home).chosen_environment()
    except Exception:  # an unreadable file or config: no environment
        return None, {}
    return environments.get(chosen_environment_name(saved, default)), environments


class HandlerCloudCallFailure:
    """The one line for a cloud call that failed."""

    def handle(self, request: ModelCloudCallFailureRequest) -> ModelCloudCallFailure:
        home = request.typed.get("onex_home")
        in_use, environments = environment_in_use(
            home if isinstance(home, Path) else None
        )
        if request.no_key is not None:
            line = self._no_saved_key(request.error, request.no_key, in_use)
            return ModelCloudCallFailure(line=line)
        causes = list(_causes(request.error))
        if isinstance(request.error, ModelOnexError) and not any(
            self._no_answer(cause, request.sends_a_task) for cause in causes
        ):
            asked = _named_by_gateway(request.gateway) or in_use  # who refused
            return ModelCloudCallFailure(line=_refusal_line(request.error, asked))
        log_detail("onex cloud", "\n".join(map(self.kind, causes)))
        ours = self._ours(request.gateway, environments)
        typed = bool(environments) and ours is None
        where = _where(ours) if ours else "OmniNode Cloud"
        if typed:
            where = say("cloud_cli_typed_gateway")
        if request.accepted is not None:
            same = request.typed.get("base_url") is not None and ours is None
            known = "stopped_answering"
            if (
                request.ended is not None
                and request.ended.workflow_id == request.accepted.workflow_id
                and request.ended.correlation_id == request.accepted.correlation_id
            ):
                known = "ended_no_result"
                where = say("cloud_cli_typed_gateway_inside") if typed else where
            line = say(
                f"cloud_cli_{known}{'_typed' if same else ''}",
                where=where,
                command=self._receipt_command(request, in_use, ours),
            )
        elif request.sends_a_task and not any(
            type(cause).__name__ in _NOT_SENT for cause in causes
        ):
            line = say("cloud_cli_no_clear_answer", where=where)
        else:
            line = say(
                f"cloud_cli_no_answer{'_at_address' if typed else ''}",
                where=where,
            )
        return ModelCloudCallFailure(line=line)

    def _no_answer(self, cause: BaseException, sends_a_task: bool) -> bool:
        text = str(getattr(cause, "message", ""))
        return (
            isinstance(cause, ValidationError)
            or getattr(cause, "error_code", None)
            in (
                EnumCoreErrorCode.NETWORK_ERROR,
                EnumCoreErrorCode.PARSING_ERROR,
            )
            or bool(_NO_ANSWER_TEXT.match(text))
            or (not sends_a_task and bool(_NO_ANSWER_AT_LOGIN.match(text)))
        )

    def failed(
        self, error: Exception, gateway: str, **known: Any
    ) -> click.ClickException:
        """The same line as the error that ends the command that runs now."""
        typed = click.get_current_context().params
        request = ModelCloudCallFailureRequest(
            error=error, gateway=gateway, typed=typed, **known
        )
        return click.ClickException(self.handle(request).line)

    def _no_saved_key(
        self, error: Exception, by_hand: str, in_use: _Environment | None
    ) -> str:
        """The line when the saved key cannot be read: plain words with the fix, never the
        store's error code. A damaged saved address is not repeated: with no environment to
        name, the line is ``by_hand``, the way to save a key again."""
        if in_use is not None:
            return _needs_a_key(in_use)
        return by_hand if isinstance(error, ValidationError) else str(error)

    def refuse_unreadable(self, address: str | None) -> None:
        """Stop here when the address cannot be read: nothing is sent to it."""
        why = None if address is None else self.why_unreadable(address)
        if why is not None:
            raise self.failed(why, address or "") from None

    def _ours(
        self, gateway: str, environments: Mapping[str, _Environment]
    ) -> _Environment | None:
        """The environment with exactly this gateway. One with a user name or a password
        in it counts as typed, also when it stands in a person's own environments file."""
        exact = {e.gateway.rstrip("/"): e for e in environments.values()}
        return None if "@" in gateway else exact.get(gateway.rstrip("/"))

    def why_unreadable(self, address: str) -> Exception | None:
        """Why onex cannot read this address, or None. It is read as a real call reads it,
        and by every other reader that onex uses later: what one of them refuses could
        reach another host than the other ones think."""
        try:
            path = f"/v1/workflows/{UUID(int=0)}/receipt"
            asked = httpx.Request("GET", f"{address}{path}").url
            _ = asked.host  # decodes an international name, which can fail by itself
            asked.raw_host.decode("ascii").encode("idna")  # the name lookup
            _ = urlsplit(address).port
            if not _same_gateway(address):
                raise ValueError("no host")
        except Exception as error:  # each reader has kinds of its own
            return error
        return None

    def kind(self, error: BaseException) -> str:
        """The error in names and numbers only: its own text can hold an address, the key,
        or what the gateway sent back, the task included."""
        if isinstance(error, ValidationError):
            fields = (
                f"{'.'.join(map(str, one['loc']))} {one['type']}"
                for one in error.errors()
            )
            return f"{error.title}: {', '.join(fields)}"
        if not isinstance(error, ModelOnexError):
            number = getattr(error, "errno", None)  # of the system, a full disk for one
            known = f" {number}" if isinstance(number, int) else ""
            return f"{type(error).__name__}{known}"
        code = getattr(error.error_code, "value", error.error_code)
        answered = _HTTP_NUMBER.match(str(error.message))
        found = "".join(answered.groups("")) if answered else ""
        return f"{type(error).__name__} {code} {found}".rstrip()

    def kept(self, error: BaseException) -> str:
        """An unexpected error for the log: whole, so that support can work with it. One
        that came through the gateway code, or that quotes the values it refuses, keeps
        its kinds and places only: its text can hold what was typed."""
        chain = list(self._chain(error))
        places = [self._places(one) for one in chain]
        if not any(isinstance(one, ValidationError) for one in chain) and not any(
            _GATEWAY_CODE.match(place) for where in places for place in where
        ):
            return "".join(traceback.format_exception(error))
        return "\n".join(
            "\n  at ".join((self.kind(one), *where))
            for one, where in zip(chain, places, strict=True)
        )

    def _chain(self, error: BaseException | None) -> Iterator[BaseException]:
        """The error and what it came from, as far as Python shows it."""
        while error is not None:
            yield error
            if isinstance(error, BaseExceptionGroup):
                for one in error.exceptions:
                    yield from self._chain(one)
            hidden = None if error.__suppress_context__ else error.__context__
            error = error.__cause__ or hidden

    def _places(self, error: BaseException) -> list[str]:
        """Where in the code it went through: module, line and function."""
        return [
            f"{frame.f_globals.get('__name__')}:{line} {frame.f_code.co_name}"
            for frame, line in traceback.walk_tb(error.__traceback__)
        ]

    def _receipt_command(
        self,
        request: ModelCloudCallFailureRequest,
        in_use: _Environment | None,
        ours: _Environment | None,
    ) -> str:
        """The command that gets this run later. An address is from our own list."""
        words = (_onex(in_use) if in_use else "onex").split()
        words += [
            "cloud",
            "receipt",
            str(request.accepted and request.accepted.workflow_id),
        ]
        for name in ("base_url", "api_key_file", "onex_home"):
            value = request.typed.get(name)
            if name == "base_url":
                value = value and ours and ours.gateway
            if value:
                words += [f"--{name.replace('_', '-')}", str(value)]
        return shlex.join(words)
