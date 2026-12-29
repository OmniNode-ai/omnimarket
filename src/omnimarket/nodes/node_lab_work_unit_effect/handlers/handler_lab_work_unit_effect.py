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

A request that names a byte count is always answered with facts. When the record
of the producer cannot carry that many, the count is lowered and ``detail`` names
it; when that record limit was never read, no output is sent and ``detail`` says
so.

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
import math
import os
import pwd
import socket
from importlib.resources import files
from pathlib import Path, PurePosixPath
from typing import Literal

import yaml
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.handlers.delegation_scenario_settings import (
    ProtocolSettingStore,
    SecretStoreSettingsReader,
)
from omnimarket.models.model_lab_work_held_unit import ModelLabWorkHeldUnit
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_output import (
    ModelLabWorkOutputCut,
    ModelLabWorkOutputCutRequest,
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
from omnimarket.nodes.node_lab_work_unit_effect.models.model_test_run_limits import (
    ModelTestRunLimits,
    ModelTestRunLimitsPolicy,
    ModelTestRunLimitsRequest,
    ModelTestRunRecord,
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


def _wire_size(receipt: ModelLabWorkUnitReceipt) -> int:
    """The bytes of the receipt serialized as the bus serializes it."""
    return len(json.dumps(receipt.model_dump(mode="json")).encode("utf-8"))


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
        settings_store: ProtocolSettingStore = _STORE_READER,
        records_root: Path | None = None,
    ) -> None:
        # The pool name comes from the serve command line (a deployment fact);
        # a bare construction falls back to this machine's short host name.
        self._host = host_name or socket.gethostname().split(".", 1)[0]
        self._runner = runner or LocalShellLabWorkExecutor()
        self._owners = allowed_owners
        self._executables = allowed_executables
        self._settings_store = settings_store
        #: Where this host keeps the end records of its whole test runs; None keeps none.
        self._records_root = records_root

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
        """The handler of a serve process: its runner holds the record limit of
        the producer that was really opened on ``bus``."""
        return cls(
            host_name,
            LocalShellLabWorkExecutor(work_root, ceiling=cls.producer_ceiling(bus)),
            allowed_owners=frozenset(allowed_owners),
            allowed_executables=frozenset(allowed_executables),
            records_root=work_root,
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

    @staticmethod
    def unit_environment(
        request: ModelLabWorkUnitRequest, uv_python_install_dir: str
    ) -> dict[str, str]:
        """Host-owned values applied after the command's environment assignments."""
        if not uv_python_install_dir.strip():
            raise ValueError("uv_python_install_dir must name a directory")
        # HOME can be temporary. Resolve the account's path, including any
        # shared uv directory reached through a symlink, before starting the unit.
        home = Path(pwd.getpwuid(os.getuid()).pw_dir)
        return {
            "UV_PYTHON_INSTALL_DIR": str((home / uv_python_install_dir).resolve()),
            "LAB_WORK_UNIT_ID": request.work_unit_id,
            "LAB_WORK_SHA": request.commit_sha,
            "LAB_WORK_REPO": request.repo,
            "LAB_WORK_LANE": request.lane,
        }

    async def handle(self, request: ModelLabWorkUnitRequest) -> ModelLabWorkUnitReceipt:
        refusal = self.refusal(request)
        if refusal is not None:
            return refusal
        if not self._is_test_run(request):
            return await asyncio.to_thread(self._runner.run, request, self._host)
        policy = HandlerLabWorkUnitEffect.limits_policy()
        folder = (
            None
            if self._records_root is None
            else self._records_root / policy.records_folder
        )
        limits = self.default_limits(
            ModelTestRunLimitsRequest(
                argv=request.argv,
                timeout_seconds=request.timeout_seconds,
                records=[] if folder is None else self._read_records(folder),
                policy=policy,
            )
        )
        asked = request.model_copy(
            update={"argv": limits.argv, "timeout_seconds": limits.timeout_seconds}
        )
        receipt = await self._run_test(asked)
        if folder is not None and limits.whole_run:
            self._write_record(folder, receipt, policy)
        if not limits.records_used:
            return receipt
        note = (
            f"default limits from {limits.records_used} end records: "
            f"timeout {limits.timeout_seconds}s, memory {limits.mem_bytes} bytes"
        )
        detail = "; ".join(part for part in (receipt.detail, note) if part)
        return receipt.model_copy(update={"detail": self.bounded_detail(detail)})

    async def _run_test(
        self, request: ModelLabWorkUnitRequest
    ) -> ModelLabWorkUnitReceipt:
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
    def limits_policy() -> ModelTestRunLimitsPolicy:
        """The floors, ceilings and rule the node contract declares (OMN-28713)."""
        contract = files("omnimarket.nodes.node_lab_work_unit_effect") / "contract.yaml"
        data = yaml.safe_load(contract.read_text(encoding="utf-8"))
        return ModelTestRunLimitsPolicy.model_validate(
            data["test_run"]["default_limits"]
        )

    @classmethod
    def default_limits(cls, request: ModelTestRunLimitsRequest) -> ModelTestRunLimits:
        """The time and memory a unit gets (OMN-28713): a whole test run's defaults
        come from the longest and largest of its host's newest end records, never
        below the declared default nor above its ceiling; a stated limit is kept."""
        policy = request.policy
        whole = cls.is_whole_run(request.argv, policy)
        used = list(request.records[-policy.records_used :]) if whole else []
        if len(used) < policy.records_min:
            used = []
        longest = max((r.duration_seconds for r in used), default=0.0)
        peak = max((r.mem_peak_bytes or 0 for r in used), default=0)
        share = (100 + policy.headroom_percent) / 100
        timeout = request.timeout_seconds
        if used and timeout == policy.timeout_seconds:
            minutes = math.ceil(longest * share / 60)
            timeout = min(policy.max_timeout_seconds, max(timeout, minutes * 60))
        gib = math.ceil(peak * share / 1024**3)
        mem = min(policy.max_mem_bytes, max(policy.mem_bytes, gib * 1024**3))
        # Only the guard's own words, before its "--", and only its default.
        argv = list(request.argv)
        guard = argv[: argv.index("--")] if "--" in argv else []
        for index, word in enumerate(guard[:-1]):
            if word == policy.guard_mem_flag and argv[index + 1] == str(
                policy.mem_bytes
            ):
                argv[index + 1] = str(mem)
        return ModelTestRunLimits(
            whole_run=whole,
            timeout_seconds=timeout,
            mem_bytes=mem,
            argv=argv,
            records_used=len(used),
        )

    @staticmethod
    def is_whole_run(argv: list[str], policy: ModelTestRunLimitsPolicy) -> bool:
        """pytest over whole folders of the test root, with nothing that narrows it."""
        names = [PurePosixPath(word).name for word in argv]
        if "pytest" not in names:
            return False
        rest = argv[names.index("pytest") + 1 :]
        root = policy.test_path_root
        paths = [w for w in rest if w == root or w.startswith(f"{root}/")]
        if not paths or any(p.endswith(".py") or "::" in p for p in paths):
            return False
        return not any(
            word.startswith(option)
            for word in rest
            for option in policy.narrowing_options
        )

    @classmethod
    def wait_seconds(cls, request: ModelLabWorkUnitRequest) -> int:
        """The longest the addressed host may run this unit: what its caller waits."""
        policy = cls.limits_policy()
        if request.timeout_seconds == policy.timeout_seconds and cls.is_whole_run(
            request.argv, policy
        ):
            return policy.max_timeout_seconds
        return request.timeout_seconds

    @classmethod
    def held_unit(
        cls, request: ModelLabWorkUnitRequest, now: float
    ) -> ModelLabWorkHeldUnit:
        """The unit a serve process holds, with the time its host may give it."""
        return ModelLabWorkHeldUnit(
            request.work_unit_id, now, float(cls.wait_seconds(request)), now
        )

    @staticmethod
    def mem_peak_from_log(text: str) -> int | None:
        """The memory peak on the lane guard's last end line."""
        for line in reversed(text.splitlines()):
            if line.startswith("LANE-GUARD-END "):
                try:
                    peak = json.loads(line.split(" ", 1)[1])["mem_peak_bytes"]
                except (ValueError, KeyError, TypeError):
                    return None
                return peak if isinstance(peak, int) else None
        return None

    @staticmethod
    def _by_age(folder: Path) -> list[Path]:
        """The record files, oldest first; one another unit just removed sorts first."""

        def age(path: Path) -> tuple[float, str]:
            try:
                return path.stat().st_mtime, path.name
            except OSError:
                return 0.0, path.name

        return sorted(folder.glob("*.json"), key=age)

    @classmethod
    def _read_records(cls, folder: Path) -> list[ModelTestRunRecord]:
        records = []
        for path in cls._by_age(folder):
            try:
                records.append(
                    ModelTestRunRecord.model_validate_json(path.read_bytes())
                )
            except (OSError, ValueError):
                continue
        return records

    @classmethod
    def _write_record(
        cls,
        folder: Path,
        receipt: ModelLabWorkUnitReceipt,
        policy: ModelTestRunLimitsPolicy,
    ) -> None:
        """One end record of a whole run that ran to its end or its time limit,
        and no more of them than are read. A failed write never fails the unit."""
        ran = (EnumLabWorkUnitStatus.COMPLETED, EnumLabWorkUnitStatus.TIMED_OUT)
        if receipt.status not in ran:
            return
        try:
            with Path(receipt.log_path).open("rb") as handle:
                size = handle.seek(0, 2)
                handle.seek(max(0, size - policy.log_tail_bytes))
                tail = handle.read().decode("utf-8", errors="replace")
            record = ModelTestRunRecord(
                duration_seconds=receipt.duration_seconds,
                mem_peak_bytes=cls.mem_peak_from_log(tail),
            )
            folder.mkdir(parents=True, exist_ok=True)
            held = folder / f".{receipt.work_unit_id}.tmp"
            held.write_text(record.model_dump_json(), encoding="utf-8")
            held.replace(folder / f"{receipt.work_unit_id}.json")
            for old in cls._by_age(folder)[: -policy.records_used]:
                old.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("test run end record not written: %s", type(exc).__name__)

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
        return self.not_started(refused, asked)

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
            return cls.not_started(request.receipt, asked)
        log_path = str(log) if log.exists() else ""
        if asked is None:
            return _rebuilt(request.receipt, log_path=log_path, output_tail=_tail(log))
        return cls._with_end(request.receipt, log, log_path, asked, request.ceiling)

    @classmethod
    def not_started(
        cls, receipt: ModelLabWorkUnitReceipt, requested_bytes: int | None
    ) -> ModelLabWorkUnitReceipt:
        """``receipt`` of a unit whose process never started: with facts that say
        so for a request that named a byte count."""
        if requested_bytes is None:
            return receipt
        return _rebuilt(
            receipt,
            output_facts=ModelLabWorkOutputFacts(
                execution=EnumLabWorkExecution.NOT_STARTED
            ),
        )

    @staticmethod
    def next_count(count: int, used: int, base: int, budget: int) -> int:
        """The source bytes to try after ``count`` of them made a record of
        ``used`` bytes, over ``budget``; ``base`` of those are not output."""
        room = budget - base
        if room <= 0:
            return 0
        return room * count // (used - base)

    @staticmethod
    def lowered_note(
        asked: int, given: int, ceiling: ModelProducerCeiling | None
    ) -> str:
        """What a receipt says when it gives less than the count that was named."""
        why = (
            "the producer's record limit could not be read"
            if ceiling is None
            else "the receipt must fit the producer's record limit"
        )
        return f"receipt_output_bytes {asked} lowered to {given}: {why}"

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
    def _with_end(
        cls,
        receipt: ModelLabWorkUnitReceipt,
        log: Path,
        log_path: str,
        asked: int,
        ceiling: ModelProducerCeiling | None,
    ) -> ModelLabWorkUnitReceipt:
        """A started unit's receipt with the end of its output and the counts. A
        log that cannot be read whole from the sized window gives no counts."""
        unread = _rebuilt(
            receipt,
            log_path=log_path,
            output_facts=ModelLabWorkOutputFacts(
                execution=EnumLabWorkExecution.STARTED
            ),
        )
        size = _size(log)
        if size is None:
            return unread
        wanted = min(asked, size)
        # One half of the record is for the receipt; the other half stays for the
        # envelope, the key and the headers. A source byte is never shorter on
        # the wire, so no more than the budget is ever read.
        budget: int | None = None
        count = 0
        if ceiling is not None:
            if ceiling.max_request_size is None:
                count = wanted
            else:
                budget = ceiling.max_request_size // 2
                count = min(wanted, budget)
        offset = size - count
        lead = min(_LEAD_BYTES, offset)
        try:
            with log.open("rb") as handle:
                handle.seek(offset - lead)
                window = handle.read(count + lead)
        except OSError:
            return unread
        if len(window) != count + lead:  # shrunk after sizing: claim nothing
            return unread

        def answer(given: int) -> ModelLabWorkUnitReceipt:
            before = min(_LEAD_BYTES, size - given)
            cut = cls.cut(
                ModelLabWorkOutputCutRequest(
                    window=window[len(window) - given - before :],
                    lead=before,
                    source_size=size,
                )
            )
            detail = receipt.detail
            if given < wanted:
                note = cls.lowered_note(asked, given, ceiling)
                detail = cls.bounded_detail(
                    "; ".join(part for part in (note, detail) if part)
                )
            return _rebuilt(
                receipt,
                log_path=log_path,
                detail=detail,
                output_tail=cut.output,
                output_facts=ModelLabWorkOutputFacts(
                    execution=EnumLabWorkExecution.STARTED,
                    source_bytes=size,
                    sent_source_bytes=cut.sent_source_bytes,
                    omitted_source_bytes=cut.omitted_source_bytes,
                    representation=cut.representation,
                ),
            )

        built = answer(count)
        if budget is None or count == 0 or _wire_size(built) <= budget:
            return built
        base = _wire_size(answer(0))
        while count and _wire_size(built) > budget:
            count = cls.next_count(count, _wire_size(built), base, budget)
            built = answer(count)
        return built


__all__ = [
    "DEFAULT_ALLOWED_EXECUTABLES",
    "DEFAULT_ALLOWED_OWNERS",
    "HandlerLabWorkUnitEffect",
]
