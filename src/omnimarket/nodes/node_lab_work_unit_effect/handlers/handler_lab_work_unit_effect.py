# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerLabWorkUnitEffect -- one heavy command at one pushed commit, on the
pool host this process runs on (OMN-20105).

Canonical def-B handler: ``handle(request: ModelLabWorkUnitRequest) ->
ModelLabWorkUnitReceipt``. No ``Plugin*`` base, no envelope type.

THE OUTPUT OF A RECEIPT (OMN-28657). This handler owns the one place a log is
read for a receipt and the one place a receipt gets its ``output_facts``: after
a run (the runner calls ``build_output``), on a refusal, and for a unit that was
never answered (``unanswered``). A request that names no byte count gets the
message it always got.

TRUST BOUNDARY. Anyone who can publish to the command topic can ask a pool
host to run a command, so before anything is fetched the handler refuses, with
a typed ``refused`` receipt:

* a unit addressed to another host (the serve process filters these out before
  the handler, so this is the second line, not the first);
* a repository owner outside ``allowed_owners``;
* an executable outside ``allowed_executables`` (the first argv word, by base
  name). The default set covers tests, builds, lint and lab-model code drafts
  (crush, claude). A leading ``env NAME=value ...`` is parsed into the unit's
  environment and the first word after it is the one checked; ``env`` itself is
  never allowed to run anything else. There is no Codex (operator ruling 2026-09-29). It holds
  no shell, but ``python`` and ``uv run`` execute whatever the repository at
  that sha holds, so the allowlist bounds the tool, not the code. The real
  boundary is who can publish to the command topic: the broker, and the owner
  check above (only code from the allowed GitHub owners is fetched).
"""

from __future__ import annotations

import asyncio
import json
import logging
import socket
from pathlib import Path, PurePosixPath
from typing import Literal

from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.event_bus.models.config.model_kafka_event_bus_config import (
    ModelKafkaEventBusConfig,
)

from omnimarket.handlers.delegation_scenario_settings import (
    ProtocolSettingStore,
    SecretStoreSettingsReader,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_output import (
    ModelLabWorkOutputCut,
    ModelLabWorkOutputCutRequest,
    ModelLabWorkOutputForm,
    ModelLabWorkOutputFormRequest,
    ModelLabWorkReceiptOutputRequest,
    ModelProducerCeiling,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    MAX_TAIL_CHARS,
    EnumLabWorkExecution,
    EnumLabWorkUnitStatus,
    ModelLabWorkOutputFacts,
    ModelLabWorkUnitReceipt,
    ModelLabWorkUnitRequest,
    split_env_prefix,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_shell_work_runner import (
    LocalShellLabWorkExecutor,
    ProtocolLabWorkRunner,
    load_test_run_config,
)

logger = logging.getLogger(__name__)

_SHORTENED = " [shortened]"
#: The bytes of one character that may stand before the slice: a UTF-8 character
#: is at most four bytes, so at most three of them precede a cut inside it.
_LEAD_BYTES = len("\U0010ffff".encode("utf-8")) - 1


def _tail(path: Path) -> str:
    """Today's message: the last ``MAX_TAIL_CHARS`` characters of the log. The
    read names its length, so a log that grows after sizing loads no more."""
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            handle.seek(max(0, size - MAX_TAIL_CHARS * 2))
            text = handle.read(MAX_TAIL_CHARS * 2).decode("utf-8", errors="replace")
    except OSError:
        return ""
    return text[-MAX_TAIL_CHARS:]


def _size(path: Path) -> int | None:
    try:
        return path.stat().st_size
    except OSError:
        return None


def _rebuilt(
    receipt: ModelLabWorkUnitReceipt, **changes: object
) -> ModelLabWorkUnitReceipt:
    """``receipt`` with ``changes``, validated again (``model_copy`` would not)."""
    return ModelLabWorkUnitReceipt.model_validate({**dict(receipt), **changes})


DEFAULT_ALLOWED_OWNERS: frozenset[str] = frozenset({"OmniNode-ai"})
DEFAULT_ALLOWED_EXECUTABLES: frozenset[str] = frozenset(
    {
        "uv",
        "uvx",
        "pytest",
        "python",
        "python3",
        "ruff",
        "mypy",
        "pre-commit",
        "npm",
        "npx",
        "pnpm",
        "make",
        "cargo",
        "crush",
        "claude",
        "onex",
    }
)

#: Construction reads nothing; a read logs in through the host's own store identity.
_STORE_READER = SecretStoreSettingsReader()


class HandlerLabWorkUnitEffect:
    """EFFECT handler: run one lab work unit addressed to this host."""

    def __init__(
        self,
        host_name: str | None = None,
        runner: ProtocolLabWorkRunner | None = None,
        *,
        allowed_owners: frozenset[str] = DEFAULT_ALLOWED_OWNERS,
        allowed_executables: frozenset[str] = DEFAULT_ALLOWED_EXECUTABLES,
        ceiling: ModelProducerCeiling | None = None,
        settings_store: ProtocolSettingStore = _STORE_READER,
    ) -> None:
        self._ceiling = ceiling
        # The pool name comes from the serve command line (a deployment fact);
        # a bare construction falls back to this machine's short host name.
        self._host = host_name or socket.gethostname().split(".", 1)[0]
        self._runner = runner or LocalShellLabWorkExecutor()
        self._owners = allowed_owners
        self._executables = allowed_executables
        self._settings_store = settings_store

    @classmethod
    def serving(
        cls,
        bus: object,
        host_name: str,
        work_root: Path | None,
        *,
        allowed_owners: tuple[str, ...],
        allowed_executables: tuple[str, ...],
    ) -> HandlerLabWorkUnitEffect:
        """The handler of a serve process: its runner and its refusals share
        the ceiling of the producer that was really opened on ``bus``."""
        ceiling = cls.producer_ceiling(bus)
        return cls(
            host_name,
            LocalShellLabWorkExecutor(work_root, ceiling=ceiling),
            allowed_owners=frozenset(allowed_owners),
            allowed_executables=frozenset(allowed_executables),
            ceiling=ceiling,
        )

    @staticmethod
    def producer_ceiling(bus: object) -> ModelProducerCeiling | None:
        """The opened bus's own record limit; in memory has none; None: unread."""
        if isinstance(bus, EventBusInmemory):
            return ModelProducerCeiling(max_request_size=None)
        size = getattr(getattr(bus, "config", None), "max_request_size", None)
        if not isinstance(size, int):
            return None
        return ModelProducerCeiling(max_request_size=size)

    @property
    def handler_type(self) -> Literal["NODE_HANDLER"]:
        return "NODE_HANDLER"

    @property
    def handler_category(self) -> Literal["EFFECT"]:
        return "EFFECT"

    @property
    def host_name(self) -> str:
        return self._host

    async def handle(self, request: ModelLabWorkUnitRequest) -> ModelLabWorkUnitReceipt:
        refusal = self.refusal(request)
        if refusal is not None:
            return refusal
        if not self._is_test_run(request):
            return await asyncio.to_thread(self._runner.run, request, self._host)
        budget = await self._stored_budget()
        if budget is None:
            receipt = await asyncio.to_thread(self._runner.run, request, self._host)
            detail = "; ".join(
                part
                for part in (receipt.detail, "file-entry budget not stored")
                if part
            )
            return receipt.model_copy(update={"detail": detail})
        return await asyncio.to_thread(
            self._runner.run, request, self._host, file_entry_budget=budget
        )

    @staticmethod
    def _is_test_run(request: ModelLabWorkUnitRequest) -> bool:
        return request.kind == "test" or any(
            PurePosixPath(word).name == "pytest" for word in request.argv
        )

    async def _stored_budget(self) -> int | None:
        try:
            setting = load_test_run_config().file_entry_budget_setting
            secret = await self._settings_store.read(setting.folder, setting.key)
        except Exception as exc:
            logger.warning("file-entry budget not read: %s", type(exc).__name__)
            return None
        if secret is None:
            return None
        try:
            value = int(secret.get_secret_value().strip())
        except ValueError:
            return None
        return value if value > 0 else None

    def refusal(
        self, request: ModelLabWorkUnitRequest
    ) -> ModelLabWorkUnitReceipt | None:
        reason = ""
        owner = request.repo.split("/", 1)[0]
        # ``env NAME=value ... <command>`` runs <command> with the assignments in
        # its environment: the allowlist judges <command>, never ``env`` itself.
        _, command = split_env_prefix(request.argv)
        exe = PurePosixPath(command[0]).name if command else ""
        if request.target_host != self._host:
            reason = (
                f"addressed to {request.target_host!r}, this host is {self._host!r}"
            )
        elif owner not in self._owners:
            reason = (
                f"repository owner {owner!r} is not one this host runs "
                f"(allowed: {sorted(self._owners)})"
            )
        elif not command:
            reason = "env names no command to run after its assignments"
        elif exe not in self._executables:
            reason = (
                f"executable {exe!r} is not one this host runs "
                f"(allowed: {sorted(self._executables)})"
            )
        if not reason:
            return None
        logger.warning("lab work unit %s refused: %s", request.work_unit_id, reason)
        detail = f"{reason}; nothing was fetched or run"
        asked = request.receipt_output_bytes
        if asked is not None:
            # A refusal is answered as one, never as a failure to build it.
            detail = self.bounded_detail(detail)
        refused = ModelLabWorkUnitReceipt(
            work_unit_id=request.work_unit_id,
            target_host=request.target_host,
            host=self._host,
            repo=request.repo,
            commit_sha=request.commit_sha,
            lane=request.lane,
            kind=request.kind,
            status=EnumLabWorkUnitStatus.REFUSED,
            detail=detail,
        )
        return self.not_started(
            refused, asked, request.code_draft is not None, self._ceiling
        )

    @staticmethod
    def choose_form(
        request: ModelLabWorkOutputFormRequest,
    ) -> ModelLabWorkOutputForm:
        """Today's message or the new form, from the facts alone."""
        # Reason 1: the ceiling must be large enough for the declared default.
        # Reason 2: the slice (min of requested and log size, plus 3 bytes for a
        # possible preceding character) must fit in half the ceiling, leaving the
        # other half for envelope, key and headers.
        if request.requested_bytes is None:
            return ModelLabWorkOutputForm(new_form=False)
        if request.code_draft:
            return ModelLabWorkOutputForm(new_form=False)
        if request.ceiling is None:
            return ModelLabWorkOutputForm(new_form=False)
        if request.ceiling.max_request_size is None:
            return ModelLabWorkOutputForm(new_form=True)
        if request.ceiling.max_request_size < request.declared_default:
            return ModelLabWorkOutputForm(new_form=False)
        if request.log_size is not None:
            slice_bytes = min(request.requested_bytes, request.log_size) + 3
            if slice_bytes * 2 > request.ceiling.max_request_size:
                return ModelLabWorkOutputForm(new_form=False)
        return ModelLabWorkOutputForm(new_form=True)

    @staticmethod
    def cut(request: ModelLabWorkOutputCutRequest) -> ModelLabWorkOutputCut:
        """The slice of a log window that is sent, and its counts."""
        window = request.window
        lead = request.lead
        source_size = request.source_size

        start = lead

        # Only move forward if start falls inside a valid UTF-8 character
        # that begins before start.
        if start > 0:
            for i in range(start - 1, max(start - 4, -1), -1):
                byte = window[i]
                if byte < 0x80:
                    break
                if byte >= 0xC0:
                    if byte >= 0xF0:
                        char_len = 4
                    elif byte >= 0xE0:
                        char_len = 3
                    else:
                        char_len = 2
                    char_end = i + char_len
                    # Only a complete, strictly decodable character moves the
                    # start: a lone or cut-off lead byte stays and is escaped.
                    whole = window[i:char_end].decode("utf-8", errors="ignore")
                    if char_end > start and len(whole.encode("utf-8")) == char_len:
                        start = char_end
                    break

        slice_bytes = window[start:]
        sent_source_bytes = len(window) - start
        omitted_source_bytes = source_size - sent_source_bytes

        try:
            output = slice_bytes.decode("utf-8")
            representation = "utf-8"
        except UnicodeDecodeError:
            output = slice_bytes.decode("utf-8", errors="backslashreplace")
            representation = "utf-8+escaped"

        return ModelLabWorkOutputCut(
            output=output,
            sent_source_bytes=sent_source_bytes,
            omitted_source_bytes=omitted_source_bytes,
            representation=representation,
        )

    @classmethod
    def build_output(
        cls, request: ModelLabWorkReceiptOutputRequest
    ) -> ModelLabWorkUnitReceipt:
        """The receipt of a unit the runner ran or could not run, with the
        output its request is answered with."""
        log, asked = request.log, request.requested_bytes
        if asked is not None and not request.started:
            # No log of this unit exists yet: one at this path is an earlier run's.
            return cls.not_started(
                request.receipt, asked, request.code_draft, request.ceiling
            )
        log_path = str(log) if log.exists() else ""
        if asked is not None:
            size = _size(log)
            if cls._new_form(asked, size, request.code_draft, request.ceiling):
                new = cls._with_slice(request.receipt, log, log_path, size, asked)
                if cls._fits(new, request.ceiling):
                    return new
        return _rebuilt(request.receipt, log_path=log_path, output_tail=_tail(log))

    @classmethod
    def not_started(
        cls,
        receipt: ModelLabWorkUnitReceipt,
        requested_bytes: int | None,
        code_draft: bool,
        ceiling: ModelProducerCeiling | None,
    ) -> ModelLabWorkUnitReceipt:
        """``receipt`` of a unit whose process never started: facts when the new
        form is allowed, otherwise the receipt as it is."""
        if not cls._new_form(requested_bytes, None, code_draft, ceiling):
            return receipt
        new = _rebuilt(
            receipt,
            output_facts=ModelLabWorkOutputFacts(
                execution=EnumLabWorkExecution.NOT_STARTED
            ),
        )
        return new if cls._fits(new, ceiling) else receipt

    @staticmethod
    def bounded_detail(detail: str) -> str:
        """``detail`` cut to the receipt's own length for that field, saying so."""
        limit: int = next(
            item.max_length
            for item in ModelLabWorkUnitReceipt.model_fields["detail"].metadata
            if hasattr(item, "max_length")
        )
        if len(detail) <= limit:
            return detail
        return detail[: limit - len(_SHORTENED)] + _SHORTENED

    @classmethod
    def unanswered(
        cls, request: ModelLabWorkUnitRequest, detail: str
    ) -> ModelLabWorkUnitReceipt:
        """The receipt a caller builds when no receipt of the unit can be read:
        whether its process started is unknown."""
        facts = None
        if request.receipt_output_bytes is not None:
            facts = ModelLabWorkOutputFacts(execution=EnumLabWorkExecution.UNKNOWN)
        return ModelLabWorkUnitReceipt(
            work_unit_id=request.work_unit_id,
            target_host=request.target_host,
            host="",
            repo=request.repo,
            commit_sha=request.commit_sha,
            lane=request.lane,
            kind=request.kind,
            status=EnumLabWorkUnitStatus.INFRA_ERROR,
            detail=detail[:2000],
            output_facts=facts,
        )

    @classmethod
    def _new_form(
        cls,
        requested_bytes: int | None,
        log_size: int | None,
        code_draft: bool,
        ceiling: ModelProducerCeiling | None,
    ) -> bool:
        return cls.choose_form(
            ModelLabWorkOutputFormRequest(
                requested_bytes=requested_bytes,
                log_size=log_size,
                ceiling=ceiling,
                # The library's declared default, which no environment value
                # lowers: below it no record size has been measured.
                declared_default=ModelKafkaEventBusConfig.model_fields[
                    "max_request_size"
                ].default,
                code_draft=code_draft,
            )
        ).new_form

    @classmethod
    def _with_slice(
        cls,
        receipt: ModelLabWorkUnitReceipt,
        log: Path,
        log_path: str,
        size: int | None,
        asked: int,
    ) -> ModelLabWorkUnitReceipt:
        """The new form of a started unit. A log that cannot be read whole from
        the sized window gives no counts and no output."""
        unread = _rebuilt(
            receipt,
            log_path=log_path,
            output_facts=ModelLabWorkOutputFacts(
                execution=EnumLabWorkExecution.STARTED
            ),
        )
        if size is None:
            return unread
        offset = size - min(asked, size)
        lead = min(_LEAD_BYTES, offset)
        length = size - offset + lead
        try:
            with log.open("rb") as handle:
                handle.seek(offset - lead)
                window = handle.read(length)
        except OSError:
            return unread
        if len(window) != length:  # shrunk after sizing: claim nothing
            return unread
        cut = cls.cut(
            ModelLabWorkOutputCutRequest(window=window, lead=lead, source_size=size)
        )
        return _rebuilt(
            receipt,
            log_path=log_path,
            output_tail=cut.output,
            output_facts=ModelLabWorkOutputFacts(
                execution=EnumLabWorkExecution.STARTED,
                source_bytes=size,
                sent_source_bytes=cut.sent_source_bytes,
                omitted_source_bytes=cut.omitted_source_bytes,
                representation=cut.representation,
            ),
        )

    @staticmethod
    def _fits(
        receipt: ModelLabWorkUnitReceipt, ceiling: ModelProducerCeiling | None
    ) -> bool:
        """The finished receipt, serialized as the bus serializes it, takes at
        most one half of the producer's record; the other half stays for the
        envelope, the key and the headers."""
        if ceiling is None or ceiling.max_request_size is None:
            return ceiling is not None
        size = len(json.dumps(receipt.model_dump(mode="json")).encode("utf-8"))
        return size * 2 <= ceiling.max_request_size


__all__ = [
    "DEFAULT_ALLOWED_EXECUTABLES",
    "DEFAULT_ALLOWED_OWNERS",
    "HandlerLabWorkUnitEffect",
]
