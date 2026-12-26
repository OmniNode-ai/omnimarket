# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read what the onex TUI pages show about the models, from what the runtime
already records (OMN-26620 AC26): the order delegation tries them, their saved
tests, and since when the local dashboard runs.

What was delegated and what it saved is on the dashboard and in ``onex metering``
(AC205, AC206). Nothing is written, and what cannot be read is left empty.
"""

from __future__ import annotations

import json
import logging
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

from omnimarket.handlers import delegation_first_choice
from omnimarket.handlers.adapter_sqlite_existing_read import connect_existing_for_read
from omnimarket.handlers.routing.byok_provider_backends import (
    BYOK_MODEL_UNRESOLVED,
    resolve_byok_provider_backend,
)
from omnimarket.handlers.routing.local_byok_route import server_of
from omnimarket.inference.local_byok_credential_adapter import (
    LOCAL_CREDENTIAL_MODEL_TABLE,
    LOCAL_CREDENTIAL_TABLE,
    local_model_tests_path,
    registered_local_byok_providers,
    resolve_local_byok_credential_plan,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_usage import (
    ModelTuiModelTest,
    ModelTuiUsage,
)
from omnimarket.projection.sqlite_metering_reader import default_metering_db_path

_LOG = logging.getLogger(__name__)

#: How `ps -o lstart` writes the start of the dashboard process.
_LSTART = "%a %b %d %H:%M:%S %Y"


def _when(value: object) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def _tests(
    path: Path,
) -> tuple[dict[str, datetime], dict[str, ModelTuiModelTest]]:
    """The last test time of each provider, and each tested model's record: by its
    name, and by its server too when the record names one."""
    if not path.is_file():
        return {}, {}
    saved = json.loads(path.read_text(encoding="utf-8"))
    records = [
        record
        for value in saved.values()
        for record in (value if isinstance(value, list) else [value])
        if isinstance(record, dict) and record.get("provider")
    ]
    providers: dict[str, datetime] = {}
    models: dict[str, ModelTuiModelTest] = {}
    for record in sorted(records, key=lambda r: str(r.get("tested_at"))):
        provider, when = str(record["provider"]), _when(record.get("tested_at"))
        if when is not None:
            providers[provider] = when
        if record.get("model"):
            name = f"{provider}\t{record['model']}"
            server = server_of(str(record.get("endpoint") or "")) or None
            for key in (name, f"{name}\t{server}") if server else (name,):
                duration = record.get("duration_ms")
                earlier = models.get(key)
                if "status" not in record and earlier is not None:
                    duration = earlier.duration_ms  # a throttled try measured nothing
                models[key] = ModelTuiModelTest(
                    tested_at=when,
                    duration_ms=duration if isinstance(duration, int) else None,
                    server=server,
                )
    return providers, models


def _dashboard_since(record: Path) -> datetime | None:
    if not record.is_file():
        return None
    stamp = json.loads(record.read_text(encoding="utf-8")).get("process_stamp")
    try:
        return datetime.strptime(str(stamp).strip(), _LSTART).astimezone()
    except ValueError:
        return None


def _key_table_ready(db: Path) -> bool:
    """Whether reading the router's list would leave the store as it is. The
    router creates and migrates its key tables on open; this page writes nothing."""
    if not db.is_file():
        return True
    with closing(connect_existing_for_read(db)) as conn:
        columns = {
            str(row[1])
            for row in conn.execute(f"PRAGMA table_info({LOCAL_CREDENTIAL_TABLE})")
        }
        listed = conn.execute(
            f"PRAGMA table_info({LOCAL_CREDENTIAL_MODEL_TABLE})"
        ).fetchall()
    return {"plan", "model", "model_chosen_by"} <= columns and bool(listed)


def _delegation_routes(db: Path) -> tuple[tuple[str, str, str], ...]:
    """The selected models in the order delegation tries them, from the router's
    own list, so the pages never rebuild its rules: (key provider, model id,
    endpoint). The provider is "" for a server or a named connection."""
    if not _key_table_ready(db):
        return ()
    routes = delegation_first_choice.selected_model_routes(
        "code_generation", db_path=db
    )
    keys: dict[str, str] = {}
    if routes and db.is_file():
        for provider in registered_local_byok_providers(db_path=db):
            plan = resolve_local_byok_credential_plan(provider, db_path=db)
            byok = resolve_byok_provider_backend(provider, plan=plan)
            if byok is not None:
                keys[byok.backend_id] = provider
    return tuple(
        (keys.get(route.backend_id, ""), route.model_id, route.endpoint_ref)
        for route in routes
        if route.model_id and route.model_id != BYOK_MODEL_UNRESOLVED
    )


def read_usage(
    db_path: Path | None = None,
    *,
    tests_path: Path | None = None,
    dashboard_record: Path | None = None,
) -> ModelTuiUsage:
    """What this machine knows of its models. A part that cannot be read stays empty."""
    db = db_path or default_metering_db_path()
    found: dict[str, Any] = {}

    def part(name: str, read: Any) -> None:
        try:
            read()
        except Exception as error:  # one unreadable source blanks only itself
            _LOG.warning("usage %s could not be read: %r", name, error)

    def tests() -> None:
        path = tests_path or local_model_tests_path()
        found["tested_at"], found["tests"] = _tests(path)

    def dashboard() -> None:
        if dashboard_record is not None:
            found["dashboard_since"] = _dashboard_since(dashboard_record)

    def order() -> None:
        routes = _delegation_routes(db)
        found["routes"] = routes
        found["order"] = tuple(model for _, model, _ in routes)

    part("order", order)
    part("tests", tests)
    part("dashboard", dashboard)
    return ModelTuiUsage(**found)
