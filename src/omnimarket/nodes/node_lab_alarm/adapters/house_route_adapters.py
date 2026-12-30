# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Sources for node_lab_alarm's house-route-drift condition (OMN-23906), and their in-memory doubles.

The house rows come from the overlay's own command (psql where the database is), which takes the query on standard
input. The ladder is the delegation routing overlay, read the store-first way the router reads it, with the hosted
backends of the packaged delegation contract. A served-model list is read through the delegation call effect, which
owns every request to a model server.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Mapping, Sequence
from importlib.resources import files
from pathlib import Path

import yaml
from omnibase_infra.errors import ProtocolConfigurationError
from pydantic import ValidationError

from omnimarket.adapters.llm.bifrost.config_loader_bifrost_delegation import (
    load_bifrost_delegation_config,
)
from omnimarket.handlers.routing.routing_tiers_path import (
    load_delegation_routing_overlay,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_house_route_drift import (
    ModelHouseRoute,
    ModelLadderRung,
)
from omnimarket.nodes.node_lab_alarm.protocols import (
    HouseRouteRowsUnreadableError,
    RouteLadderUnreadableError,
    ServedModelsUnreadableError,
)
from omnimarket.nodes.node_llm_delegation_call_effect import probe_served_models
from omnimarket.projection.tenant_isolation import HOUSE_TENANT_UUID
from omnimarket.routing.tenant_overlay_resolver import (
    BYOK_ALL_TASK_TYPES,
    TENANT_OVERLAY_TABLE,
)

__all__ = [
    "CommandHouseRouteRowReader",
    "HttpServedModelReader",
    "InMemoryHouseRouteRowReader",
    "InMemoryRouteLadderReader",
    "InMemoryServedModelReader",
    "StoreRouteLadderReader",
    "house_route_query",
]

_BOUNDS = yaml.safe_load(
    (files("omnimarket.nodes.node_lab_alarm") / "contract.yaml").read_text(
        encoding="utf-8"
    )
)["house_route_bounds"]
_DETAIL_LIMIT: int = _BOUNDS["stderr_detail_chars"]
#: The packaged delegation contract, whose hosted backends are rungs no overlay has to declare.
_PACKAGED_CONTRACT = (
    Path(__file__).resolve().parents[3] / "configs" / "bifrost_delegation.yaml"
)


def house_route_query() -> str:
    """The one read the condition makes of the routing overlay table: the house rows the house resolves.

    The house never takes the all-task-types row (OMN-26220), so that row routes none of its work and is not read.
    """
    return (
        "select coalesce(jsonb_agg(to_jsonb(r) order by r.task_type), '[]'::jsonb) "
        "from (select task_type, backend_id, endpoint_url, model_name "
        f"from {TENANT_OVERLAY_TABLE} "
        f"where tenant_id in ('{HOUSE_TENANT_UUID}', 'omninode') "
        f"and task_type <> '{BYOK_ALL_TASK_TYPES}') r;\n"
    )


class CommandHouseRouteRowReader:
    """The overlay's command, given the query on standard input, read for its JSON row list line."""

    def __init__(self, command: Sequence[str], *, timeout_seconds: float) -> None:
        self._command = list(command)
        self._timeout = timeout_seconds

    def read(self) -> tuple[ModelHouseRoute, ...]:
        try:
            result = subprocess.run(
                self._command,
                input=house_route_query(),
                capture_output=True,
                text=True,
                check=False,
                timeout=self._timeout,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            raise HouseRouteRowsUnreadableError(
                f"the house rows command failed: {type(exc).__name__}"
            ) from None
        if result.returncode != 0:
            raise HouseRouteRowsUnreadableError(
                f"the house rows command exited {result.returncode}: "
                f"{(result.stderr or '').strip()[:_DETAIL_LIMIT]}"
            )
        # psql prints a tag line for a settings statement the command adds; the answer is the one JSON array line.
        lines = [s for s in result.stdout.splitlines() if s.startswith("[")]
        if len(lines) != 1:
            raise HouseRouteRowsUnreadableError(
                "the house rows command printed no row list"
            )
        try:
            return tuple(
                ModelHouseRoute.model_validate(row) for row in json.loads(lines[0])
            )
        except (ValueError, ValidationError):
            raise HouseRouteRowsUnreadableError(
                "the house rows command printed an entry that is not a routing row"
            ) from None


class StoreRouteLadderReader:
    """The ladder a delegation on this host would be routed over, as addresses and declared models."""

    def read(self) -> tuple[ModelLadderRung, ...]:
        try:
            overlay = load_delegation_routing_overlay()
            packaged = load_bifrost_delegation_config(config_path=_PACKAGED_CONTRACT)
        except (ProtocolConfigurationError, OSError, ValueError) as exc:
            raise RouteLadderUnreadableError(
                f"the delegation routing overlay cannot be read: {type(exc).__name__}"
            ) from None
        local = overlay.local_endpoint_backend_rows()
        hosted = [
            *overlay.paid_rung_backend_rows(),
            *overlay.claude_api_backend_rows(),
            *(b.model_dump(mode="json") for b in packaged.backends),
        ]
        return (
            *self._rungs(local, local=True),
            *self._rungs(hosted, local=False),
        )

    @staticmethod
    def _rungs(
        rows: Sequence[Mapping[str, object]], *, local: bool
    ) -> list[ModelLadderRung]:
        return [
            ModelLadderRung(
                backend_id=str(row["backend_id"]),
                endpoint_url=str(row["endpoint_url"]),
                model_name=str(row["model_name"]),
                probe=local and not row.get("secret_ref"),
            )
            for row in rows
            if row.get("endpoint_url") and row.get("model_name")
        ]


class HttpServedModelReader:
    """The model ids an OpenAI-compatible server serves now, as the delegation call effect reads them."""

    def read(self, base_url: str, timeout: float) -> tuple[str, ...]:
        # The probe takes a chat URL and reads the model list of the server it names.
        ids = probe_served_models(
            f"{base_url}/chat/completions", timeout_seconds=timeout
        )
        if not ids:
            raise ServedModelsUnreadableError(
                f"the server at {base_url} did not answer with a model list"
            )
        return tuple(sorted(ids))


class InMemoryHouseRouteRowReader:
    """Serves the fixture rows; ``unreadable`` refuses with its reason."""

    def __init__(
        self, rows: Sequence[ModelHouseRoute] = (), *, unreadable: str = ""
    ) -> None:
        self.rows = tuple(rows)
        self.unreadable = unreadable

    def read(self) -> tuple[ModelHouseRoute, ...]:
        if self.unreadable:
            raise HouseRouteRowsUnreadableError(self.unreadable)
        return self.rows


class InMemoryRouteLadderReader:
    """Serves the fixture rungs; ``unreadable`` refuses with its reason."""

    def __init__(
        self, rungs: Sequence[ModelLadderRung] = (), *, unreadable: str = ""
    ) -> None:
        self.rungs = tuple(rungs)
        self.unreadable = unreadable

    def read(self) -> tuple[ModelLadderRung, ...]:
        if self.unreadable:
            raise RouteLadderUnreadableError(self.unreadable)
        return self.rungs


class InMemoryServedModelReader:
    """Serves the fixture model ids by base address; an address it does not hold is silent."""

    def __init__(self, served: Mapping[str, tuple[str, ...]] | None = None) -> None:
        self.served = dict(served or {})
        self.calls: list[str] = []

    def read(self, base_url: str, timeout: float) -> tuple[str, ...]:
        self.calls.append(base_url)
        if base_url not in self.served:
            raise ServedModelsUnreadableError(f"{base_url}/models did not answer")
        return self.served[base_url]
