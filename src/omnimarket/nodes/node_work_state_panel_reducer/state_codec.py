# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Durable-state codec and request-scoped proxy for ``ModelWorkStatePanelRow``.

The panel reducer's state of record is one row per ``projector`` (the event's
``projector`` string, the contract-declared ``state_io.key``), supplied to and
read back from the handler by the runtime's ``state_io`` dispatch seam. The
handler performs NO I/O of any kind: this module is the only encode/decode
surface between the handler and the durable row, and there is deliberately no
fallback store — when the seam's ContextVar is unbound (the CLI, a unit test,
any caller outside the dispatch) the proxy simply has no prior state and nothing
is persisted.
"""

from __future__ import annotations

import json
from contextvars import ContextVar

from omnimarket.models.work_state_panel.model_work_state_panel_row import (
    ModelWorkStatePanelRow,
)

# omnibase_infra's state_io wiring seam reads three well-known top-level JSON
# keys off an otherwise-opaque payload to populate the durable row's
# denormalized columns (``_extract_state_io_metadata``). ``ModelWorkStatePanelRow``
# has no field of any of these names, so ``encode`` injects them and ``decode``
# strips them before validating.
#
# * ``state`` — the row's indexed FSM-state column: the row's own ``state``
#   property (``HELD`` while it holds a publication, ``EMPTY`` while it only
#   records its last refusal). It is never one of infra's terminal names
#   (``COMPLETED``/``FAILED``); this contract declares no ``published_events``,
#   so it has no outbox and nothing to recover.
# * ``in_flight`` — always False. A reducer fold is complete when it returns;
#   there is no committed-but-unpublished emission to mark.
# * ``tenant_id`` — the work-state panel row carries no tenant, so this is the
#   empty string. The column is denormalized provenance, never an authorization
#   key.
_STATE_KEY = "state"
_IN_FLIGHT_KEY = "in_flight"
_TENANT_ID_KEY = "tenant_id"
_INJECTED_KEYS = (_STATE_KEY, _IN_FLIGHT_KEY, _TENANT_ID_KEY)


def encode(row: ModelWorkStatePanelRow) -> bytes:
    """Serialize a panel row to JSON bytes for durable storage."""
    payload = row.model_dump(mode="json")
    payload[_STATE_KEY] = row.state.value
    payload[_IN_FLIGHT_KEY] = False
    payload[_TENANT_ID_KEY] = ""
    return json.dumps(payload).encode("utf-8")


def decode(raw: bytes | str) -> ModelWorkStatePanelRow:
    """Deserialize a durably-stored row payload back into a panel row.

    Strips the well-known keys ``encode`` injects — ``ModelWorkStatePanelRow``
    declares ``extra="forbid"`` and has no field of those names.
    """
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError(
            f"work_state_panel_state row payload is not a JSON object "
            f"(got {type(payload).__name__})"
        )
    for key in _INJECTED_KEYS:
        payload.pop(key, None)
    return ModelWorkStatePanelRow(**payload)


type _LoadedRows = dict[str, tuple[str | None, int]]
type _StagedRow = tuple[_LoadedRows, str, ModelWorkStatePanelRow]


def _read_active_rows() -> _LoadedRows | None:
    """Return omnibase_infra's state_io ContextVar value, or ``None``.

    Lazy, ImportError-tolerant import — omnimarket's pinned ``omnibase-infra``
    release may predate this symbol. ``ImportError`` degrades to "state_io
    inactive", exactly like an unset ContextVar, so this module never crashes
    ahead of the paired infra release; once the new infra is deployed the import
    succeeds and the bridge activates with no code change here.
    """
    try:
        from omnibase_infra.runtime.state_io.state_store_adapter import (
            CONTEXTVAR_STATE_IO_ROWS,
        )
    except ImportError:
        return None
    return CONTEXTVAR_STATE_IO_ROWS.get()


class WorkStatePanelStateProxy:
    """Read the loaded row and stage a write in the dispatch that owns it.

    The runtime awaits the reducer and flushes the codec in the same task.
    It binds a new row mapping for each CAS attempt, so even an abandoned
    write cannot carry into a retry that loads the same payload.
    """

    def __init__(self) -> None:
        self._staged: ContextVar[_StagedRow | None] = ContextVar(
            "work_state_panel_staged_row", default=None
        )

    def _staged_row(
        self, key: str, rows: _LoadedRows | None
    ) -> ModelWorkStatePanelRow | None:
        staged = self._staged.get()
        if staged is not None:
            loaded_rows, staged_key, row = staged
            if loaded_rows is rows and staged_key == key:
                return row
        return None

    def get(self, key: str) -> ModelWorkStatePanelRow | None:
        rows = _read_active_rows()
        if rows is None:
            return None
        staged = self._staged_row(key, rows)
        if staged is not None:
            return staged
        payload, _ = rows.get(key, (None, 0))
        return decode(payload) if payload is not None else None

    def __getitem__(self, key: str) -> ModelWorkStatePanelRow:
        row = self.get(key)
        if row is None:
            raise KeyError(key)
        return row

    def __setitem__(self, key: str, row: ModelWorkStatePanelRow) -> None:
        rows = _read_active_rows()
        if rows is not None and key in rows:
            self._staged.set((rows, key, row))

    def flush(self, key: str) -> bytes | None:
        row = self._staged_row(key, _read_active_rows())
        if row is None:
            return None
        self._staged.set(None)
        return encode(row)


_default_proxy = WorkStatePanelStateProxy()


def get_default_proxy() -> WorkStatePanelStateProxy:
    """Share the staging interface between the handler and contract codec."""
    return _default_proxy


def reset_default_proxy() -> None:
    """Replace the default proxy between tests."""
    global _default_proxy
    _default_proxy = WorkStatePanelStateProxy()


class StateIoCodec:
    """Contract-declared ``state_io.codec`` bridging the runtime dispatch seam.

    Resolved independently by ``omnibase_infra.runtime.auto_wiring.handler_wiring``
    from this node's ``contract.yaml`` ``state_io.codec`` ``{module, name}``
    reference and instantiated once at wiring time. ``flush`` is the explicit
    post-handle bridge the runtime calls to read back whatever the handler folded
    into :class:`WorkStatePanelStateProxy` during the just-completed ``handle()``.
    """

    def encode(self, row: ModelWorkStatePanelRow) -> bytes:
        return encode(row)

    def decode(self, raw: bytes | str) -> ModelWorkStatePanelRow:
        return decode(raw)

    def flush(self, key: str) -> str | None:
        """Return an encoded update staged by this dispatch, if it made one."""
        encoded = get_default_proxy().flush(key)
        return encoded.decode("utf-8") if encoded is not None else None


__all__: list[str] = [
    "StateIoCodec",
    "WorkStatePanelStateProxy",
    "decode",
    "encode",
    "get_default_proxy",
    "reset_default_proxy",
]
