# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A pool host takes one unit id once, and answers every later command (OMN-28560).

:class:`FileUnitClaims` keeps one file per unit id. The claim is written and flushed,
file and folder, before the caller may publish the taken event or run anything. A lab
host opens no database, so the folder is the store. The claimer holds an ``flock`` for
as long as it runs; a claimed unit whose lock is free lost its process, and is
recorded as ``outcome_unknown`` and never run again.

:class:`HandlerUnitClaim` is the node's ``claim_unit`` operation over that store.
:class:`UnitOnce` is what the serve process calls for one command:

* ``new``: taken, run, the result stored, then published.
* ``same``, finished: the stored result, to whoever sent this command.
* ``same``, not finished, the claiming command again: nothing on a result topic, so the
  first caller's wait ends only with the real result.
* ``same``, not finished, another command id: a ``pending`` answer on the taken topic.
* ``different``: an ``other_request`` answer on the taken topic.
* ``unknown``: nothing runs and nothing is published.
* a result that cannot be stored: ``outcome_unknown`` on the taken topic, no result.

No answer goes to a result topic, where it would end a caller's wait or a placed
unit's row.
"""

from __future__ import annotations

import asyncio
import fcntl
import json
import logging
import os
import tempfile
import time
import traceback
import uuid
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path, PurePosixPath

from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from pydantic import ValidationError

from omnimarket.delegated_test_loop.lab_run_bus import (
    ProtocolLabRunBus,
    event_type_for,
)
from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)

from ..models.model_lab_work_bus import ModelLabWorkCommandFailure, ModelLabWorkTopics
from ..models.model_lab_work_unit import (
    ModelLabCodeDraft,
    ModelLabWorkUnitReceipt,
    ModelLabWorkUnitRequest,
    ModelLabWorkUnitTaken,
    ModelSeedFile,
    UnitAnswer,
    request_digest,
)
from ..models.model_unit_claim import (
    ModelLabWorkClaimRetention,
    ModelLabWorkResultIdentity,
    ModelUnitClaim,
    ModelUnitClaimRequest,
    ModelUnitClaimVerdict,
    UnitOutcome,
)
from ..protocols.protocol_unit_claims import ProtocolUnitClaims

logger = logging.getLogger(__name__)

#: The settings record naming how long a finished claim is kept.
CLAIM_RETENTION_RECORD = "lab_work_claim_retention"

#: The settings record that says whether a receipt or failure names its request.
RESULT_IDENTITY_RECORD = "lab_work_result_identity"

#: A receipt's ``detail`` is this program's text and can quote the request or an
#: environment value, so a claim keeps this named reason in its place.
_DETAIL_NOT_KEPT = "detail not kept on disk: it can quote the request"
#: An exception or receipt text can quote the request in any form, cut or escaped,
#: so for a request that sets environment values none of that text is written.
_WITHHELD = "withheld: the request sets environment values"
#: The names a validation fault may be located by; any other key came with the input.
_REQUEST_FIELDS = frozenset(
    {
        *ModelLabWorkUnitRequest.model_fields,
        *ModelLabCodeDraft.model_fields,
        *ModelSeedFile.model_fields,
    }
)


def _sets_environment(request: ModelLabWorkUnitRequest) -> bool:
    """``env`` with any assignment, also one the host does not read as such."""
    first, *rest = request.argv
    return PurePosixPath(first).name == "env" and any("=" in word for word in rest)


def validation_refusal(error: ValidationError) -> str:
    """Which field is wrong and by which error code, never what it held."""
    faults = []
    for fault in error.errors(include_input=False, include_url=False):
        where = ".".join(
            str(part) if isinstance(part, int) or part in _REQUEST_FIELDS else "<other>"
            for part in fault["loc"]
        )
        faults.append(f"{where or 'request'} ({fault['type']})")
    return f"not a lab work unit: {', '.join(faults)}"


class FileUnitClaims:
    """One claim file per unit id, safe between processes and across restarts."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._locks: dict[str, int] = {}

    def claim(
        self, work_unit_id: str, digest: str, command_id: str
    ) -> ModelUnitClaimVerdict:
        try:
            with self._mutex():
                return self._claim_locked(work_unit_id, digest, command_id)
        except (OSError, ValueError):
            logger.exception("claim of unit %s cannot be read or written", work_unit_id)
            return ModelUnitClaimVerdict(answer="unknown")

    def _claim_locked(
        self, work_unit_id: str, digest: str, command_id: str
    ) -> ModelUnitClaimVerdict:
        record = self._read(work_unit_id)
        if record is not None:
            if record.digest != digest:
                return ModelUnitClaimVerdict(answer="different", record=record)
            return ModelUnitClaimVerdict(answer="same", record=self._settle(record))
        record = ModelUnitClaim(
            work_unit_id=work_unit_id,
            digest=digest,
            command_id=command_id,
            state="claimed",
        )
        lock = self._try_lock(work_unit_id)
        if lock is None:
            return ModelUnitClaimVerdict(answer="unknown")
        try:
            self._write(record)
        except OSError:
            os.close(lock)
            raise
        self._locks[work_unit_id] = lock
        return ModelUnitClaimVerdict(answer="new", record=record)

    def _settle(self, record: ModelUnitClaim) -> ModelUnitClaim:
        """A claimed record nobody holds is outcome unknown, stored if it can be."""
        if record.state != "claimed":
            return record
        lock = self._try_lock(record.work_unit_id)
        if lock is None:
            return record
        try:
            settled = record.model_copy(update={"state": "outcome_unknown"})
            try:
                self._write(settled)
            except OSError:
                # The free lock says it all the same: the answer does not wait on disk.
                logger.exception("unit %s: unknown not stored", record.work_unit_id)
        finally:
            os.close(lock)
        return settled

    def finish(
        self, work_unit_id: str, outcome: UnitOutcome, result: dict[str, object]
    ) -> None:
        """Store the result of a claimed or outcome-unknown unit; a done one stays."""
        try:
            with self._mutex():
                record = self._read(work_unit_id)
                if record is not None and record.state != "done":
                    done = {"state": "done", "outcome": outcome, "result": result}
                    try:
                        self._write(record.model_copy(update=done))
                    except OSError:
                        # The file may already read done: a restart must not say so.
                        unknown = {"state": "outcome_unknown"}
                        with suppress(OSError):
                            self._write(record.model_copy(update=unknown))
                        raise
        finally:
            lock = self._locks.pop(work_unit_id, None)
            if lock is not None:
                os.close(lock)

    def holds_command(self, command_id: str) -> bool:
        """Whether a claim was made by this command; a claim that cannot be read may be."""
        try:
            for path in self._root.glob("*.json"):
                record = self._read(path.stem)
                if record is not None and record.command_id == command_id:
                    return True
        except (OSError, ValueError):
            logger.exception("claim folder %s cannot be read", self._root)
            return True
        return False

    def mark_abandoned(self) -> list[ModelUnitClaim]:
        abandoned: list[ModelUnitClaim] = []
        try:
            with self._mutex():
                for path in sorted(self._root.glob("*.json")):
                    with suppress(OSError, ValueError):
                        record = self._read(path.stem)
                        if record is None or record.state != "claimed":
                            continue
                        settled = self._settle(record)
                        if settled.state == "outcome_unknown":
                            abandoned.append(settled)
        except OSError:
            logger.exception("claim folder %s cannot be read", self._root)
        return abandoned

    def purge(self, older_than_seconds: int) -> int:
        """Remove finished claims older than the stored retention."""
        removed = 0
        with self._mutex():
            for path in self._root.glob("*.json"):
                with suppress(OSError, ValueError):
                    record = self._read(path.stem)
                    age = time.time() - path.stat().st_mtime
                    if record and record.state == "done" and age > older_than_seconds:
                        path.unlink()
                        path.with_suffix(".lock").unlink(missing_ok=True)
                        removed += 1
        return removed

    @contextmanager
    def _mutex(self) -> Iterator[None]:
        self._make_root()
        descriptor = os.open(self._root / ".mutex", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            yield
        finally:
            os.close(descriptor)

    def _make_root(self) -> None:
        missing: list[Path] = []
        here = self._root
        while not here.exists():
            missing.append(here)
            here = here.parent
        for folder in reversed(missing):
            folder.mkdir(mode=0o700, exist_ok=True)
            _flush_folder(folder.parent)

    def _try_lock(self, work_unit_id: str) -> int | None:
        path = self._root / f"{work_unit_id}.lock"
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(descriptor)
            return None
        return descriptor

    def _read(self, work_unit_id: str) -> ModelUnitClaim | None:
        try:
            text = (self._root / f"{work_unit_id}.json").read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        return ModelUnitClaim.model_validate_json(text)

    def _write(self, record: ModelUnitClaim) -> None:
        temporary = self._root / f".{record.work_unit_id}.{uuid.uuid4().hex}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        with os.fdopen(
            os.open(temporary, flags, 0o600), "w", encoding="utf-8"
        ) as handle:
            handle.write(record.model_dump_json())
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(self._root / f"{record.work_unit_id}.json")
        _flush_folder(self._root)


def _flush_folder(folder: Path) -> None:
    descriptor = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


class HandlerUnitClaim:
    """EFFECT: claim one unit id for one request digest.

    A ``new`` claim is held by this instance until its store records the result.
    """

    def __init__(self) -> None:
        self._stores: dict[str, FileUnitClaims] = {}

    def handle(self, request: ModelUnitClaimRequest) -> ModelUnitClaimVerdict:
        store = self._stores.get(request.claim_root)
        if store is None:
            store = FileUnitClaims(Path(request.claim_root))
            self._stores[request.claim_root] = store
        return store.claim(request.work_unit_id, request.digest, request.command_id)


class UnitOnce:
    """One command of the serve process, run at most once per unit id."""

    def __init__(
        self,
        claims: ProtocolUnitClaims,
        bus: ProtocolLabRunBus,
        topics: ModelLabWorkTopics,
        host: str,
    ) -> None:
        self._claims = claims
        self._running: set[str] = set()
        self._bus = bus
        self._topics = topics
        self._host = host

    async def bound_to_a_claim(self, command_id: uuid.UUID | None) -> bool:
        """Whether a caller of this command id waits for a unit that was taken."""
        if command_id is None:
            return False
        if str(command_id) in self._running:
            return True
        return await asyncio.to_thread(self._claims.holds_command, str(command_id))

    async def recover(self, retention_seconds: int | None) -> None:
        """At start: say which units lost their process, and drop old finished claims."""
        for record in await asyncio.to_thread(self._claims.mark_abandoned):
            await self._answer(
                record.work_unit_id,
                "outcome_unknown",
                "claimed, no result: not run again",
                None,
                None,
                digest=record.digest,
            )
        if retention_seconds is not None:
            await asyncio.to_thread(self._claims.purge, retention_seconds)

    async def run(
        self,
        request: ModelLabWorkUnitRequest,
        command_id: uuid.UUID | None,
        correlation_id: uuid.UUID | None,
        execute: Callable[
            [ModelLabWorkUnitRequest], Awaitable[ModelLabWorkUnitReceipt]
        ],
    ) -> None:
        unit = request.work_unit_id
        digest = request_digest(request)
        # Before the first await: an unreadable copy read meanwhile sees it.
        self._running.add(str(command_id))
        try:
            await self._take(unit, digest, request, command_id, correlation_id, execute)
        finally:
            self._running.discard(str(command_id))

    async def _take(
        self,
        unit: str,
        digest: str,
        request: ModelLabWorkUnitRequest,
        command_id: uuid.UUID | None,
        correlation_id: uuid.UUID | None,
        execute: Callable[
            [ModelLabWorkUnitRequest], Awaitable[ModelLabWorkUnitReceipt]
        ],
    ) -> None:
        verdict = await asyncio.to_thread(
            self._claims.claim, unit, digest, str(command_id)
        )
        record = verdict.record
        if verdict.answer == "unknown" or record is None:
            logger.error("unit %s: claim unknown, nothing run", unit)
            return
        if verdict.answer == "new":
            await self._run_once(request, command_id, correlation_id, execute)
            return
        again = record.command_id == str(command_id)
        if verdict.answer == "different":
            # One digest is kept, so the digest is the field that can be named.
            logger.warning(
                "unit %s: another request for a claimed id (request_digest differs), "
                "refused",
                unit,
            )
            if not again:
                await self._answer(
                    unit,
                    "other_request",
                    f"unit {unit} was already taken with another request "
                    "(request_digest differs): refused",
                    command_id,
                    correlation_id,
                    digest=digest,
                )
            return
        if record.state == "done" and record.result is not None:
            await self._publish_result(
                unit,
                record.outcome,
                record.result,
                command_id,
                correlation_id,
                digest=record.digest,
            )
            return
        unknown = record.state == "outcome_unknown"
        if again and not unknown:
            return
        await self._answer(
            unit,
            "outcome_unknown" if again else "pending",
            "outcome unknown, not run again" if unknown else "the unit is running",
            command_id,
            correlation_id,
            digest=digest,
        )

    async def _run_once(
        self,
        request: ModelLabWorkUnitRequest,
        command_id: uuid.UUID | None,
        correlation_id: uuid.UUID | None,
        execute: Callable[
            [ModelLabWorkUnitRequest], Awaitable[ModelLabWorkUnitReceipt]
        ],
    ) -> None:
        started = time.monotonic()
        outcome: UnitOutcome = "success"
        digest = request_digest(request)
        stored: dict[str, object] | None = None
        try:
            await self._answer(
                request.work_unit_id,
                "",
                "",
                command_id,
                correlation_id,
                lane=request.lane,
                digest=digest,
            )
            receipt = await execute(request)
            detail = receipt.detail
            if detail and _sets_environment(request):
                detail = f"detail {_WITHHELD}"
            result = receipt.model_copy(
                update={"lane": request.lane, "kind": request.kind, "detail": detail}
            ).model_dump(mode="json")
            if receipt.detail:
                stored = {**result, "detail": _DETAIL_NOT_KEPT}
        except Exception as exc:
            text = _WITHHELD if _sets_environment(request) else str(exc)
            said = f"{type(exc).__name__}: {text}"
            # The traceback's last line repeats the exception text: frames only.
            frames = "".join(traceback.format_tb(exc.__traceback__))
            logger.error("lab-work handler raised %s\n%s", said, frames)
            outcome = "failure"
            result = self.failure(
                request.work_unit_id,
                said,
                correlation_id,
                request=request,
                duration_seconds=time.monotonic() - started,
            )
            # An exception text can quote the request: only its type is kept on disk.
            stored = {**result, "error_message": type(exc).__name__}
        try:
            await asyncio.to_thread(
                self._claims.finish, request.work_unit_id, outcome, stored or result
            )
        except (OSError, ValueError):
            # A result a restart could not repeat is not said: the unit is unknown.
            logger.exception("unit %s: result not stored", request.work_unit_id)
            await self._answer(
                request.work_unit_id,
                "outcome_unknown",
                "ran, result not stored: not run again",
                command_id,
                correlation_id,
                digest=digest,
            )
            return
        await self._publish_result(
            request.work_unit_id,
            outcome,
            result,
            command_id,
            correlation_id,
            digest=digest,
        )

    def failure(
        self,
        work_unit_id: str,
        message: str,
        correlation_id: uuid.UUID | None,
        *,
        request: ModelLabWorkUnitRequest | None = None,
        duration_seconds: float = 0.0,
    ) -> dict[str, object]:
        return ModelLabWorkCommandFailure(
            correlation_id=str(correlation_id) if correlation_id else "",
            work_unit_id=work_unit_id,
            host=self._host,
            error_message=message[:2000],
            lane=request.lane if request else "",
            repo=request.repo if request else "",
            commit_sha=request.commit_sha if request else "",
            kind=request.kind if request else "other",
            duration_seconds=duration_seconds,
        ).model_dump(mode="json")

    async def _publish_result(
        self,
        work_unit_id: str,
        outcome: UnitOutcome,
        result: dict[str, object],
        command_id: uuid.UUID | None,
        correlation_id: uuid.UUID | None,
        *,
        digest: str,
    ) -> None:
        topic = self._topics.failure if outcome == "failure" else self._topics.success
        identity = ("request_digest", "target_host" if outcome == "failure" else "")
        payload = {k: v for k, v in result.items() if k not in identity}
        if await asyncio.to_thread(writes_result_identity):
            payload["request_digest"] = digest
            if outcome == "failure":
                # A claimed command is one addressed to this host.
                payload["target_host"] = self._host
        await self.publish(topic, work_unit_id, payload, command_id, correlation_id)

    async def _answer(
        self,
        work_unit_id: str,
        answer: UnitAnswer,
        detail: str,
        command_id: uuid.UUID | None,
        correlation_id: uuid.UUID | None,
        *,
        lane: str = "",
        digest: str = "",
    ) -> None:
        payload = ModelLabWorkUnitTaken(
            work_unit_id=work_unit_id,
            taken_by=self._host,
            lane=lane,
            answer=answer,
            detail=detail,
            request_digest=digest,
        ).model_dump(mode="json", exclude_defaults=True)
        await self.publish(
            self._topics.taken, work_unit_id, payload, command_id, correlation_id
        )

    async def publish(
        self,
        topic: str,
        work_unit_id: str,
        payload: dict[str, object],
        command_id: uuid.UUID | None,
        correlation_id: uuid.UUID | None,
    ) -> None:
        envelope = ModelEventEnvelope[dict[str, object]](
            payload=payload,
            correlation_id=correlation_id or uuid.uuid4(),
            parent_envelope_id=command_id,
            event_type=event_type_for(topic),
        )
        await self._bus.publish(
            topic,
            (work_unit_id or self._host).encode("utf-8"),
            json.dumps(envelope.model_dump(mode="json")).encode("utf-8"),
        )


def unit_claim(
    work_handler: object,
    bus: ProtocolLabRunBus,
    topics: ModelLabWorkTopics,
    host: str,
) -> UnitOnce:
    """The claim of one serve process, in the folder its work handler names.

    A work handler with no work root (a test double) gets a folder of its own.
    """
    root = getattr(work_handler, "claim_root", None)
    if root is None:
        root = Path(tempfile.mkdtemp(prefix="lab-work-claims-"))
    return UnitOnce(FileUnitClaims(root), bus, topics, host)


def writes_result_identity() -> bool:
    """True only when the stored setting says so: unset or unreadable writes nothing."""
    try:
        stored = load_store_setting(RESULT_IDENTITY_RECORD, ModelLabWorkResultIdentity)
    except Exception:
        logger.debug("%s is not read: identity is not written", RESULT_IDENTITY_RECORD)
        return False
    return stored.write_request_digest is True


def claim_retention_seconds(max_command_age_seconds: int) -> int | None:
    """The stored retention, or None when the record is not read, which removes no claim.

    A claim must outlive every command that can still arrive: the retention must
    exceed the accepted command age plus the retention of the command topic.
    """
    try:
        stored = load_store_setting(CLAIM_RETENTION_RECORD, ModelLabWorkClaimRetention)
    except Exception:
        logger.info("%s is not read: claims are kept", CLAIM_RETENTION_RECORD)
        return None
    seconds = stored.retention_seconds
    floor = max_command_age_seconds + stored.command_topic_retention_seconds
    if seconds <= floor:
        raise ValueError(
            f"{CLAIM_RETENTION_RECORD}.retention_seconds={seconds} is refused: it must "
            f"exceed the accepted command age ({max_command_age_seconds} s) plus "
            f"{CLAIM_RETENTION_RECORD}.command_topic_retention_seconds "
            f"({stored.command_topic_retention_seconds} s)"
        )
    return seconds


def ends_wait(payload: object) -> bool:
    """A taken record answers a waiting caller only as pending or refused."""
    return isinstance(payload, dict) and payload.get("answer") in (
        "pending",
        "other_request",
    )


__all__: list[str] = [
    "CLAIM_RETENTION_RECORD",
    "RESULT_IDENTITY_RECORD",
    "FileUnitClaims",
    "HandlerUnitClaim",
    "UnitOnce",
    "claim_retention_seconds",
    "ends_wait",
    "unit_claim",
    "validation_refusal",
    "writes_result_identity",
]
