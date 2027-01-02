# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""EFFECT: set one declared key of one overlay in the settings store, and leave one audit row.

The overlay home is only a bootstrap: a setting changes in the store, not by a pull request. The command reads the
live record of the overlay from the store first, puts the new value at the declared key's path, validates the whole
document through the model the contract names for it, and publishes one write: a whole record whose ``operator_paths``
marks the path, so the loader's refresh keeps the value instead of replacing it from the overlay home, with a write id,
the revision it was built on and its audit row (who, the previous value, the new value). The store applies the write
only on that revision, in one transaction with the audit row, and answers under the write id. A conflict reply means
another set committed first: the command reads the store again and builds the write again on what it now holds, up to
``max_attempts`` times. No reply within the timeout publishes the same write id again, which the store applies once.
A request that names ``expected_revision`` (the revision its caller read the value from) is never built again: the store
holding another revision refuses it, because the caller computed the value from that revision (OMN-24028).
A row that ``begins_record`` writes a whole document only where the store holds no record; with one there it is
refused, also when two first writes meet and the second is built again.
A request that names ``remove`` deletes the value at the declared key instead: the same read, revision check, model
validation and audit row, and a write whose ``removed_paths`` makes the store drop the operator mark, so the next load
fills the setting from the overlay home again (OMN-26495). A key that holds no value, and a removal the overlay's model
refuses, are refused like any other set.
A key the contract does not declare for that overlay, a value the overlay's model refuses, an overlay the store does not
hold and a live record too old to trust are each refused with a typed error before anything is published.
"""

from __future__ import annotations

import copy
import hashlib
import importlib
import json
import uuid
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, JsonValue, ValidationError

from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.handlers.overlay_store.setting_paths import (
    _Missing,
    escape_key,
    get_at,
    paths_outside,
    remove_at,
)
from omnimarket.handlers.overlay_store.setting_paths import (
    set_at as put_at,
)
from omnimarket.models.overlay_store import (
    EnumOverlayWriteOutcome,
    ModelOverlaySettingAudit,
    ModelOverlayStoreWrite,
    ModelOverlayWriteReply,
    document_digest,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_result import (
    ModelOverlaySettingSetResult,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_settable_setting import (
    ModelSettableSetting,
)

_MODEL_PACKAGE = "omnimarket."


class OverlaySettingSetRefusedError(NodeOverlayError):
    """The set was refused; nothing was published."""


class SettingNotDeclaredError(OverlaySettingSetRefusedError):
    """The key is not declared settable for that overlay."""


class SettingValueInvalidError(OverlaySettingSetRefusedError):
    """The overlay's model refuses the document with the value set."""


class SettingEntryRevisionError(OverlaySettingSetRefusedError):
    """The entry was not built on the one the store holds: its revision or its history says so, or it was removed."""


class OverlayNotInStoreError(OverlaySettingSetRefusedError):
    """The store holds no record of the overlay, so there is no live document to set a key of."""


class SettingRecordPresentError(OverlaySettingSetRefusedError):
    """The row only begins a record and the store holds one."""


class SettingSourceUnreadError(OverlaySettingSetRefusedError):
    """The source file a generated record is written from is absent, unreadable or malformed."""


class SettingParentMissingError(OverlaySettingSetRefusedError):
    """The live document has no mapping at the key's parent path."""


class SettingNotStoredError(OverlaySettingSetRefusedError):
    """A removal named a setting the store holds no value of."""


class LiveRecordStaleError(OverlaySettingSetRefusedError):
    """The live record read is older than the bound: a read that did not reach the newest record."""


class SettingWriteConflictError(OverlaySettingSetRefusedError):
    """Every attempt was built on a revision another set had already replaced; nothing of this set was written."""


class SettingBaseRevisionStaleError(OverlaySettingSetRefusedError):
    """The caller named the revision its value was read from and the store holds a newer one: the value may undo it."""


class SettingBaseDigestMismatchError(SettingBaseRevisionStaleError):
    """The caller named the digest of the record it read and the store holds another document at that revision."""


class SettingReplyTimeoutError(NodeOverlayError):
    """The write was published and no reply came; the store may or may not hold it, and the message names its id."""


class ProtocolLiveOverlayReader(Protocol):
    async def read_current(self, overlay_id: str) -> Mapping[str, Any] | None: ...

    async def refresh(self) -> None:
        """Forget what was read, so the next read reaches the store again."""
        ...


class ProtocolPendingReply(Protocol):
    async def result(self, timeout_s: float) -> ModelOverlayWriteReply:
        """The reply under the write id; raises ``TimeoutError`` when none came in ``timeout_s``."""
        ...


class ProtocolWriteReplies(Protocol):
    def expect(
        self, write_id: str
    ) -> AbstractAsyncContextManager[ProtocolPendingReply]:
        """Start listening for the reply to ``write_id`` before the write is published."""
        ...


class ProtocolOverlayBus(Protocol):
    async def publish(
        self, topic: str, key: bytes | None, value: bytes, headers: Any = None
    ) -> object: ...


def load_settable_settings(
    contract: Mapping[str, Any],
) -> tuple[ModelSettableSetting, ...]:
    """The settings the contract's ``settable_settings`` block declares."""
    return tuple(
        ModelSettableSetting.model_validate(row)
        for row in contract.get("settable_settings", ())
    )


def _document_model(spec: ModelSettableSetting) -> type[BaseModel]:
    module, _, name = spec.document_model.partition(":")
    if not module.startswith(_MODEL_PACKAGE) or not name:
        raise OverlaySettingSetRefusedError(
            f"{spec.overlay_id}: document_model {spec.document_model!r} is not a model of {_MODEL_PACKAGE}*"
        )
    model = getattr(importlib.import_module(module), name)
    if not (isinstance(model, type) and issubclass(model, BaseModel)):
        raise OverlaySettingSetRefusedError(
            f"{spec.overlay_id}: {spec.document_model} is not a model"
        )
    return model


def record_from_source_file(
    spec: ModelSettableSetting, source: Path
) -> dict[str, JsonValue]:
    """The record the contract declares for ``source``: its declared keys and the hash of its bytes.

    A file that is absent, unreadable, not a JSON mapping or missing a declared key is refused, never read as empty.
    """
    try:
        content = source.read_bytes()
        document = json.loads(content)
    except (OSError, ValueError) as exc:
        raise SettingSourceUnreadError(
            f"{spec.overlay_id}: the source file is unreadable ({type(exc).__name__}); nothing was written"
        ) from None
    if not isinstance(document, dict):
        raise SettingSourceUnreadError(
            f"{spec.overlay_id}: the source file is not a mapping; nothing was written"
        )
    missing = [key for key in spec.source_file_keys if key not in document]
    if missing or spec.source_digest_key is None:
        raise SettingSourceUnreadError(
            f"{spec.overlay_id}: the source file holds no {missing}; nothing was written"
        )
    record: dict[str, JsonValue] = {k: document[k] for k in spec.source_file_keys}
    record[spec.source_digest_key] = hashlib.sha256(content).hexdigest()
    return record


def _refuse_stale_entry(
    spec: ModelSettableSetting,
    request: ModelOverlaySettingSetRequest,
    held: object,
) -> None:
    """The rules of an entry with its own revision; ``held`` is the entry the store holds, or missing."""
    revision_key = spec.entry_revision_key
    if revision_key is None:
        return
    refused = f"{request.overlay_id}: {request.key}"
    if request.remove:
        raise SettingEntryRevisionError(
            f"{refused} is never removed; set it off; nothing was written"
        )
    value = request.value
    if not isinstance(value, dict):
        raise SettingEntryRevisionError(
            f"{refused} takes the whole entry as a mapping; nothing was written"
        )
    before = held if isinstance(held, dict) else {}
    due = int(before.get(revision_key, 0)) + 1
    if value.get(revision_key) != due:
        raise SettingEntryRevisionError(
            f"{refused}: {revision_key} must be {due}, one over the entry held; read it again; nothing was written"
        )
    history_key = spec.entry_history_key
    if history_key is None:
        return
    past = before.get(history_key, [])
    given = value.get(history_key)
    if not isinstance(given, list) or given[: len(past)] != past:
        raise SettingEntryRevisionError(
            f"{refused}: {history_key} keeps every entry it holds and only appends; nothing was written"
        )


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _new_write_id() -> str:
    return uuid.uuid4().hex


class HandlerOverlaySettingSet:
    """Read the live record, set the declared key, validate, publish the write and wait for the store's reply."""

    def __init__(
        self,
        *,
        reader: ProtocolLiveOverlayReader,
        bus: ProtocolOverlayBus,
        replies: ProtocolWriteReplies,
        settings: Sequence[ModelSettableSetting],
        loaded_topic: str,
        audit_topic: str,
        max_live_age_s: float,
        reply_timeout_s: float,
        max_attempts: int,
        clock: Callable[[], datetime] = _utc_now,
        write_id_factory: Callable[[], str] = _new_write_id,
    ) -> None:
        self._reader = reader
        self._bus = bus
        self._replies = replies
        self._settings = tuple(settings)
        self._loaded_topic = loaded_topic
        self._audit_topic = audit_topic
        self._max_live_age_s = max_live_age_s
        self._reply_timeout_s = reply_timeout_s
        self._max_attempts = max_attempts
        self._clock = clock
        self._write_id = write_id_factory

    def _declared(
        self, request: ModelOverlaySettingSetRequest
    ) -> tuple[ModelSettableSetting, str]:
        """The declaration the key falls under and the setting path it names."""
        for spec in self._settings:
            if spec.overlay_id == request.overlay_id:
                path = spec.resolve(request.key)
                if path is not None:
                    return spec, path
        declared = sorted(
            spec.key for spec in self._settings if spec.overlay_id == request.overlay_id
        )
        raise SettingNotDeclaredError(
            f"{request.overlay_id}: {request.key!r} is not a declared setting; "
            f"the keys declared for this overlay are {declared}"
        )

    async def handle(
        self, request: ModelOverlaySettingSetRequest
    ) -> ModelOverlaySettingSetResult:
        spec, path = self._declared(request)
        for attempt in range(1, self._max_attempts + 1):
            write, audit = await self._build(request, spec, path)
            reply = await self._publish(write)
            if reply.outcome is EnumOverlayWriteOutcome.COMMITTED:
                return ModelOverlaySettingSetResult(
                    overlay_id=request.overlay_id,
                    key=request.key,
                    setting_path=path,
                    actor=request.actor,
                    previous_present=audit.previous_present,
                    previous_value=audit.previous_value,
                    new_value=request.value,
                    digest=write.digest,
                    set_at=write.loaded_at,
                    loaded_topic=self._loaded_topic,
                    audit_topic=self._audit_topic,
                    write_id=str(write.write_id),
                    revision=reply.revision,
                    attempts=attempt,
                    removed=request.remove,
                )
            if (
                request.expected_revision is not None
                or request.expected_digest is not None
            ):
                # The caller's value was computed from the revision it named; building it again on a newer one would undo that.
                raise SettingBaseRevisionStaleError(
                    f"{request.overlay_id}: {request.key} was read at revision {request.expected_revision} and the store "
                    f"moved to revision {reply.revision} first; read it again and set it again; nothing was written"
                )
            if attempt < self._max_attempts:
                # Another set committed on the revision this one was built on: read the store again and build again.
                await self._reader.refresh()
        raise SettingWriteConflictError(
            f"{request.overlay_id}: {request.key} was built on a revision another set had replaced in each of "
            f"{self._max_attempts} attempts; nothing was written"
        )

    async def _build(
        self,
        request: ModelOverlaySettingSetRequest,
        spec: ModelSettableSetting,
        path: str,
    ) -> tuple[ModelOverlayStoreWrite, ModelOverlaySettingAudit]:
        live = await self._reader.read_current(request.overlay_id)
        now = self._clock()
        if live is None:
            if request.remove:
                raise SettingNotStoredError(
                    f"{request.overlay_id}: the store holds no record of this overlay, so there is no value of "
                    f"{request.key} to remove; nothing was written"
                )
            if request.expected_revision or request.expected_digest:
                raise SettingBaseRevisionStaleError(
                    f"{request.overlay_id}: {request.key} was read at revision {request.expected_revision}, digest "
                    f"{request.expected_digest}, and the read "
                    "found no record of the overlay; nothing was written"
                )
            if spec.first_document is None:
                raise OverlayNotInStoreError(
                    f"{request.overlay_id}: the store holds no record of this overlay and the contract declares "
                    "no first document for it; nothing was written"
                )
            live_loaded_at = now - timedelta(milliseconds=1)
            live_document: Mapping[str, Any] = spec.first_document
            live_operator_paths: tuple[str, ...] = ()
            source_ref = f"{request.overlay_id}@store-first-record"
        else:
            held_revision = int(live.get("revision") or 0)
            if spec.begins_record and not request.remove:
                keys = ", ".join(
                    row.key
                    for row in self._settings
                    if row.overlay_id == request.overlay_id and not row.whole_document
                )
                raise SettingRecordPresentError(
                    f"{request.overlay_id}: {request.key} only begins a record and the store holds one at revision "
                    f"{held_revision}; set its entries with these keys instead: {keys}; nothing was written"
                )
            if (
                request.expected_revision is not None
                and held_revision != request.expected_revision
            ):
                raise SettingBaseRevisionStaleError(
                    f"{request.overlay_id}: {request.key} was read at revision {request.expected_revision} and the store "
                    f"holds revision {held_revision}; read it again and set it again; nothing was written"
                )
            held_digest = str(live["digest"])
            if request.expected_digest is not None and not held_digest.startswith(
                request.expected_digest
            ):
                raise SettingBaseDigestMismatchError(
                    f"{request.overlay_id}: {request.key} was read from digest {request.expected_digest} and the store "
                    f"holds digest {held_digest[:12]} at revision {held_revision}; nothing was written"
                )
            live_loaded_at = datetime.fromisoformat(str(live["loaded_at"]))
            age = (now - live_loaded_at).total_seconds()
            if spec.loader_asserted and age > self._max_live_age_s:
                raise LiveRecordStaleError(
                    f"{request.overlay_id}: the live record read was loaded {age:.0f}s ago, over the bound "
                    f"{self._max_live_age_s:.0f}s: the read did not reach the newest record; nothing was written"
                )
            live_document = live["document"]
            live_operator_paths = tuple(
                str(p) for p in live.get("operator_paths") or ()
            )
            source_ref = str(live["source_ref"])
        document: dict[str, JsonValue] = copy.deepcopy(dict(live_document))
        _refuse_stale_entry(spec, request, get_at(document, path))
        removed_paths: tuple[str, ...] = ()
        previous_value: JsonValue
        set_paths: tuple[str, ...]
        if request.remove:
            if spec.whole_document:
                raise SettingValueInvalidError(
                    f"{request.overlay_id}: {request.key} is the whole document and a record is never empty; "
                    "nothing was written"
                )
            held = get_at(document, path)
            if isinstance(held, _Missing):
                raise SettingNotStoredError(
                    f"{request.overlay_id}: the store holds no value of {request.key}; nothing was written"
                )
            previous_present = True
            previous_value = copy.deepcopy(held)
            remove_at(document, path)
            if not document:
                raise SettingValueInvalidError(
                    f"{request.overlay_id}: {request.key} is the only setting of the document and a record is never "
                    "empty; nothing was written"
                )
            set_paths = ()
            removed_paths = (path,)
        elif spec.whole_document:
            if not isinstance(request.value, dict):
                raise SettingValueInvalidError(
                    f"{request.overlay_id}: {request.key} is the whole document and takes a mapping; nothing was written"
                )
            previous_present = live is not None
            previous_value = copy.deepcopy(document) if live is not None else None
            document = copy.deepcopy(request.value)
            set_paths = tuple(escape_key(k) for k in document)
        else:
            *parents, _last = path.split("/")
            parent_path = "/".join(parents)
            parent = get_at(document, parent_path) if parents else document
            if not isinstance(parent, dict):
                raise SettingParentMissingError(
                    f"{request.overlay_id}: the live document has no mapping at {parent_path!r}, "
                    f"the parent of {request.key}; nothing was written"
                )
            held = get_at(document, path)
            previous_present = not isinstance(held, _Missing)
            previous_value = None if isinstance(held, _Missing) else copy.deepcopy(held)
            put_at(document, path, copy.deepcopy(request.value))
            set_paths = (path,)
        model = _document_model(spec)
        try:
            model.model_validate(document)
        except ValidationError as exc:
            fields = sorted(
                {".".join(str(part) for part in err["loc"]) for err in exc.errors()}
            )
            raise SettingValueInvalidError(
                f"{request.overlay_id}: {model.__name__} refuses the document with {request.key} "
                f"{'removed' if request.remove else 'set'}; "
                f"fields {fields}; nothing was written"
            ) from None
        set_at = max(now, live_loaded_at + timedelta(milliseconds=1))
        digest = document_digest(document)
        operator_paths = tuple(
            paths_outside([*live_operator_paths, *set_paths], removed_paths)
        )
        audit = ModelOverlaySettingAudit(
            overlay_id=request.overlay_id,
            key=request.key,
            setting_path=path,
            actor=request.actor,
            previous_present=previous_present,
            previous_value=previous_value,
            new_value=request.value,
            document_digest=digest,
            set_at=set_at,
            removed=request.remove,
        )
        write = ModelOverlayStoreWrite(
            overlay_id=request.overlay_id,
            digest=digest,
            document=document,
            source_ref=source_ref,
            loaded_by=request.actor,
            loaded_at=set_at,
            operator_paths=operator_paths,
            removed_paths=removed_paths,
            write_id=self._write_id(),
            based_on_revision=int((live or {}).get("revision") or 0),
            audit=audit,
        )
        return write, audit

    async def _publish(self, write: ModelOverlayStoreWrite) -> ModelOverlayWriteReply:
        """Publish the write and wait for its reply; with none in time, publish the same write id again."""
        write_id = str(write.write_id)
        async with self._replies.expect(write_id) as pending:
            for _ in range(self._max_attempts):
                await self._bus.publish(
                    self._loaded_topic,
                    write.overlay_id.encode("utf-8"),
                    write.model_dump_json().encode("utf-8"),
                )
                try:
                    return await pending.result(self._reply_timeout_s)
                except TimeoutError:
                    continue
        raise SettingReplyTimeoutError(
            f"{write.overlay_id}: write {write_id} was published {self._max_attempts} times and the store "
            f"answered none within {self._reply_timeout_s:.0f}s; the store may hold it, and a delivery of the "
            "same write id is applied once"
        )


__all__ = [
    "HandlerOverlaySettingSet",
    "LiveRecordStaleError",
    "OverlayNotInStoreError",
    "OverlaySettingSetRefusedError",
    "ProtocolLiveOverlayReader",
    "ProtocolOverlayBus",
    "ProtocolPendingReply",
    "ProtocolWriteReplies",
    "SettingBaseDigestMismatchError",
    "SettingBaseRevisionStaleError",
    "SettingEntryRevisionError",
    "SettingNotDeclaredError",
    "SettingParentMissingError",
    "SettingRecordPresentError",
    "SettingReplyTimeoutError",
    "SettingSourceUnreadError",
    "SettingValueInvalidError",
    "SettingWriteConflictError",
    "load_settable_settings",
    "record_from_source_file",
]
