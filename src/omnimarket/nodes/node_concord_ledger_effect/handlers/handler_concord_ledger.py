# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One pass over the Concord list: each message not yet on the ledger becomes one bus event and one row.

The append host arbitrates concurrent or stale reads by row id. One redacted event and its append
identity stay in the recorder's outbox until publication succeeds. Replaying that request is distinct
from finding a row that an earlier, completed pass wrote.
A row is a STATUS row with no ``to=`` cell, so it enters no lane's inbox.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import socket
import subprocess
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import datetime, timedelta
from importlib import resources
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import yaml
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.utils.util_dlq_credential_redaction import (
    CREDENTIAL_VALUE_PATTERNS,
    is_credential_field_name,
)
from pydantic import ValidationError

from omnimarket.delegated_test_loop.lab_run_bus import (
    ProtocolLabRunBus,
    event_type_for,
)
from omnimarket.handlers.bus_binding import outbox
from omnimarket.handlers.bus_binding.select import default_state_dir
from omnimarket.handlers.overlay_store.snapshot_root import write_atomic
from omnimarket.handlers.prompt_screening.key_shapes import KEY_SHAPES
from omnimarket.handlers.prompt_screening.named_secrets import PASS_OWNERS, plain_name
from omnimarket.handlers.prompt_screening.stated_secret import (
    CURLY_QUOTES,
    GIVEN_AFTER,
    NOUN,
    PIN_VALUE,
    VALUE_AS,
    WITH_NOUN,
    is_shaped,
    is_word_value,
    value_after_noun,
)
from omnimarket.models.work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.models.work_ledger_query.model_work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
)
from omnimarket.nodes.node_agent_message_client_effect.adapter_concord_cli import (
    ConcordCli,
)
from omnimarket.nodes.node_agent_message_client_effect.ports.protocol_concord_inbox import (
    ConcordUnavailableError,
)
from omnimarket.nodes.node_concord_ledger_effect.models.model_concord_ledger import (
    EnumConcordLedgerMode,
    ModelConcordLedgerRequest,
    ModelConcordLedgerResult,
    ModelConcordLedgerSettings,
    ModelConcordListedMessage,
    ModelConcordMessageRecorded,
    ModelConcordPendingRecord,
)
from omnimarket.nodes.node_concord_ledger_effect.protocols import (
    ConcordLedgerBusError,
    ConcordLedgerUnreadableError,
    ProtocolConcordLedger,
    ProtocolConcordList,
)
from omnimarket.nodes.node_lab_alarm.adapters.bus_adapters import BusQueryCaller
from omnimarket.nodes.node_lab_alarm.protocols import ProjectionUnreadableError
from omnimarket.work_ledger_bus.bus import WorkLedgerAppendCaller

logger = logging.getLogger(__name__)

NODE = "node_concord_ledger_effect"
ROW_LANE = "concord-ledger"
_MESSAGE_CELL = "concord_message="
_ROW_CHARS = 65536
#: What would split a row or a cell: the separator, and every character a line reader breaks on.
_BREAKERS = re.compile("[|\\x00-\\x1f\\x7f\\x85\\u2028\\u2029]")

_OWN_APPEND = frozenset(
    {
        EnumWorkLedgerAppendStatus.ACCEPTED,
        EnumWorkLedgerAppendStatus.DUPLICATE,
    }
)


_TOKEN_PATTERNS: tuple[re.Pattern[str], ...] = (
    KEY_SHAPES,
    re.compile(r"(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{20,}"),
    re.compile(r"xox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
)
_PEM_BEGIN = re.compile(r"-----BEGIN [^-]*PRIVATE KEY-----")
_PEM_END = re.compile(r"(-----END [^-]*PRIVATE KEY-----)[^\n]*")
#: A URL's login: ``user:password`` with either side empty or not, or a long user alone (a token).
_URL_USERINFO = re.compile(r"://([^/\s\"'<>@:]*:[^/\s\"'<>]+|[^/\s\"'<>@:?#]{12,})@")
#: A name and its separator, never its value: a value may hold the next name (``Note: password=x``).
_NAMED = re.compile(
    r"(?<![A-Za-z0-9_.-])(?P<name>[A-Za-z0-9_.-]+)\\?[\"']?\s*(?:=|:(?!:|//))\s*"
)
_FLAG = re.compile(r"(?<![A-Za-z0-9_.-])(?P<name>--[A-Za-z][A-Za-z0-9-]*)\s+")
_VALUE = re.compile(r"(?i:Basic|Bearer|Token)\s+\S+|\"[^\"\n]*\"|'[^'\n]*'|\S+")
_USER_FLAG = re.compile(r"-u\s+(\S+)")
#: ``pw``, ``pwd`` and ``pass`` as a name, also written onto its owner (``SSHPASS``).
_SHORT_PASSWORD_NAME = re.compile(
    rf"(?:^|_)pw$|pwd$|^pass$|(?:^|_)(?:{PASS_OWNERS})_?pass$"
)
#: JSON's escapes: each becomes as many spaces, so what is found still fits the text.
_ESCAPES = re.compile(r"\\[ntr]|\\{1,4}(?=[\"'])")
#: A client command ends at an unquoted shell separator. Quoted SQL and backslash
#: continuations belong to the same command.
_MYSQL_COMMAND = re.compile(
    r"""
    \b(?:mysql|mariadb)(?:-?dump|-?admin)?(?=[ \t])
    (?:
        [^\n\\;&|'"]
      | (?<=>)& | &(?=>)
      | \\(?:\r?\n|.)
      | '(?:[^'\n\\]|\\(?:\r?\n)?)*'?
      | "(?:[^"\n\\]|\\(?:\r?\n|.))*"?
    )*
    """,
    re.VERBOSE,
)
#: Its ``-p`` takes the password only when attached; a lone ``-p`` asks at the prompt.
_ATTACHED_P = re.compile(r"(?<=\s)-p")
#: ``sshpass`` takes it after its own ``-p``, which follows only other options of its own.
_SSHPASS_P = re.compile(
    r"\bsshpass(?:[ \t]+-(?:[evh]+|[fdP][ \t]*\S+)){0,8}[ \t]+-[evh]*p(?:[ \t]|\\\r?\n)*"
)
#: A pull request after a verdict (``PASS: repo#12``), which is no password.
_PR_REF = re.compile(
    r"(?:[a-z][a-z_./-]*|[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#\d{1,7}[).,:;]*"
)
#: A PIN in quotes; with the quotes made spaces it reads as the bare digits, places unchanged.
_QUOTED_PIN = re.compile(rf"([\"'`])({PIN_VALUE.pattern})\1", PIN_VALUE.flags)
#: A plain word is a password before "as the password" only when the sentence gives it.
_GIVES = re.compile(
    r"\b(?:use[sd]?|using|set|type[sd]?|enter(?:ed|s)?|try|pick|choose|put)\s{1,4}\Z",
    re.IGNORECASE,
)
#: Markdown and HTML marks that style a label or open a list item. The message keeps them; the
#: label rules read past them. An underscore inside a name (``DB_PASS``) is no mark.
_STYLE_MARKS = re.compile(
    r"\*+|`+|~~|</?(?:b|strong|i|em|u|code|kbd)>|(?<![A-Za-z0-9])_+|_+(?![A-Za-z0-9])"
    r"|(?m:^[ \t]{0,8}[-+\u2022](?=[ \t]))"
)
_TO_SPACE = re.compile(r"\S+")
#: What a label rule can take for a value when a label is styled: a closing or list mark.
_ONLY_MARKS = re.compile(rf"(?:[\s+\u2022-]|{_STYLE_MARKS.pattern})+")
#: A dash after a password label that is styled or opens a list item, with one word left on the line.
_DASH_LABEL = re.compile(
    r"(?:^[ \t]{0,8}[-*+\u2022][ \t]{1,4}[*_`]{0,3}|[*_`]{1,3})"
    r"(?:password|passwd|passcode|pwd|pw)[*_`]{0,3}[ \t]{1,4}"
    r"(?P<dash>[-\u2013\u2014])(?=[ \t]{1,4}\S+[ \t]*$)",
    re.IGNORECASE | re.MULTILINE,
)
# A random string under no name: a long run read as many short fragments, or a long unbroken word of
# letters and digits. A run that carries a date stamp is a file, lane or image name.
_LONG_RUN = re.compile(r"[A-Za-z0-9+/=_-]{24,}")
_WORD_PART = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|[0-9]+")
_LONG_WORD = re.compile(r"[A-Za-z0-9]{32,}")
_DATE_STAMP = re.compile(r"\d{4}-\d{2}-\d{2}|\d{8}T\d{6}Z")
_HEX_WORD = re.compile(r"[0-9a-fA-F]+")
#: The words before a hex run that name it as a commit or a digest.
_HASH_NAMED = re.compile(
    r"(?:\b(?:head|commit|sha|sha1|sha256|sha-256|digest|revision|rev|base|tree|blob|at|merge|merged)\b"
    r"[\s=:]{0,3}|#\d{1,7}[\s=:(]{1,3}|@)\Z",
    re.IGNORECASE,
)
_HASH_NAME_CHARS = 16
#: A bare value of 40 or 64 hex digits may be a commit or a digest, or a key. It is recorded only when the
#: word right before it is one of these names, alone or as a pair (``base_sha``). In every other place it is
#: withheld: no list of words that name a secret is ever whole.
_HARMLESS = (
    r"(?:head|commit|sha|sha-?1|sha-?256|digest|revision|rev|base|tree|blob|merge|merged"
    r"|request[ _-]?id)"
)
#: The name starts a word of its own: text start, white space or an opening mark stands before it.
_HARMLESS_NAMED = re.compile(
    rf"(?:\A|[\s\"'`(\[{{<*/,;|])(?:{_HARMLESS}[_-])?{_HARMLESS}[\"'`*]{{0,3}}[\s=:(\[/]{{0,3}}[\"'`*]{{0,3}}\Z",
    re.IGNORECASE,
)
_NAMED_LENGTHS = (40, 64)
#: Longer than the longest match above, so a name is never read without what stands before it.
_HARMLESS_CHARS = 64
#: A code file with its line numbers (``authorization.py:52-154``) is no named field. The numbers stand
#: right behind the colon; anything else after a file name is read as its value.
_LINE_NUMBERS = re.compile(r"\d{1,5}(?:[-\u2013,:]\d{1,5})*[-\u2013.,:;)\]\"'`*]*")
_CODE_FILE = re.compile(r"\.(?:py|ts|tsx|sql)\Z", re.IGNORECASE)
_RUN_CHARS = 24
_FRAGMENT_CHARS = 2.7


def _quoted_span(text: str, start: int, end: int) -> tuple[int, int]:
    if end - start >= 2 and text[start] in "\"'`" and text[end - 1] == text[start]:
        return start + 1, end - 1
    return start, end


def _is_short_password_name(name: str) -> bool:
    """Whether ``name`` (``pw``, ``--pwd``, ``smtpPass``, ``db.pass``) holds a password."""
    # The end of a name says what it holds, and the text it comes from may be long.
    plain, _ = plain_name(name[-80:].lstrip("-").replace(".", "_"))
    return bool(_SHORT_PASSWORD_NAME.search(plain))


def _value_before_noun(match: re.Match[str]) -> tuple[int, int] | None:
    """The value in phrases such as 'use ... as the password'."""
    noun = match["noun"].lower()
    if noun == "pin":
        start, end = _quoted_span(match.string, *match.span("value"))
        return (start, end) if PIN_VALUE.fullmatch(match.string, start, end) else None
    value = match["value"].rstrip(".:!?")
    if match["value"][0] in "\"'`" or is_shaped(value):
        return match.span("value")
    start = match.start("value")
    given = _GIVES.search(match.string, max(0, start - 16), start)
    if noun != "secret" and given and is_word_value(value):
        return match.span("value")
    return None


def _said_spans(text: str) -> list[tuple[int, int]]:
    """Where ``text`` says a password, passcode or PIN in words.

    The screening of prompts reads these; here "key" and "token" are left out, for in a
    message they most often name a ticket or a field. A plain word can be given
    either before or after "the password".
    """
    same = _ESCAPES.sub(lambda m: " " * len(m[0]), text).translate(CURLY_QUOTES)
    bare_pins = _QUOTED_PIN.sub(r" \2 ", same)
    found = [
        value_after_noun(same, noun)
        or (value_after_noun(bare_pins, noun) if noun["pin"] else None)
        for noun in NOUN.finditer(same)
        # The named assignment rule already handles the shell's PWD, including quotes.
        if not noun["shaped"] and not same.startswith("PWD=", noun.start())
    ]
    spans = [span for span in found if span]
    for match in VALUE_AS.finditer(same):
        if span := _value_before_noun(match):
            spans.append(span)
    for pattern, trailing, is_given in GIVEN_AFTER:
        counts = is_word_value if pattern is WITH_NOUN else is_given
        for match in pattern.finditer(same):
            value = match["value"].rstrip(trailing)
            if counts(value):
                spans.append((match.start("value"), match.start("value") + len(value)))
    return spans


def _is_no_login(field: re.Match[str], value: str) -> bool:
    """The shell's working directory, or the subject of a pass verdict."""
    name = field["name"]
    if name in ("PWD", "OLDPWD"):
        start, _ = _quoted_span(value, 0, len(value))
        return value.startswith("/", start)
    return (
        name.lower() == "pass"
        and field[0].rstrip().endswith(":")
        and _PR_REF.fullmatch(value) is not None
    )


def _command_value_bounds(text: str) -> Iterator[tuple[int, int]]:
    """Where a command's flag puts a password, and where that command ends."""
    for flag in _SSHPASS_P.finditer(text):
        yield flag.end(), len(text)
    for command in _MYSQL_COMMAND.finditer(text):
        for flag in _ATTACHED_P.finditer(text, *command.span()):
            yield flag.end(), command.end()


def _is_hash(text: str, start: int, length: int) -> bool:
    """Whether the hex run at ``start`` is a commit or a digest and no key."""
    if length in _NAMED_LENGTHS:
        before = text[max(0, start - _HARMLESS_CHARS) : start]
        return _HARMLESS_NAMED.search(before) is not None
    before = text[max(0, start - _HASH_NAME_CHARS) : start]
    return _HASH_NAMED.search(before) is not None


def _is_file_line(field: re.Match[str], value: str) -> bool:
    """A code file with its line numbers (``authorization.py:52``)."""
    return (
        field[0].endswith(":")
        and _CODE_FILE.search(field["name"]) is not None
        and _LINE_NUMBERS.fullmatch(value) is not None
    )


def _random_spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for run in _LONG_RUN.finditer(text):
        token = run.group()
        if _DATE_STAMP.search(token):
            continue
        parts = _WORD_PART.findall(token)
        chars = sum(map(len, parts))
        if (
            chars >= _RUN_CHARS
            and any(c.islower() for c in token)
            and any(c.isupper() for c in token)
            and chars / len(parts) < _FRAGMENT_CHARS
        ):
            spans.append(run.span())
            continue
        for found in _LONG_WORD.finditer(token):
            word = found.group()
            if word.isdigit() or word.isalpha():
                continue
            start, end = run.start() + found.start(), run.start() + found.end()
            if _HEX_WORD.fullmatch(word) and _is_hash(text, start, len(word)):
                continue
            spans.append((start, end))
    return spans


def _collect(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = _random_spans(text)
    for pattern in (*CREDENTIAL_VALUE_PATTERNS, *_TOKEN_PATTERNS):
        for match in pattern.finditer(text):
            spans.append(match.span())
    covered = 0
    for begin in _PEM_BEGIN.finditer(text):
        if begin.start() < covered:  # an opener inside a block already withheld
            continue
        end_match = _PEM_END.search(text, begin.end())
        spans.append((begin.start(), end_match.end() if end_match else len(text)))
        # The rest of the end line is withheld too, but it may open the next block.
        covered = end_match.end(1) if end_match else len(text)
    for match in _URL_USERINFO.finditer(text):
        spans.append(match.span(1))
    for match in _USER_FLAG.finditer(text):
        if ":" in match.group(1):
            spans.append(_quoted_span(text, *match.span(1)))
    for start, limit in _command_value_bounds(text):
        value = _VALUE.match(text, start)
        if value is None:
            continue
        end = value.end()
        # "-pword;" ends at the command's end; "-pword&more" is withheld whole.
        if limit < end and not text[limit:end].strip(";&|"):
            end = limit
        spans.append(_quoted_span(text, start, end))
    spans.extend(_label_spans(text))
    return spans


def _unstyled(text: str) -> str:
    """``text`` with each style mark made spaces, so what is found still fits the text."""
    chars = list(text)
    for found in _DASH_LABEL.finditer(text):
        chars[found.start("dash")] = ":"
    return _STYLE_MARKS.sub(lambda m: " " * len(m[0]), "".join(chars))


def _label_spans(text: str) -> list[tuple[int, int]]:
    """Where a named field, a long flag or a sentence gives a password, styled label or not."""
    spans: list[tuple[int, int]] = []
    for view in dict.fromkeys((text, _unstyled(text))):
        for pattern in (_NAMED, _FLAG):
            for match in pattern.finditer(view):
                name = match.group("name")
                short = _is_short_password_name(name)
                if not (short or is_credential_field_name(name)):
                    continue
                value = _VALUE.match(view, match.end())
                if value is not None and not (
                    _is_no_login(match, value.group())
                    or (pattern is _NAMED and _is_file_line(match, value.group()))
                ):
                    spans.append(_quoted_span(view, *value.span()))
        spans.extend(_said_spans(view))
    return [
        _whole_value(text, start, end)
        for start, end in spans
        if _in_quotes(text, start, end) or not _ONLY_MARKS.fullmatch(text, start, end)
    ]


def _in_quotes(text: str, start: int, end: int) -> bool:
    """Whether the message itself quotes the span: then even marks alone are a value."""
    return (
        start > 0
        and text[start - 1] in "\"'"
        and text[end : end + 1] == text[start - 1]
    )


def _whole_value(text: str, start: int, end: int) -> tuple[int, int]:
    """The span widened to what a style mark cut off: the code span, or the word around the mark."""
    if text[start - 1 : start] == "`":
        close = text.find("`", end)
        if close >= 0 and "\n" not in text[end:close]:
            return start, close
    mark = _STYLE_MARKS.match(text, end)
    if mark and text[mark.end() : mark.end() + 1].isalnum():
        rest = _TO_SPACE.match(text, end)
        return start, end + len(rest.group().rstrip("*_`~.,;:!?)\"'")) if rest else end
    return start, end


def _merge(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if start >= end:
            continue
        if merged and start <= merged[-1][1]:
            if end > merged[-1][1]:
                merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))
    return merged


def withhold_logins(text: str) -> tuple[str, int]:
    """Replace each login- or key-shaped part with a length/hash marker."""
    merged = _merge(_collect(text))
    if not merged:
        return text, 0
    parts: list[str] = []
    cursor = 0
    for start, end in merged:
        parts.append(text[cursor:start])
        held = text[start:end]
        digest = hashlib.sha256(held.encode("utf-8")).hexdigest()
        parts.append(f"[withheld login or key: chars={len(held)} sha256={digest}]")
        cursor = end
    parts.append(text[cursor:])
    return "".join(parts), len(merged)


def _cell(value: str) -> str:
    return _BREAKERS.sub(lambda m: f"%{ord(m.group()):04X}", value)


def _text_cell(text: str) -> str:
    """``text``, whole, as one JSON string that cannot forge a cell or a row."""
    encoded = json.dumps(text, ensure_ascii=False)
    return _BREAKERS.sub(lambda m: f"\\u{ord(m.group()):04x}", encoded)


def _thread(message_id: str, replies: dict[str, str | None]) -> str:
    """The first message of the reply chain, which is what Concord calls a thread."""
    seen = {message_id}
    current = message_id
    while (parent := replies.get(current)) is not None and parent not in seen:
        seen.add(parent)
        current = parent
    return current


def recorded_message_cells(rows: tuple[str, ...]) -> frozenset[str]:
    """The ``concord_message`` cell of every row an earlier pass wrote."""
    return frozenset(
        cell.removeprefix(_MESSAGE_CELL)
        for row in rows
        for cell in row.split(" | ")
        if cell.startswith(_MESSAGE_CELL)
    )


def ledger_row(
    event: ModelConcordMessageRecorded, now: datetime, request_id: UUID
) -> str:
    """The one STATUS row of a message; the append host requires its request's ``req=`` cell."""
    cells = (
        now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "STATUS",
        f"lane={ROW_LANE}",
        f"id={_row_id(event.message_id)}",
        f"{_MESSAGE_CELL}{_cell(event.message_id)}",
        f"sender={_cell(event.sender)}",
        f"recipient={_cell(event.recipient)}",
        f"thread={_cell(event.thread)}",
        f"reply_to={_cell(event.reply_to or 'none')}",
        f"task={_cell(event.task_id or 'none')}",
        f"sent_at={event.sent_at.isoformat()}",
        f"withheld_parts={event.withheld_parts}",
        f"req={request_id}",
        f"text={_text_cell(event.text)}",
    )
    return " | ".join(cells)


def _row_id(message_id: str) -> str:
    return f"concord-{uuid5(NAMESPACE_URL, message_id)}"


class ConcordListingCli(ConcordCli):
    """The relay's Concord adapter plus the listing of every agent, run as the configured agent.

    The command inherits the caller's environment, so no setting is read here.
    """

    def __init__(
        self,
        command: tuple[str, ...],
        *,
        agent_id: str,
        agent_kind: str,
        timeout: float,
    ) -> None:
        super().__init__(
            command,
            agent_id=agent_id,
            agent_kind=agent_kind,
            timeout=timeout,
            environ={},
        )
        self._argv = (
            "env",
            f"CONCORD_AGENT_ID={agent_id}",
            f"CONCORD_AGENT_KIND={agent_kind}",
            *command,
        )
        self._limit_seconds = timeout

    def _run(
        self, args: list[str], stdin: str = ""
    ) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                [*self._argv, *args],
                input=stdin,
                capture_output=True,
                text=True,
                timeout=self._limit_seconds,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired, UnicodeError) as exc:
            raise ConcordUnavailableError(
                f"concord {' '.join(args[:2])}: {type(exc).__name__}"
            ) from None

    def message_list(self, limit: int) -> tuple[dict[str, object], ...]:
        """The newest ``limit`` messages of every agent, as records; marks nothing."""
        output = self._checked(["messages", "--limit", str(limit), "--json"])
        try:
            rows = json.loads(output)
        except ValueError:
            rows = None
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise ConcordUnavailableError(
                "concord messages did not answer with a message list"
            )
        return tuple(rows)


class ConcordLedgerPass:
    """Join the Concord list to the ledger: ``record`` writes what is missing, ``check`` only names it."""

    def __init__(
        self,
        *,
        settings: ModelConcordLedgerSettings,
        concord: ProtocolConcordList,
        ledger: ProtocolConcordLedger,
        host: str,
    ) -> None:
        self._settings = settings
        self._concord = concord
        self._ledger = ledger
        self._host = host

    async def run(self, request: ModelConcordLedgerRequest) -> ModelConcordLedgerResult:
        try:
            messages = self._listed()
            oldest = min((m.sent_at for m in messages), default=request.now)
            recorded = recorded_message_cells(await self._ledger.recorded_rows(oldest))
        except (ConcordUnavailableError, ConcordLedgerUnreadableError) as exc:
            return _failed(request, str(exc))
        absent = [m for m in messages if _cell(m.message_id) not in recorded]
        if request.mode is EnumConcordLedgerMode.CHECK:
            newest = request.now - timedelta(
                seconds=self._settings.check_min_age_seconds
            )
            missing = tuple(m.message_id for m in absent if m.sent_at <= newest)
            return ModelConcordLedgerResult(
                mode=request.mode,
                status="failed" if missing else "ok",
                listed=len(messages),
                missing=missing,
            )
        return await self._record(request, messages, absent)

    def _listed(self) -> list[ModelConcordListedMessage]:
        limit = self._settings.list_limit
        rows = self._concord.message_list(limit)
        if len(rows) >= limit:
            raise ConcordUnavailableError(
                f"concord returned {len(rows)} messages, the whole limit: older ones may be unread"
            )
        try:
            listed = [ModelConcordListedMessage.model_validate(row) for row in rows]
        except ValidationError as exc:
            fields = sorted({str(e["loc"][0]) for e in exc.errors(include_input=False)})
            raise ConcordUnavailableError(
                f"a concord message lacks a usable {', '.join(fields)}"
            ) from None
        # A message listed twice is one message: one event, one row.
        return list({m.message_id: m for m in listed}.values())

    async def _record(
        self,
        request: ModelConcordLedgerRequest,
        messages: list[ModelConcordListedMessage],
        absent: list[ModelConcordListedMessage],
    ) -> ModelConcordLedgerResult:
        settings = self._settings
        root = Path(settings.state_root) if settings.state_root else default_state_dir()
        scope = uuid5(
            NAMESPACE_URL,
            json.dumps(
                [settings.workspace_root, settings.bus_lane, settings.ledger_lane]
            ),
        )
        state = root / NODE / str(scope)
        try:
            outbox.outbox_dir(state).mkdir(parents=True, exist_ok=True)
            with outbox.try_hold_drain_lock(state) as held:
                if not held:
                    return _failed(request, "another Concord pass holds the outbox")
                return await self._drain(request, messages, absent, state / "pending")
        except (OSError, ValidationError) as exc:
            return _failed(request, f"Concord outbox unavailable: {type(exc).__name__}")

    async def _drain(
        self,
        request: ModelConcordLedgerRequest,
        messages: list[ModelConcordListedMessage],
        absent: list[ModelConcordListedMessage],
        pending_dir: Path,
    ) -> ModelConcordLedgerResult:
        # An unanswered append may already be visible. Finish its event first,
        # even if Concord has since reordered or removed the original message.
        todo: dict[str, ModelConcordPendingRecord | ModelConcordListedMessage] = {}
        for path in sorted(pending_dir.glob("*.json")):
            pending = ModelConcordPendingRecord.model_validate_json(path.read_bytes())
            todo[pending.event.message_id] = pending
        pending_ids = set(todo)
        for message in absent:
            todo.setdefault(message.message_id, message)

        replies = {m.message_id: m.reply_to for m in messages}
        written: list[str] = []
        refused: list[str] = []
        error = ""
        for message_id in tuple(todo):
            # A stale projection may include the entire settled prefix. It
            # must not consume a caller's limit before we reach new messages.
            if len(written) + len(refused) == self._settings.max_messages_per_pass:
                break
            item = todo[message_id]
            if isinstance(item, ModelConcordListedMessage):
                item = self._prepare(item, replies, request.now)
            checkpoint = pending_dir / f"{uuid5(NAMESPACE_URL, message_id)}.json"
            try:
                status = await self._deliver(item, checkpoint)
            except ConcordLedgerBusError as exc:
                error = str(exc)
                break
            if status is EnumWorkLedgerAppendStatus.REFUSED:
                refused.append(message_id)
                # A refusal on replay says nothing about the first attempt.
                # Preserve its checkpoint until the host can settle it, and
                # continue with the next message.
                if message_id not in pending_ids:
                    checkpoint.unlink(missing_ok=True)
            else:
                del todo[message_id]
                if status in _OWN_APPEND:
                    written.append(message_id)
                checkpoint.unlink(missing_ok=True)
        return ModelConcordLedgerResult(
            mode=request.mode,
            status="failed" if error or refused else "ok",
            listed=len(messages),
            recorded=tuple(written),
            missing=tuple(todo),
            refused=tuple(refused),
            error=error,
        )

    def _prepare(
        self,
        message: ModelConcordListedMessage,
        replies: dict[str, str | None],
        now: datetime,
    ) -> ModelConcordPendingRecord:
        # A text may hold half a character (a cut emoji), which no bus or file takes.
        content = message.content.encode("utf-8", "backslashreplace").decode()
        text, parts = withhold_logins(content)
        event = ModelConcordMessageRecorded(
            event_id=uuid5(NAMESPACE_URL, f"concord-message/{message.message_id}"),
            message_id=message.message_id,
            sender=message.sender,
            recipient=message.recipient,
            thread=_thread(message.message_id, replies),
            reply_to=message.reply_to,
            task_id=message.task_id,
            sent_at=message.sent_at,
            text=text,
            withheld_parts=parts,
        )
        return ModelConcordPendingRecord(
            event=event,
            request_id=uuid4(),
            requested_at=now,
            requesting_host=self._host,
        )

    async def _deliver(
        self, item: ModelConcordPendingRecord, checkpoint: Path
    ) -> EnumWorkLedgerAppendStatus:
        row = ledger_row(item.event, item.requested_at, item.request_id)
        if len(row) > _ROW_CHARS:
            return EnumWorkLedgerAppendStatus.REFUSED
        write_atomic(checkpoint, item.model_dump_json().encode("utf-8"))
        receipt = await self._ledger.append(
            ModelWorkLedgerAppendRequest(
                request_id=item.request_id,
                rows=row,
                requested_by_lane=ROW_LANE,
                requesting_host=item.requesting_host,
                requested_at=item.requested_at,
                append_if_absent_row_id=_row_id(item.event.message_id),
            )
        )
        if receipt.request_id != item.request_id:
            raise ConcordLedgerBusError("the ledger answered another request")
        # DUPLICATE means this exact request landed but we still owe its event.
        # ALREADY_PRESENT means another request owns the row and its publication.
        if receipt.status in _OWN_APPEND:
            await self._ledger.publish(item.event)
        elif receipt.status not in (
            EnumWorkLedgerAppendStatus.ALREADY_PRESENT,
            EnumWorkLedgerAppendStatus.REFUSED,
        ):
            raise ConcordLedgerBusError(f"the ledger answered {receipt.status.value}")
        return receipt.status


def _failed(request: ModelConcordLedgerRequest, error: str) -> ModelConcordLedgerResult:
    return ModelConcordLedgerResult(mode=request.mode, status="failed", error=error)


class BusConcordLedger:
    """``ProtocolConcordLedger`` over one open bus connection."""

    def __init__(
        self,
        *,
        bus: ProtocolLabRunBus,
        principal: str,
        topic: str,
        settings: ModelConcordLedgerSettings,
        query: BusQueryCaller,
    ) -> None:
        self._bus = bus
        self._topic = topic
        self._settings = settings
        self._query = query
        self._caller = WorkLedgerAppendCaller(bus, principal=principal)

    async def stop(self) -> None:
        await self._caller.stop()

    async def publish(self, event: ModelConcordMessageRecorded) -> None:
        envelope = ModelEventEnvelope[dict[str, object]](
            payload=event.model_dump(mode="json"),
            correlation_id=event.event_id,
            event_type=event_type_for(self._topic),
        )
        try:
            await self._bus.publish(
                self._topic,
                event.message_id.encode("utf-8"),
                envelope.model_dump_json().encode("utf-8"),
            )
        except Exception as exc:
            # Only the error's name: its text could quote the message.
            raise ConcordLedgerBusError(
                f"the bus did not take an event: {type(exc).__name__}"
            ) from None

    async def append(
        self, request: ModelWorkLedgerAppendRequest
    ) -> ModelWorkLedgerAppendReceipt:
        try:
            return await self._caller.append(
                request, timeout_s=self._settings.bus_timeout_seconds
            )
        except Exception as exc:
            raise ConcordLedgerBusError(
                f"the ledger did not answer an append: {type(exc).__name__}"
            ) from None

    async def recorded_rows(self, oldest_sent_at: datetime) -> tuple[str, ...]:
        """Every row of this node that can name a message sent at ``oldest_sent_at`` or later.

        The read starts at the node's own newest row and goes back a window at a time, no window longer
        than the query node answers. A row is written after its message was sent, so no window before the
        oldest listed message, less the skew of two hosts' clocks, holds one of them.
        """
        newest = await asyncio.to_thread(self._newest_row_at)
        if newest is None:
            return ()
        skew = timedelta(seconds=self._settings.ledger_clock_skew_seconds)
        floor = oldest_sent_at - skew
        window = timedelta(days=self._settings.ledger_window_days)
        until = newest + skew
        lines: list[str] = []
        pages = 0
        while until > floor:
            since = max(floor, until - window)
            cursor: str | None = None
            size = self._settings.query_page_size
            while True:
                if pages >= self._settings.query_max_pages:
                    raise ConcordLedgerUnreadableError(
                        "the ledger read has more pages than allowed"
                    )
                pages += 1
                result = await asyncio.to_thread(self._page, since, until, cursor, size)
                refusal = result.refusal
                too_large = refusal is not None and refusal.code == "answer_too_large"
                if too_large and size > 1:  # long messages: ask for fewer rows a page
                    size //= 2
                    continue
                _require_answer(result)
                lines.extend(result.lines)
                cursor = result.next_cursor
                if cursor is None:
                    if result.truncated:
                        raise ConcordLedgerUnreadableError("the ledger read was cut")
                    break
            until = since
        return tuple(lines)

    def _newest_row_at(self) -> datetime | None:
        """The stamp of this node's newest row, ``None`` when it has written none."""
        result = self._ask(
            query=EnumWorkLedgerQueryKind.LATEST_STATE,
            lanes=(ROW_LANE,),
            kinds=("STATUS",),
        )
        _require_answer(result)
        return max((entry.at for entry in result.latest), default=None)

    def _page(
        self, since: datetime, until: datetime, cursor: str | None, size: int
    ) -> ModelWorkLedgerQueryResult:
        # ``lane`` and not ``lanes``: the query node narrows its row count by ``lane`` alone.
        return self._ask(
            query=EnumWorkLedgerQueryKind.ROWS,
            since=since,
            until=until,
            lane=ROW_LANE,
            kinds=("STATUS",),
            page_size=size,
            cursor=cursor,
            lines_only=True,
        )

    def _ask(self, **fields: Any) -> ModelWorkLedgerQueryResult:
        correlation_id = uuid4()
        request = ModelWorkLedgerQueryRequest(correlation_id=correlation_id, **fields)
        try:
            terminal = self._query.ask(request, correlation_id)
            body = terminal.payload
            if "query" not in body:
                inner = body.get("result")
                body = inner if isinstance(inner, dict) else {}
            if terminal.failed:
                raise ConcordLedgerUnreadableError("the ledger query failed")
            return ModelWorkLedgerQueryResult.model_validate(body)
        except (ProjectionUnreadableError, ValidationError) as exc:
            raise ConcordLedgerUnreadableError(
                f"the ledger query gave no answer: {type(exc).__name__}"
            ) from None


def _require_answer(result: ModelWorkLedgerQueryResult) -> None:
    if result.status != "ok" or result.error or result.refusal is not None:
        raise ConcordLedgerUnreadableError(f"the ledger query answered {result.status}")


LedgerOpener = Callable[
    [ModelConcordLedgerSettings], AbstractAsyncContextManager[ProtocolConcordLedger]
]


def _contract() -> dict[str, Any]:
    text = (
        resources.files(f"omnimarket.nodes.{NODE}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return dict(yaml.safe_load(text))


def load_settings(
    overrides: dict[str, object] | None = None,
) -> ModelConcordLedgerSettings:
    """The contract's ``concord_ledger`` block with the request's keys laid over it."""
    values: dict[str, Any] = dict(_contract()["concord_ledger"])
    values.update(overrides or {})
    return ModelConcordLedgerSettings.model_validate(values)


@asynccontextmanager
async def open_bus_ledger(
    settings: ModelConcordLedgerSettings,
) -> AsyncIterator[ProtocolConcordLedger]:
    # Imported here: a pass with an injected ledger needs no bus client.
    from omnimarket.delegated_test_loop.lane_bus import bound_lane_principal
    from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus

    (topic,) = _contract()["event_bus"]["publish_topics"]
    async with open_lane_bus(
        bus="kafka",
        lane=settings.bus_lane,
        kafka_bootstrap=None,
        root=Path(settings.workspace_root) if settings.workspace_root else None,
    ) as bus:
        ledger = BusConcordLedger(
            bus=bus,
            principal=bound_lane_principal(),
            topic=topic,
            settings=settings,
            query=BusQueryCaller(settings.ledger_lane, settings.bus_timeout_seconds),
        )
        try:
            yield ledger
        finally:
            await ledger.stop()


class HandlerConcordLedger:
    """One pass: settings from the contract and the request, the Concord command and the ledger on the bus.

    ``record`` writes what is missing from the ledger, ``check`` only names it. A ``failed`` status makes the
    node command exit non-zero.
    """

    def __init__(self, *, ledger_opener: LedgerOpener = open_bus_ledger) -> None:
        self._open_ledger = ledger_opener

    async def handle(
        self, request: ModelConcordLedgerRequest
    ) -> ModelConcordLedgerResult:
        try:
            settings = load_settings(request.settings)
        except ValidationError as exc:
            result = _failed(request, f"unusable settings: {type(exc).__name__}")
        else:
            if request.mode is EnumConcordLedgerMode.RECORD_WHEN_DUE:
                try:
                    due = self._claim_start(request, settings)
                except OSError as exc:
                    result = _failed(
                        request,
                        f"Concord start mark unavailable: {type(exc).__name__}",
                    )
                else:
                    result = (
                        ModelConcordLedgerResult(
                            mode=request.mode, status="ok", not_due=True
                        )
                        if not due
                        else await self._open_and_run(request, settings)
                    )
            else:
                result = await self._open_and_run(request, settings)
        if result.error:
            logger.error("%s: %s", NODE, result.error)
        if request.mode is EnumConcordLedgerMode.CHECK:
            for message_id in result.missing:
                logger.error("missing %s", message_id)
        return result

    def _claim_start(
        self, request: ModelConcordLedgerRequest, settings: ModelConcordLedgerSettings
    ) -> bool:
        root = Path(settings.state_root) if settings.state_root else default_state_dir()
        scope = uuid5(
            NAMESPACE_URL,
            json.dumps(
                [
                    str(Path.cwd()),
                    settings.workspace_root,
                    settings.bus_lane,
                    settings.ledger_lane,
                ]
            ),
        )
        folder = root / NODE / "starts" / str(scope)
        outbox.outbox_dir(folder).mkdir(parents=True, exist_ok=True)
        with outbox.try_hold_drain_lock(folder) as held:
            if not held:
                return False
            mark = folder / "last_start"
            try:
                text = mark.read_text(encoding="utf-8")
            except FileNotFoundError:
                due = True
            else:
                try:
                    last = datetime.fromisoformat(text.strip())
                except ValueError:
                    due = True
                else:
                    due = (
                        last.tzinfo is None
                        or last > request.now
                        or request.now - last
                        >= timedelta(seconds=settings.check_min_age_seconds / 2)
                    )
            if not due:
                return False
            write_atomic(mark, request.now.isoformat().encode("utf-8"))
            return True

    async def _open_and_run(
        self,
        request: ModelConcordLedgerRequest,
        settings: ModelConcordLedgerSettings,
    ) -> ModelConcordLedgerResult:
        concord = ConcordListingCli(
            settings.concord_command,
            agent_id=settings.concord_agent_id,
            agent_kind=settings.concord_agent_kind,
            timeout=settings.command_timeout_seconds,
        )
        try:
            async with self._open_ledger(settings) as ledger:
                return await ConcordLedgerPass(
                    settings=settings,
                    concord=concord,
                    ledger=ledger,
                    host=socket.gethostname(),
                ).run(request)
        except (
            Exception
        ) as exc:  # no bus: nothing was read, so nothing is "none missing"
            return _failed(request, f"the bus was not reached: {type(exc).__name__}")


__all__ = [
    "ROW_LANE",
    "BusConcordLedger",
    "ConcordLedgerPass",
    "ConcordListingCli",
    "HandlerConcordLedger",
    "ledger_row",
    "load_settings",
    "open_bus_ledger",
    "recorded_message_cells",
    "withhold_logins",
]
