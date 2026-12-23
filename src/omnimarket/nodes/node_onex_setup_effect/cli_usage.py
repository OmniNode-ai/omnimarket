# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the numbers the D+ pages show, from what the runtime already records
(OMN-26620 AC26).

Every figure comes from an existing reader: the stored daily metering rows
(``onex metering --day``), the delegation store, the saved model tests and the
dashboard's process record. Nothing is computed that a reader does not give,
and nothing is written. What cannot be read is left unmeasured.
"""

from __future__ import annotations

import json
import logging
from contextlib import closing
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from omnibase_core.enums.enum_delegation_terminal_failure_cause import (
    EnumDelegationTerminalFailureCause,
)

from omnimarket.cli.cli_metering import check_row_current, read_served_row, row_payload
from omnimarket.handlers import delegation_first_choice
from omnimarket.handlers.adapter_sqlite_existing_read import connect_existing_for_read
from omnimarket.handlers.model_failure_words import NOT_ASKED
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
from omnimarket.inference.provider_response_error import IN_BODY_ERROR_MESSAGE_PREFIX
from omnimarket.local_deployment.tenant_identity import (
    LocalTenantIdentityError,
    require_local_tenant_identity,
)
from omnimarket.nodes.node_metering_summary_compute import (
    HandlerMeteringSummary,
    ModelMeteringSummaryRequest,
    ModelMeteringWindow,
)
from omnimarket.nodes.node_metering_tenant_records_effect import read_tenant_records
from omnimarket.nodes.node_onex_setup_effect.cli_history import (
    attempts_column,
    caller_lane_column,
    customer_rows,
    optional_event_columns,
    read_history,
    returned_to_claude,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_usage import (
    ModelTuiDay,
    ModelTuiModelTest,
    ModelTuiModelUse,
    ModelTuiTask,
    ModelTuiUsage,
)
from omnimarket.nodes.node_projection_metering_summary.baseline import resolve_baseline
from omnimarket.nodes.node_projection_metering_summary.newest_baseline import (
    served_baseline,
)
from omnimarket.projection.sqlite_metering_reader import default_metering_db_path

_LOG = logging.getLogger(__name__)

#: The days a chart covers, today last.
DAYS = 7
#: The recent tasks the Delegation page lists.
RECENT = 5
#: The cause of a task that was refused before any model was asked.
_NEVER_SENT = EnumDelegationTerminalFailureCause.REFUSED_BEFORE_DISPATCH.value
#: The cause of a task given back to its caller. With no try kept, delegation had no
#: model it could ask, as when the only one failed its last test.
_GIVEN_BACK = EnumDelegationTerminalFailureCause.RETURNED_TO_CALLER.value
#: How `ps -o lstart` writes the start of the dashboard process.
_LSTART = "%a %b %d %H:%M:%S %Y"


def _money(value: object) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def _count(*values: object) -> int | None:
    if any(not isinstance(v, int) for v in values):
        return None
    return sum(v for v in values if isinstance(v, int))


def _model_use(row: dict[str, Any]) -> ModelTuiModelUse:
    return ModelTuiModelUse(
        model=str(row.get("model") or ""),
        tasks=int(row.get("runs") or 0),
        measured_tasks=row.get("runs_measured"),
        tokens=_count(row.get("tokens_in"), row.get("tokens_out")),
        spent_usd=_money(row.get("spend_usd")),
        saved_usd=_money(row.get("savings_usd")),
    )


def _no_model_asked(cause: object, tries: object) -> bool:
    """Whether a task ended before any model was asked (OMN-26620 AC188): it was
    refused, it was given back with no try, or no server it tried answered.
    ``tries`` is the stored JSON list; without one the store does not say."""
    if cause == _NEVER_SENT:
        return True
    try:
        made = json.loads(str(tries))
    except ValueError:
        return False
    if not cause or not isinstance(made, list):
        return False
    if not made:
        return cause == _GIVEN_BACK
    tried = [one if isinstance(one, dict) else {} for one in made]
    # A try was answered when it has an HTTP status, or when the provider's error came
    # inside a normal reply: what the text says then is the server's own.
    return all(
        one.get("http_status") is None
        and not (said := str(one.get("error_message"))).startswith(
            IN_BODY_ERROR_MESSAGE_PREFIX
        )
        and any(words in said for words in NOT_ASKED)
        for one in tried
    )


def _never_sent(db: Path, today: date) -> frozenset[str]:
    """The tasks of the chart's days that ended before any model was asked."""
    # A stamp's date part is at most a day away from the same instant in UTC.
    first = (today - timedelta(days=DAYS)).isoformat()
    with closing(connect_existing_for_read(db)) as store:
        rows = store.execute(
            f"select correlation_id, terminal_failure_cause, {attempts_column(store)}"
            " from delegation_events where terminal_failure_cause is not null"
            " and substr(created_at, 1, 10) >= ?",
            (first,),
        )
        return frozenset(str(task) for task, *how in rows if _no_model_asked(*how))


def _day(db: Path, tenant: str, day: date, never_sent: frozenset[str]) -> ModelTuiDay:
    """One local day, midnight to midnight in the machine's own zone (OMN-26620
    Amendment 23 items 7 and f9): the stored row when it is current and the local day
    is the UTC day; any other day is summed from the per-task records between the two
    local midnights, so every bar carries tasks, tokens and cost whatever the zone. A
    day with a task that was never sent is summed too: its stored row counts that
    task (AC188)."""
    first = datetime.combine(day, time.min).astimezone()
    after = datetime.combine(day + timedelta(days=1), time.min).astimezone()
    start = day.isoformat()
    baseline = served_baseline(None, db, tenant, "day", start)
    recorded = read_tenant_records(tenant, db, first, after)
    runs = tuple(r for r in recorded if r.correlation_id not in never_sent)
    utc_day = first.utcoffset() == timedelta(0) and after - first == timedelta(days=1)
    if utc_day and len(runs) == len(recorded):
        # The stored UTC-day row is this local day exactly: it is used as it always
        # was, and a missing or stale row stays "not totalled yet".
        row = read_served_row(db, tenant, "day", start, baseline)
        refusal = check_row_current(
            db,
            row,
            tenant_id=tenant,
            window_kind="day",
            window_start=start,
            baseline_model=baseline,
        )
        if row is not None and refusal is None:
            return _stored_day(day, row_payload(row))
        if runs:
            return ModelTuiDay(day=day, tasks=len(runs), untotalled=len(runs))
    if not runs:
        return ModelTuiDay(
            day=day, tasks=0, tokens=0, spent_usd=Decimal(0), saved_usd=Decimal(0)
        )
    summary = HandlerMeteringSummary().handle(
        ModelMeteringSummaryRequest(
            window=ModelMeteringWindow(label="day", start=first, end=after),
            records=runs,
            baseline=resolve_baseline(baseline),
            top_models=max(1, len(runs)),
        )
    )
    return _stored_day(day, summary.model_dump(mode="json", exclude={"by_run"}))


def _stored_day(day: date, payload: dict[str, Any]) -> ModelTuiDay:
    return ModelTuiDay(
        day=day,
        tasks=int(payload.get("runs_total") or 0),
        tokens=_count(payload.get("tokens_in"), payload.get("tokens_out")),
        spent_usd=_money(payload.get("spend_usd")),
        saved_usd=_money(payload.get("savings_usd")),
        by_model=tuple(_model_use(m) for m in payload.get("by_model") or ()),
        unknown_spend=int(payload.get("runs_unknown_spend") or 0),
        unknown_tokens=int(payload.get("runs_unknown_tokens") or 0),
    )


def _days(db: Path, today: date) -> tuple[ModelTuiDay, ...]:
    tenant = str(require_local_tenant_identity(db_path=db))
    never_sent = _never_sent(db, today)
    return tuple(
        _day(db, tenant, today - timedelta(days=back), never_sent)
        for back in range(DAYS - 1, -1, -1)
    )


def _today(db: Path, midnight: datetime) -> tuple[int, int, int, int]:
    """Tasks since ``midnight``, the person's own local midnight (OMN-26620
    AC143): the tasks models handled, the recorded handoffs to Claude, the
    failures that stayed failures, and how many of the handoffs no model was
    asked. A task that was never sent is no failure (AC188). The stamps are read
    as instants, so the UTC date never decides which day a task belongs to."""
    handled = kept = failed = unsent = 0
    # A stamp's date part is at most a day away from the same instant in UTC.
    coarse = (midnight.astimezone(UTC) - timedelta(days=1)).date().isoformat()
    with closing(connect_existing_for_read(db)) as store:
        _, caller_column = optional_event_columns(store)
        lane_column = caller_lane_column(store)
        for created, cause, tries, caller, lane in store.execute(
            f"select created_at, terminal_failure_cause, {attempts_column(store)},"
            f" {caller_column}, {lane_column} from delegation_events"
            f" where substr(created_at, 1, 10) >= ? and {customer_rows(store)}",
            (coarse,),
        ):
            at = _when(created)
            if at is None:
                continue
            if at.tzinfo is None:  # the store writes UTC
                at = at.replace(tzinfo=UTC)
            if at < midnight:
                continue
            if not cause:
                handled += 1
            elif returned_to_claude(cause, caller, lane):
                kept += 1
                unsent += _no_model_asked(cause, tries)
            elif not _no_model_asked(cause, tries):
                failed += 1
    return handled, kept, failed, unsent


def _recent(db: Path) -> tuple[ModelTuiTask, ...]:
    return tuple(
        ModelTuiTask(
            at=task.at,
            title=task.title,
            model=task.model,
            ok=task.ok,
            cost_usd=_money(task.cost_usd),
            returned_to_claude=task.returned_to_claude,
            saved_usd=_money(task.saved_usd),
        )
        for task in read_history(db)[:RECENT]
    )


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


#: The reads of the recorded tasks: one that fails is a failed read, not an empty one.
_TASK_PARTS = frozenset({"history", "today", "days"})


def read_usage(
    db_path: Path | None = None,
    *,
    tests_path: Path | None = None,
    dashboard_record: Path | None = None,
    now: datetime | None = None,
) -> ModelTuiUsage:
    """What this machine has measured. A part that cannot be read stays empty."""
    db = db_path or default_metering_db_path()
    today = (now or datetime.now(UTC)).astimezone().date()  # the machine's own day
    found: dict[str, Any] = {}
    broken: list[str] = []

    def part(name: str, read: Any) -> None:
        try:
            read()
        except LocalTenantIdentityError:  # nothing has been recorded here yet
            pass
        except Exception as error:  # one unreadable source blanks only itself
            _LOG.warning("usage %s could not be read: %r", name, error)
            # A store with no task table yet has recorded nothing.
            if name in _TASK_PARTS and "no such table" not in str(error):
                broken.append(name)

    def history() -> None:
        found["recent"] = _recent(db)

    def counts() -> None:
        local = (now or datetime.now(UTC)).astimezone()  # the machine's own zone
        midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
        (
            found["handled_today"],
            found["kept_today"],
            found["failed_today"],
            found["unsent_today"],
        ) = _today(db, midnight)

    def days() -> None:
        found["days"] = _days(db, today)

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
    if db.is_file():
        part("history", history)
        part("today", counts)
        part("days", days)
    part("tests", tests)
    part("dashboard", dashboard)
    return ModelTuiUsage(**found, unreadable=bool(broken))
