# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which provider a recorded run went to, and how ``onex metering`` shows it (OMN-26688 AC3).

The stored row holds a provider's id. Its name is added only when it is shown, from the one
list that ``onex models list`` and the TUI name providers from, so a renamed provider needs
no rebuilt row.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from decimal import Decimal
from functools import lru_cache
from typing import Any, Protocol

from omnimarket.handlers.shown_values import shown_money
from omnimarket.nodes.node_metering_summary_compute.models.model_metering_record_row import (
    METERING_BACKEND_COLUMN,
    metering_record_from_row,
)
from omnimarket.nodes.node_metering_summary_compute.models.model_metering_summary import (
    ModelMeteringProvider,
    ModelMeteringRecord,
    ModelMeteringSummary,
    ModelMeteringTables,
    ModelMeteringTablesRequest,
)

#: What the delegation projection stores for a run that reached no provider.
_NOT_ROUTED = "not routed"
_NOTICE = (
    "This saved summary names no provider yet. The next onex delegate adds them for "
    "the baseline in use."
)


@lru_cache(maxsize=1024)
def _provider_of(backend_id: str) -> ModelMeteringProvider:
    """Kept per id: a store of 25,000 runs names few backends."""
    from omnimarket.handlers.routing.byok_provider_backends import (
        byok_backend_provider,
    )
    from omnimarket.handlers.routing.local_byok_route import is_local_url_backend

    provider = (
        "local"
        if is_local_url_backend(backend_id)
        else byok_backend_provider(backend_id)
    )
    return ModelMeteringProvider(
        provider=provider, backend_id=None if provider else backend_id or None
    )


def record_with_provider(row: Mapping[str, Any]) -> ModelMeteringRecord | None:
    """A stored run with who it went to, unless its store has no backend id.

    The backend id goes no further: ``priced_spend`` would price the run by it, which
    changes the spend of ``by_model`` and looks each run up in the price lists.
    """
    rest = dict(row)
    if METERING_BACKEND_COLUMN in rest:
        backend_id = str(rest.pop(METERING_BACKEND_COLUMN) or "")
        rest["called_provider"] = _provider_of(backend_id)
    return metering_record_from_row(rest)


class ProtocolStoredSummary(Protocol):
    """A stored row, as far as :func:`unnamed_rows_reason` reads one."""

    @property
    def summary_json(self) -> str: ...


def unnamed_rows_reason(
    stored: ProtocolStoredSummary | None, records: Iterable[ModelMeteringRecord]
) -> str | None:
    """Why every stored row is folded again: it was stored before runs had a provider."""
    if stored is None or json.loads(stored.summary_json).get("by_provider"):
        return None
    if not any(record.called_provider for record in records):
        return None
    return "rows folded before a run's provider was read"


def shown_name(called: ModelMeteringProvider) -> str:
    """The provider's name, or what the record says in place of one."""
    from omnimarket.handlers.model_provider_labels import MODEL_LABELS

    if called.provider is not None:
        return MODEL_LABELS.get(called.provider, called.provider)
    if called.backend_id == _NOT_ROUTED:
        return "no provider called"
    return called.backend_id or "not recorded"


def _usd(value: Decimal | None) -> str:
    """Money, or an explicit unknown. Never a stand-in zero."""
    return "unknown" if value is None else shown_money(value)


def with_provider_names(printed: Mapping[str, Any]) -> dict[str, Any]:
    """A stored row as ``--json`` prints it, with the name of each provider added.

    Reads the stored keys only: a row of a later version is printed, not judged.
    """
    named = [
        {
            **entry,
            "name": shown_name(
                ModelMeteringProvider.model_construct(
                    provider=entry.get("provider"), backend_id=entry.get("backend_id")
                )
            ),
        }
        for entry in printed.get("by_provider", ())
    ]
    return {**printed, "by_provider": named}


def unnamed_notice(printed: Mapping[str, Any]) -> str:
    """Why no provider is named, for a stored summary of runs that names none."""
    return _NOTICE if printed["runs_total"] and not printed["by_provider"] else ""


def metering_tables(
    summary: ModelMeteringSummary, top: int | None = None
) -> ModelMeteringTables:
    """The two tables of ``onex metering``: by provider and model, and by model."""
    named = [(shown_name(row), row) for row in summary.by_provider]
    lines: list[str] = []
    if summary.runs_total and not named:
        lines += ["", _NOTICE]
    if named[:top]:
        lines += [
            "",
            "By provider",
            f"  {'provider':<20} {'model':<32} {'runs':>8} {'tokens':>12} "
            f"{'spent':>12} {'saved':>12}",
        ]
    for name, entry in named[:top]:
        lines.append(
            f"  {name[:20]:<20} {entry.model[:32]:<32} {entry.runs:>8,} "
            f"{entry.tokens_in + entry.tokens_out:>12,} "
            f"{_usd(entry.spend_usd):>12} {_usd(entry.savings_usd):>12}"
        )
    if summary.by_model[:top]:
        lines += [
            "",
            "By model",
            f"  {'model':<40} {'runs':>8} {'measured':>9} {'tokens':>12} {'saved':>14}",
        ]
    for row in summary.by_model[:top]:
        lines.append(
            f"  {row.model[:40]:<40} {row.runs:>8,} {row.runs_measured:>9,} "
            f"{row.tokens_in + row.tokens_out:>12,} "
            f"{_usd(row.savings_usd):>14}"
        )
    return ModelMeteringTables(lines=tuple(lines))


class HandlerMeteringProviderLines:
    """The same tables, for a caller that holds a request."""

    def handle(self, request: ModelMeteringTablesRequest) -> ModelMeteringTables:
        return metering_tables(request.summary, request.top)


__all__ = [
    "HandlerMeteringProviderLines",
    "metering_tables",
    "record_with_provider",
    "shown_name",
    "unnamed_notice",
    "unnamed_rows_reason",
    "with_provider_names",
]
