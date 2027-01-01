# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One 17a cycle: read the sources, judge the lab, alarm, fold the receipts, build and write the simple floor (OMN-19998).

Each node this cycle runs emits a start, then a success with counters or a typed failure (the emission contract).
The reads are written beside the document so a checker can feed the same reads to the compute node and compare.
The error receipt is kept fresh by a drill: when the newest error chain of the floor's piece is older than the
overlay's ``error_drill_after_s``, the cycle first runs one defined fault (a corrupt floor record payload) through the
real reader, and its typed failure is emitted with ``drill`` set.
"""

from __future__ import annotations

import json
import os
import urllib.request
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TypeVar
from uuid import uuid4

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.handlers.cycle_interrupt import CycleInterrupted, interruptible
from omnimarket.handlers.emission_sink import (
    JsonlEmissionSink,
    ProtocolEmissionSink,
)
from omnimarket.handlers.floor_projection import (
    emissions_from_payload,
    load_bundle,
    merge_emissions,
    owners_from_payload,
    projection_payload,
)
from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    find_node_overlay,
    load_structured_overlay,
)
from omnimarket.models.floor_17a import (
    ModelAlarmOverlay,
    ModelAlarmState,
    ModelCanaryStatus,
    ModelFloorAlarmLine,
    ModelFloorHealthLine,
    ModelFloorJobs,
    ModelFloorMergedToday,
    ModelFloorReceiptInput,
    ModelFloorReceipts,
    ModelFloorSimple,
    ModelFloorSimpleInput,
    ModelFloorSimpleOverlay,
    ModelFloorSimpleTickRequest,
    ModelFloorSimpleTickResult,
    ModelGoalScope,
    ModelJoinChains,
    ModelJoinEnd,
    ModelLabSourceRead,
    ModelLabStateAlarmRequest,
    ModelLabStateInput,
    ModelLabStateOutput,
    ModelLabStateOverlay,
    ModelNodeEmission,
    ModelOutsideGoal,
    ModelPieceChains,
    ModelReadingRow,
)
from omnimarket.models.floor_17a.model_customer_health import (
    ModelCustomerHealthOverlay,
    ModelCustomerHealthRequest,
    ModelHealthReadingIn,
)
from omnimarket.models.floor_17a.model_mvp_launch import (
    ModelMvpLaunchBlock,
    ModelMvpLaunchOverlay,
    ModelMvpLaunchRequest,
)
from omnimarket.models.model_reading import ModelLedgerEvidenceRow
from omnimarket.nodes.node_floor_emission_compute.handlers.handler_floor_receipt import (
    HandlerFloorReceipt,
)
from omnimarket.nodes.node_floor_simple_compute.handlers.handler_floor_simple import (
    HandlerFloorSimple,
)
from omnimarket.nodes.node_floor_simple_compute.handlers.handler_lab_state import (
    HandlerLabState,
)
from omnimarket.nodes.node_floor_simple_effect.handlers.abandoned_starts import (
    abandoned_starts,
)
from omnimarket.nodes.node_floor_simple_effect.handlers.handoff_refusals import (
    handoff_refusals_reading,
    read_decision_tail,
)
from omnimarket.nodes.node_floor_simple_effect.handlers.integration_source import (
    read_integration,
)
from omnimarket.nodes.node_floor_simple_effect.handlers.ledger_reads import (
    ModelLedgerFloorRead,
    read_ledger_facts,
)
from omnimarket.nodes.node_floor_simple_effect.handlers.mvp_launch_sources import (
    CommandMvpRunSource,
    ProtocolMvpRunSource,
    RecordMvpRunSource,
)
from omnimarket.nodes.node_floor_simple_effect.handlers.owner_source import (
    check_owner_source,
)
from omnimarket.nodes.node_floor_simple_effect.handlers.sources import (
    FloorSourceError,
    WatcherReading,
    disk_expected_hosts,
    load_record,
    merge_lanes,
    overlay_store_events,
    parse_time,
    read_admissions,
    read_broker_lag,
    read_delegation_tickets,
    read_deploy_lag,
    read_disk,
    read_hosts,
    read_overlay_store,
    read_queue_age,
    read_runner_groups,
    read_watcher,
    record_lanes,
    record_slots,
    record_stoppages,
    work_state_from_payload,
    work_state_lanes,
    work_state_unticketed_prs,
)
from omnimarket.nodes.node_floor_simple_effect.handlers.sources_deploy_agent import (
    deploy_agent_events,
    http_fetch,
    read_deploy_agent,
    record_deploy_agent,
)
from omnimarket.nodes.node_floor_simple_effect.handlers.worklist_sources import (
    projected_in_scope_prs,
    read_worklist,
)
from omnimarket.nodes.node_lab_state_alarm_effect.handlers.canary_publisher import (
    CanaryPublishError,
    GitCanaryPublisher,
)
from omnimarket.nodes.node_lab_state_alarm_effect.handlers.channels import (
    ProtocolAlarmChannel,
    ProtocolSlackApi,
    build_channels,
)
from omnimarket.nodes.node_lab_state_alarm_effect.handlers.handler_lab_state_alarm import (
    HandlerLabStateAlarm,
)
from omnimarket.nodes.node_lab_state_alarm_effect.handlers.slack_api import (
    build_slack_api,
)
from omnimarket.nodes.node_product_floor_verdict_compute.handlers.handler_customer_health import (
    HandlerCustomerHealth,
)
from omnimarket.nodes.node_product_floor_verdict_compute.handlers.handler_mvp_launch import (
    HandlerMvpLaunch,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    LedgerRouteError,
    build_row_source,
    read_queries,
)
from omnimarket.nodes.node_reading_writer_effect.overlay import (
    ModelCommandLedgerReadRoute,
    ModelFileLedgerReadRoute,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ModelLedgerQuery,
    ModelLedgerRead,
    ProtocolLedgerBatchRowSource,
    ProtocolLedgerRowSource,
)

NODE_NAME = "node_floor_simple_effect"
EMIT_CYCLE = "node_floor_simple_effect:run_floor_simple_cycle"
NODE_DIR = Path(__file__).resolve().parents[1]
OWN_CONTRACT = NODE_DIR / "contract.yaml"
T = TypeVar("T")


# Ledger windows read at once by a batch read. Measured on a lab host: 16 day windows took 13.0 s one at a time, 3.2 s with
# 8 at once and 3.4 s with 16.
_LEDGER_READS_AT_ONCE = 8
# The window one read asks for: a day for a query over every lane, whose answer passes the node's size bound in far less,
# and longer for one lane's rows, so that a long lookback does not cost a command a day.
_ALL_LANES_WINDOW = timedelta(days=1)
_ONE_LANE_WINDOW = timedelta(days=8)


class _ConcurrentLedgerSource:
    """A row source that has no batch read, given one: the queries' day windows are read several at a time (OMN-26662).

    One read command per window, one after another, did not fit the cycle's deadline on a month of rows. Each answer
    is the one ``read`` of that query alone would give: its windows' rows oldest first and once each, or the first error.
    """

    def __init__(self, source: ProtocolLedgerRowSource, msg_term: str) -> None:
        self._source = source
        # The only query over every lane's MSG rows is the hand-off reading, which uses the rows that name the controller
        # lane. Asking for those alone keeps a day's answer near the node's size bound instead of several times over it.
        self._msg_term = msg_term

    def read(self, query: ModelLedgerQuery) -> ModelLedgerRead:
        return self.read_many((query,))[0]

    def read_many(
        self, queries: Sequence[ModelLedgerQuery]
    ) -> tuple[ModelLedgerRead, ...]:
        with ThreadPoolExecutor(max_workers=_LEDGER_READS_AT_ONCE) as pool:
            submitted = []
            for query in queries:
                if query.row_type == "MSG" and not (query.lane or query.term):
                    query = query.model_copy(update={"term": self._msg_term})
                window = _ONE_LANE_WINDOW if query.lane else _ALL_LANES_WINDOW
                pieces = []
                since = query.since
                cut = since.replace(microsecond=0) + window
                while cut < query.until.replace(microsecond=0):
                    pieces.append(
                        query.model_copy(update={"since": since, "until": cut})
                    )
                    since, cut = cut, cut + window
                pieces.append(query.model_copy(update={"since": since}))
                submitted.append(
                    [pool.submit(self._source.read, piece) for piece in pieces]
                )
            answers = []
            for futures in submitted:
                reads = [future.result() for future in futures]
                failed = next((r for r in reads if r.error is not None), None)
                rows = {row.raw: row for r in reads for row in r.rows}
                answers.append(failed or ModelLedgerRead(rows=tuple(rows.values())))
        return tuple(answers)


class ModelServeTarget(BaseModel):
    """Another serving host of the publish node's overlay: where it answers (OMN-23081)."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    serve_url: str


class ModelServeOverlay(BaseModel):
    """The facts this node reads from the publish node's overlay: where the page answers, on every serving host."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    serve_url: str
    extra_targets: tuple[ModelServeTarget, ...] = ()

    @property
    def serve_urls(self) -> tuple[str, ...]:
        """Every serving host's address, the overlay's first host first: the served page is read from the first that answers."""
        return (self.serve_url, *(t.serve_url for t in self.extra_targets))


class ModelSourcePaths(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    record_relpath: str
    work_state_projection: str
    watcher_relpath: str
    controller_state_dir_env: str
    controller_state_dir_fallback: str
    controller_admissions_name: str
    owner_map_projection: str
    controller_admissions_tail_bytes: int
    # The controller's decision journal (OMN-23242): the merge deferrals of handed-off pull requests are counted from its tail.
    controller_decisions_name: str = "decisions.jsonl"
    controller_decisions_tail_bytes: int = 8388608
    friction_report_relpath: str
    runner_fleet_relpath: str
    lab_alarm_runs_relpath: str
    broker_lag_runs_relpath: str
    broker_lag_condition: str
    projection_reads_relpath: str
    overlay_store_projection: str
    emissions_projection: str
    # The integration projection (OMN-23899); ``None`` is a contract that names none and the cycle reads none.
    integration_projection: str | None = None
    deploy_agent_relpath: str
    readings_relpath: str
    harness_result_relpath: str
    harness_piece: int
    remote_lane_dir_env: str
    remote_lane_dir_fallback: str
    pool_receipt: str


class ModelOverlayRef(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    overlay_id: str
    file_env: str


class ModelOutputPaths(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    relpath: str
    reads_relpath: str


class ModelStatePaths(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    dir_relpath: str
    emissions: str
    alarm_state: str
    history: str
    history_keep_minutes: int
    emission_window_hours: int
    canary_clone: str


class ModelAbandonedPieceChains(BaseModel):
    """The chains of one other piece whose starts this node closes when no process can still close them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    piece: int = Field(ge=1, le=18)
    nodes: tuple[str, ...] = Field(min_length=1)


class ModelMvpLaunchRuntime(BaseModel):
    """The MVP launch block (OMN-23205): its overlay and the command route its run histories are read through."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    overlay: ModelOverlayRef
    command_env: str = Field(min_length=1)
    timeout_seconds: int = Field(gt=0)
    # The scheduled read the command route answers from (a step of the floor publish) and the launch candidate manifest file.
    onex_relpath: str = Field(min_length=1)
    reads_relpath: str = Field(min_length=1)
    candidate_relpath: str = Field(min_length=1)
    read_timeout_seconds: int = Field(gt=0)
    stage_deadline_seconds: int = Field(gt=0)
    refresh_seconds: int = Field(gt=0)
    reads_max_age_seconds: int = Field(gt=0)


class ModelFloorSimpleRuntime(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    home_env: str
    floor_overlay: ModelOverlayRef
    lab_overlay: ModelOverlayRef
    alarm_overlay: ModelOverlayRef
    # The customer health line's overlay (OMN-22923, 17b): which pieces make up the customer path and the line's own bound.
    health_overlay: ModelOverlayRef
    mvp_launch: ModelMvpLaunchRuntime
    goal_scope_overlay: ModelOverlayRef
    serve_overlay: ModelOverlayRef
    served_record_name: str
    served_fetch_timeout_seconds: int
    cycle_deadline_seconds: int
    # A start older than this with no terminal is closed by the next cycle with a typed failure (OMN-22864).
    abandon_after_seconds: int = Field(gt=0)
    abandon_chains: tuple[str, ...] = ()
    # Starts of nodes of other pieces that a publish step runs and a kill can strand (OMN-23230), closed the same way.
    abandon_other_pieces: tuple[ModelAbandonedPieceChains, ...] = ()
    # The chains of this node that a join reads (the cycle and its steps); the chains it emits per lab source row are not
    # among them, because no downstream piece can answer a row that reads a bad value.
    pipeline_chains: tuple[str, ...] = Field(min_length=1)
    # The joins that end at a node of this node's own piece, because no node downstream can emit a typed refusal for them
    # (OMN-22864). Each names a node among ``pipeline_chains``.
    join_ends: tuple[ModelJoinEnd, ...] = ()
    # The joins that read only some nodes of their two pieces (OMN-23083): the node of a piece that runs its own pipeline, with
    # nothing downstream to answer it, is left out of the join that would demand an answer.
    join_chains: tuple[ModelJoinChains, ...] = ()
    # The hours the front page counts ended and claimed jobs over (OMN-26662).
    jobs_window_hours: int = Field(gt=0)
    # Where the ledger's rows are read from: the go for rebuild pieces and the events of pieces that write rows.
    ledger: ModelFileLedgerReadRoute | ModelCommandLedgerReadRoute = Field(
        discriminator="route"
    )
    sources: ModelSourcePaths
    output: ModelOutputPaths
    state: ModelStatePaths

    @model_validator(mode="after")
    def _join_ends_are_pipeline_chains(self) -> ModelFloorSimpleRuntime:
        for end in self.join_ends:
            if end.node not in self.pipeline_chains:
                raise ValueError(
                    f"join {end.join} ends at {end.node}, which is not among pipeline_chains"
                )
        return self


def load_runtime(contract_path: Path = OWN_CONTRACT) -> ModelFloorSimpleRuntime:
    raw = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    return ModelFloorSimpleRuntime.model_validate(raw["runtime"])


def write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def fetch_served_alarm_ids(url: str, timeout: int) -> set[str] | None:
    """The alarm ids the served floor record carries, or ``None`` when the page cannot be read."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            body = json.loads(response.read())
        return {str(a["alarm_id"]) for a in body.get("alarms", [])}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def fetch_served_times(
    url: str, timeout: int
) -> tuple[datetime | None, datetime | None] | None:
    """What the served floor page says about itself: when it was generated and the alarm heartbeat. ``None`` if unread."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            body = json.loads(response.read())
        generated = parse_time(body["generated_at"])
        beat = body.get("alarm_heartbeat_at")
        return generated, parse_time(beat) if beat else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


class HandlerFloorSimpleTick:
    """The cycle. Everything outside the process (the clock, the sink, the channels, the served read-back) is injected."""

    def __init__(
        self,
        *,
        sink: ProtocolEmissionSink | None = None,
        channels: Mapping[str, ProtocolAlarmChannel] | None = None,
        served_alarm_ids: Callable[[], set[str] | None] | None = None,
        clock: Callable[[], datetime] | None = None,
        slack_apis: Mapping[str, ProtocolSlackApi] | None = None,
        canary_publisher: Callable[[ModelCanaryStatus], None] | None = None,
        served_times: Callable[[], tuple[datetime | None, datetime | None] | None]
        | None = None,
        deploy_agent_fetch: Callable[[str], Mapping[str, Any] | None] | None = None,
        ledger_source: ProtocolLedgerRowSource | None = None,
        mvp_source: ProtocolMvpRunSource | None = None,
    ) -> None:
        self._mvp_source = mvp_source
        self._ledger_source = ledger_source
        self._deploy_agent_fetch = deploy_agent_fetch
        self._sink = sink
        self._channels = channels
        self._served = served_alarm_ids
        self._clock = clock or (lambda: datetime.now(UTC))
        self._slack_apis = slack_apis
        self._canary_publisher = canary_publisher
        self._served_times = served_times

    def handle(
        self, request: ModelFloorSimpleTickRequest
    ) -> ModelFloorSimpleTickResult:
        """The dispatch entry point the contract's ``run_floor_simple_cycle`` operation binds to."""
        return self.run(request)

    def run(
        self,
        request: ModelFloorSimpleTickRequest,
        *,
        environ: Mapping[str, str] | None = None,
    ) -> ModelFloorSimpleTickResult:
        env = os.environ if environ is None else environ
        rt = load_runtime()
        home_value = (request.home or env.get(rt.home_env, "")).strip()
        if not home_value:
            raise NodeOverlayError(
                f"{rt.home_env} is not set (fail fast, no default): export it or pass --omni-home"
            )
        home = Path(home_value)
        floor_ov = load_structured_overlay(
            rt.floor_overlay.overlay_id,
            ModelFloorSimpleOverlay,
            env,
            file_env=rt.floor_overlay.file_env,
        )
        alarm_ov = load_structured_overlay(
            rt.alarm_overlay.overlay_id,
            ModelAlarmOverlay,
            env,
            file_env=rt.alarm_overlay.file_env,
        )
        state_dir = home / rt.state.dir_relpath
        sink = self._sink or JsonlEmissionSink(state_dir / rt.state.emissions)
        piece = floor_ov.rebuild.lab_state_piece
        cid = uuid4().hex
        drill = request.drill_error
        emitted = 0

        def emit(node: str, phase: str, now: datetime, **extra: Any) -> None:
            nonlocal emitted
            emitted += 1
            sink.emit(
                ModelNodeEmission.model_validate(
                    {
                        "node": node,
                        "piece": piece,
                        "correlation_id": extra.pop("cid", cid),
                        "phase": phase,
                        "emitted_at": now,
                        "backend": "real",
                        "drill": extra.pop("drill", drill),
                        "origin": "probe",
                        **extra,
                    }
                )
            )

        def step(
            node: str,
            body: Callable[[], T],
            counters: Callable[[T], dict[str, int]],
            *,
            cid_override: str | None = None,
            is_drill: bool | None = None,
        ) -> T:
            extra: dict[str, Any] = {}
            if cid_override is not None:
                extra["cid"] = cid_override
            if is_drill is not None:
                extra["drill"] = is_drill
            emit(node, "start", self._clock(), **extra)
            try:
                result = body()
            except FloorSourceError as exc:
                emit(
                    node,
                    "failure",
                    self._clock(),
                    failure_code=exc.code,
                    failure_detail=exc.detail[:300],
                    **extra,
                )
                raise
            except Exception as exc:
                code = f"unexpected_{type(exc).__name__}"
                emit(
                    node,
                    "failure",
                    self._clock(),
                    failure_code=code,
                    failure_detail=str(exc)[:300],
                    **extra,
                )
                raise FloorSourceError(code, str(exc)) from exc
            except CycleInterrupted as exc:
                emit(
                    node,
                    "failure",
                    self._clock(),
                    failure_code=exc.code,
                    failure_detail=exc.detail[:300],
                    **extra,
                )
                raise
            except KeyboardInterrupt:
                emit(
                    node,
                    "failure",
                    self._clock(),
                    failure_code="interrupted",
                    failure_detail="KeyboardInterrupt",
                    **extra,
                )
                raise
            emit(node, "success", self._clock(), counters=counters(result), **extra)
            return result

        started = self._clock()
        emit(EMIT_CYCLE, "start", started)

        def conclude(code: str, detail: str) -> None:
            emit(
                EMIT_CYCLE,
                "failure",
                self._clock(),
                failure_code=code,
                failure_detail=detail[:300],
            )

        # From the cycle's start every way out ends in a success or a typed failure: a refused overlay, an error outside
        # a step, a termination signal and the cycle's own deadline each close the start that was emitted.
        try:
            with interruptible(rt.cycle_deadline_seconds):
                return self._started_cycle(
                    rt,
                    env,
                    floor_ov,
                    alarm_ov,
                    home,
                    sink,
                    step,
                    emit,
                    cid,
                    started,
                    request,
                    lambda: emitted,
                )
        except NodeOverlayError as exc:
            conclude("overlay_refused", str(exc))
            raise
        except CycleInterrupted as exc:
            conclude(exc.code, exc.detail)
            raise
        except KeyboardInterrupt:
            conclude("interrupted", "KeyboardInterrupt")
            raise
        except Exception as exc:
            code = f"unexpected_{type(exc).__name__}"
            conclude(code, str(exc))
            return ModelFloorSimpleTickResult(
                ok=False,
                correlation_id=cid,
                generated_at=started,
                output=None,
                level=None,
                red_rule=None,
                failure_code=code,
                failure_detail=str(exc),
                emitted=emitted,
            )

    def _started_cycle(
        self,
        rt: ModelFloorSimpleRuntime,
        env: Mapping[str, str],
        floor_ov: ModelFloorSimpleOverlay,
        alarm_ov: ModelAlarmOverlay,
        home: Path,
        sink: ProtocolEmissionSink,
        step: Callable[..., Any],
        emit: Callable[..., None],
        cid: str,
        started: datetime,
        request: ModelFloorSimpleTickRequest,
        emitted: Callable[[], int],
    ) -> ModelFloorSimpleTickResult:
        # A start an earlier process left open (killed, restarted, crashed) gets its typed failure here, before this cycle's work.
        abandoned = self._close_abandoned(rt, floor_ov, sink)
        if request.canary_only:
            return self._canary_only(
                rt, env, alarm_ov, home, step, emit, cid, started, emitted
            )
        lab_ov = load_structured_overlay(
            rt.lab_overlay.overlay_id,
            ModelLabStateOverlay,
            env,
            file_env=rt.lab_overlay.file_env,
        )
        if lab_ov.owner_source is not None:
            floor_path = self._floor_overlay_path(rt, env)
            if floor_path is not None:
                check_owner_source(floor_path, lab_ov.owner_source)
        goal_scope = self._load_goal_scope(rt, env)
        try:
            doc, canary = self._cycle(
                rt,
                home,
                env,
                floor_ov,
                lab_ov,
                alarm_ov,
                goal_scope,
                sink,
                step,
                request,
            )
        except FloorSourceError as exc:
            emit(
                EMIT_CYCLE,
                "failure",
                self._clock(),
                failure_code=exc.code,
                failure_detail=exc.detail[:300],
            )
            return ModelFloorSimpleTickResult(
                ok=False,
                correlation_id=cid,
                generated_at=started,
                output=None,
                level=None,
                red_rule=None,
                failure_code=exc.code,
                failure_detail=exc.detail,
                emitted=emitted(),
            )
        emit(
            EMIT_CYCLE,
            "success",
            self._clock(),
            counters={
                "causes": len(doc.causes),
                "pieces": len(doc.pieces),
                "lab_sources": len(doc.lab_state),
                "red_rule_violations": len(doc.red_rule.violations),
                "abandoned_closed": abandoned,
            },
        )
        return ModelFloorSimpleTickResult(
            ok=True,
            correlation_id=cid,
            generated_at=doc.generated_at,
            output=str(home / rt.output.relpath),
            level=doc.level,
            red_rule=doc.red_rule.state,
            emitted=emitted(),
            canary=canary,
        )

    @staticmethod
    def _floor_overlay_path(
        rt: ModelFloorSimpleRuntime, env: Mapping[str, str]
    ) -> Path | None:
        """The file the floor overlay was loaded from, found the way ``load_structured_overlay`` finds it."""
        pinned = env.get(rt.floor_overlay.file_env, "").strip()
        return (
            Path(pinned)
            if pinned
            else find_node_overlay(rt.floor_overlay.overlay_id, env)
        )

    def _close_abandoned(
        self,
        rt: ModelFloorSimpleRuntime,
        floor_ov: ModelFloorSimpleOverlay,
        sink: ProtocolEmissionSink,
    ) -> int:
        """Close each start of this node's pipeline chains that no process can still close; the count of closures."""
        now = self._clock()
        journal = sink.read(now - timedelta(hours=rt.state.emission_window_hours))
        closing = [
            *abandoned_starts(
                journal,
                now=now,
                abandon_after_s=rt.abandon_after_seconds,
                piece=floor_ov.rebuild.lab_state_piece,
                nodes=frozenset((*rt.pipeline_chains, *rt.abandon_chains)),
            ),
            *(
                event
                for other in rt.abandon_other_pieces
                for event in abandoned_starts(
                    journal,
                    now=now,
                    abandon_after_s=rt.abandon_after_seconds,
                    piece=other.piece,
                    nodes=frozenset(other.nodes),
                )
            ),
        ]
        for event in closing:
            sink.emit(event)
        return len(closing)

    def _canary_only(
        self,
        rt: ModelFloorSimpleRuntime,
        env: Mapping[str, str],
        alarm_ov: ModelAlarmOverlay,
        home: Path,
        step: Callable[..., Any],
        emit: Callable[..., None],
        cid: str,
        started: datetime,
        emitted: Callable[[], int],
    ) -> ModelFloorSimpleTickResult:
        """Publish the canary status from the page as it is served now; the publish node runs this after the page copy."""
        canary = self._publish_canary(rt, env, alarm_ov, home, step, skip=False)
        # An alarm overlay that declares no canary block is a host with no hosted canary: the publish step has nothing to
        # publish and says so in its success counters, and the hosted canary reads the silence if one watches this host.
        ok = canary in ("published", "not_configured")
        if ok:
            emit(
                EMIT_CYCLE,
                "success",
                self._clock(),
                counters={f"canary_{canary}": 1},
            )
        else:
            emit(
                EMIT_CYCLE,
                "failure",
                self._clock(),
                failure_code=f"canary_{canary}",
                failure_detail=f"the canary status was not published: {canary}",
            )
        return ModelFloorSimpleTickResult(
            ok=ok,
            correlation_id=cid,
            generated_at=started,
            output=None,
            level=None,
            red_rule=None,
            failure_code=None if ok else f"canary_{canary}",
            failure_detail=""
            if ok
            else f"the canary status was not published: {canary}",
            emitted=emitted(),
            canary=canary,
        )

    @staticmethod
    def _load_goal_scope(
        rt: ModelFloorSimpleRuntime, env: Mapping[str, str]
    ) -> ModelGoalScope | None:
        """The landing goal's scope, or ``None`` when it cannot be read: an unread scope puts nothing in scope."""
        try:
            return load_structured_overlay(
                rt.goal_scope_overlay.overlay_id,
                ModelGoalScope,
                env,
                file_env=rt.goal_scope_overlay.file_env,
            )
        except NodeOverlayError:
            return None

    # ----------------------------------------------------------------------------------------------------------------

    def _cycle(
        self,
        rt: ModelFloorSimpleRuntime,
        home: Path,
        env: Mapping[str, str],
        floor_ov: ModelFloorSimpleOverlay,
        lab_ov: ModelLabStateOverlay,
        alarm_ov: ModelAlarmOverlay,
        goal_scope: ModelGoalScope | None,
        sink: ProtocolEmissionSink,
        step: Callable[..., Any],
        request: ModelFloorSimpleTickRequest,
    ) -> tuple[ModelFloorSimple, str]:
        now = request.now or self._clock()
        state_dir = home / rt.state.dir_relpath
        piece = floor_ov.rebuild.lab_state_piece
        ledger = self._read_ledger(rt, floor_ov, env, now)
        go = ledger.facts.go_given_through if ledger.facts is not None else None
        go_pieces = ledger.facts.go_pieces if ledger.facts is not None else ()
        ledger_events = ledger.facts.events if ledger.facts is not None else ()
        # The chains the readiness rule counts as real come from the floor emissions projection on the bus (OMN-23877); the journal
        # file is read as health only. A projection that reads unknown (never published, older than its bound) holds no chain.
        emissions_read = projection_payload(
            load_bundle(home / rt.sources.projection_reads_relpath),
            rt.sources.emissions_projection,
            now,
        )
        projected = emissions_from_payload(emissions_read.payload or {})
        pre = self._receipts(
            sink, floor_ov, now, rt, go, ledger_events, go_pieces, projected
        )
        row = next(p for p in pre.pieces if p.piece == piece)
        if (
            request.drill_error
            or row.error_age_s is None
            or (row.error_age_s > floor_ov.error_drill_after_s)
        ):
            self._drill(step)
            pre = self._receipts(
                sink,
                floor_ov,
                self._clock(),
                rt,
                go,
                ledger_events,
                go_pieces,
                projected,
            )
        if request.drill_error:
            raise FloorSourceError("drill_completed", "the drill ran its defined fault")

        record_path = home / rt.sources.record_relpath
        projections = load_bundle(home / rt.sources.projection_reads_relpath)
        work_state = work_state_from_payload(
            projection_payload(
                projections, rt.sources.work_state_projection, now
            ).payload
        )
        controller_dir = Path(
            env.get(rt.sources.controller_state_dir_env, "").strip()
            or Path.home() / rt.sources.controller_state_dir_fallback
        )

        def read_all() -> tuple[
            dict[str, Any] | None, list[ModelLabSourceRead], WatcherReading | None
        ]:
            record: dict[str, Any] | None = None
            try:
                record = load_record(record_path.read_bytes())
            except OSError:
                record = None
            except FloorSourceError:
                record = None
            watcher = read_watcher(
                home / rt.sources.watcher_relpath,
                now,
                admissions=read_admissions(
                    controller_dir / rt.sources.controller_admissions_name,
                    rt.sources.controller_admissions_tail_bytes,
                ),
                excluded_classes=floor_ov.numbers.excluded_pr_classes,
                queue_classes=lab_ov.queue_age_classes,
                merge_window_minutes=floor_ov.numbers.merge_window_minutes,
                scope=goal_scope,
                conflict_states=lab_ov.conflict_merge_states,
                projected=projected_in_scope_prs(work_state),
            )
            lane_dir = Path(
                env.get(rt.sources.remote_lane_dir_env, "").strip()
                or Path.home() / rt.sources.remote_lane_dir_fallback
            )
            reads = [
                read_hosts(record, lab_ov),
                read_runner_groups(
                    home / rt.sources.runner_fleet_relpath, lab_ov, record
                ),
                read_disk(
                    lane_dir / rt.sources.pool_receipt,
                    lab_ov,
                    now,
                    disk_expected_hosts(record, lab_ov),
                ),
                read_queue_age(watcher, lab_ov),
                read_deploy_lag(record, now, lab_ov),
                read_broker_lag(
                    home / rt.sources.lab_alarm_runs_relpath,
                    lab_ov,
                    home / rt.sources.broker_lag_runs_relpath,
                    rt.sources.broker_lag_condition,
                ),
            ]
            if any(s.kind == "overlay_store" for s in lab_ov.sources):
                overlay_store = read_overlay_store(
                    projection_payload(
                        projections, rt.sources.overlay_store_projection, now
                    ),
                    lab_ov,
                    now,
                )
                reads.append(overlay_store)
                for event in overlay_store_events(
                    overlay_store, piece, self._clock(), uuid4().hex
                ):
                    sink.emit(event)
            if any(s.kind == "deploy_agent" for s in lab_ov.sources):
                deploy_path = home / rt.sources.deploy_agent_relpath
                record_deploy_agent(
                    deploy_path,
                    lab_ov,
                    self._deploy_agent_fetch
                    or http_fetch(lab_ov.deploy_agent_timeout_s),
                    now,
                )
                deploy_agent = read_deploy_agent(deploy_path, lab_ov, now)
                reads.append(deploy_agent)
                for event in deploy_agent_events(
                    deploy_agent, piece, self._clock(), uuid4().hex
                ):
                    sink.emit(event)
            if request.drill_offline is not None:
                reads = [self._planted_offline(r, request.drill_offline) for r in reads]
                if all(r.id != request.drill_offline for r in reads):
                    raise FloorSourceError(
                        "drill_unknown_source",
                        f"the lab declares no source {request.drill_offline}",
                    )
            return record, reads, watcher

        record, reads, watcher = step(
            "node_floor_simple_effect:read_sources",
            read_all,
            lambda out: {
                "sources": len(out[1]),
                "unread": sum(1 for r in out[1] if r.status == "unread"),
            },
        )
        lab: ModelLabStateOutput = step(
            "node_floor_simple_compute:compute_lab_state",
            lambda: HandlerLabState().handle(
                ModelLabStateInput(now=now, sources=lab_ov.sources, reads=tuple(reads))
            ),
            lambda out: {
                "verdicts": len(out.verdicts),
                "not_working": sum(1 for v in out.verdicts if v.state != "WORKING"),
            },
        )
        alarm_state = self._load_alarm_state(state_dir / rt.state.alarm_state)
        channels = self._channels or build_channels(
            alarm_ov.channels,
            served_alarm_ids=self._served_reader(rt, env),
            slack=self._slack_apis or self._slack_from_overlay(alarm_ov, env),
        )
        outcome = step(
            "node_lab_state_alarm_effect:alarm_lab_state",
            lambda: HandlerLabStateAlarm(channels).handle(
                ModelLabStateAlarmRequest(
                    now=now,
                    verdicts=lab.verdicts,
                    state=alarm_state,
                    overlay=alarm_ov,
                    is_test=request.drill_offline is not None,
                )
            ),
            lambda out: {
                "raised": len(out.raised),
                "escalated": len(out.escalated),
                "cleared": len(out.cleared),
                "undelivered": len(out.undelivered),
            },
        )
        write_atomic(
            state_dir / rt.state.alarm_state,
            outcome.state.model_dump_json(indent=1).encode("utf-8"),
        )
        receipts = step(
            "node_floor_emission_compute:compute_floor_receipts",
            lambda: self._receipts(
                sink, floor_ov, now, rt, go, ledger_events, go_pieces, projected
            ),
            lambda out: {
                "chains": len(out.chains),
                "findings": len(out.findings),
            },
        )
        history = self._history(state_dir / rt.state.history, now, watcher, rt)
        slots_working, slots_total, slots_unread = (
            record_slots(record) if record is not None else (None, None, ())
        )
        record_read_at = (
            parse_time(record["generated_at"]) if record is not None else None
        )
        worklist = read_worklist(
            watcher_path=home / rt.sources.watcher_relpath,
            owners=owners_from_payload(
                projection_payload(
                    projections, rt.sources.owner_map_projection, now
                ).payload
            ),
            projection=work_state,
            scope=goal_scope,
            overlay=floor_ov.worklist,
            excluded_classes=floor_ov.numbers.excluded_pr_classes,
            conflict_states=lab_ov.conflict_merge_states,
            now=now,
        )
        delegation_spec = floor_ov.causes.delegation_idle
        delegation_tickets = (
            read_delegation_tickets(work_state, delegation_spec)
            if delegation_spec is not None
            else None
        )
        integration = (
            read_integration(projections, rt.sources.integration_projection, now)
            if rt.sources.integration_projection is not None
            else None
        )
        floor_input = ModelFloorSimpleInput(
            now=now,
            overlay=floor_ov,
            open_prs=watcher.open_prs if watcher and watcher.scoped else None,
            open_prs_before=history,
            merges_in_window=watcher.merges_in_window
            if watcher and watcher.scoped
            else None,
            watcher_read_at=watcher.last_tick if watcher else None,
            slots_working=slots_working,
            slots_total=slots_total,
            slots_unread_hosts=slots_unread,
            record_read_at=record_read_at,
            pr_class_counts=watcher.class_counts if watcher else {},
            pr_class_tickets=watcher.class_tickets if watcher else {},
            pr_class_prs=watcher.class_prs if watcher else {},
            unticketed_prs=work_state_unticketed_prs(work_state) if work_state else (),
            friction_as_of=self._friction_as_of(
                home / rt.sources.friction_report_relpath
            ),
            stoppages=record_stoppages(record) if record else (),
            lanes=merge_lanes(
                record_lanes(record) if record else (),
                work_state_lanes(work_state) if work_state else (),
            ),
            lab=lab,
            receipts=receipts,
            receipts_covered_s=rt.state.emission_window_hours * 3600,
            readings=self._readings(
                home / rt.sources.readings_relpath,
                home / rt.sources.harness_result_relpath,
                rt.sources.harness_piece,
                ledger.facts.readings if ledger.facts is not None else (),
            ),
            shadows=ledger.facts.shadows if ledger.facts is not None else (),
            jobs=self._read_jobs(rt, floor_ov, env, now),
            merged_today=self.merged_today(record),
            handoff_refusals=handoff_refusals_reading(
                ledger=ledger.facts.handoff if ledger.facts is not None else None,
                ledger_error=(
                    ledger.facts.handoff_unread
                    if ledger.facts is not None
                    else (ledger.error or "")
                ),
                decisions=read_decision_tail(
                    controller_dir / rt.sources.controller_decisions_name,
                    rt.sources.controller_decisions_tail_bytes,
                ),
                admissions=read_admissions(
                    controller_dir / rt.sources.controller_admissions_name,
                    rt.sources.controller_admissions_tail_bytes,
                ),
                now=now,
                overlay=floor_ov.handoff_refusals,
            ),
            alarms=self._alarm_lines(outcome.state, outcome.undelivered),
            go_given_through=go,
            go_pieces=go_pieces,
            sources_read={
                "floor_record": record is not None,
                "work_state_projection": work_state is not None,
                "pull_request_watcher": watcher is not None,
                "goal_scope": goal_scope is not None,
                "ledger": ledger.facts is not None,
                **(
                    {"worklist": worklist is not None}
                    if floor_ov.worklist is not None
                    else {}
                ),
                **(
                    {"delegation_tickets": delegation_tickets is not None}
                    if delegation_spec is not None
                    else {}
                ),
                **(
                    {"integration_projection": integration.status == "read"}
                    if integration is not None
                    else {}
                ),
            },
            worklist=worklist,
            integration=integration,
            delegation_tickets=delegation_tickets,
            alarm_heartbeat_at=outcome.state.heartbeat_at,
            outside_goal=self._outside_goal(goal_scope, watcher),
        )
        doc: ModelFloorSimple = step(
            "node_floor_simple_compute:compute_floor_simple",
            lambda: HandlerFloorSimple().handle(floor_input),
            lambda out: {
                "causes": len(out.causes),
                "red_rule_violations": len(out.red_rule.violations),
            },
        )
        doc = self._with_health(rt, env, doc, floor_ov, step)
        doc = self._with_mvp_launch(rt, env, home, doc, floor_ov, step)
        payload = {
            "lab_reads": [r.model_dump(mode="json") for r in reads],
            "floor_input": floor_input.model_dump(mode="json"),
        }
        write_atomic(
            home / rt.output.reads_relpath,
            json.dumps(payload, sort_keys=True, indent=1).encode("utf-8"),
        )
        write_atomic(
            home / rt.output.relpath, doc.model_dump_json(indent=1).encode("utf-8")
        )
        if request.defer_canary:
            return doc, "deferred_to_publish"
        canary = self._publish_canary(
            rt, env, alarm_ov, home, step, skip=request.drill_offline is not None
        )
        return doc, canary

    # ----------------------------------------------------------------------------------------------------------------

    @staticmethod
    def _with_health(
        rt: ModelFloorSimpleRuntime,
        env: Mapping[str, str],
        doc: ModelFloorSimple,
        floor_ov: ModelFloorSimpleOverlay,
        step: Callable[..., Any],
    ) -> ModelFloorSimple:
        """Add the customer health line, computed from this document's own piece readings (OMN-22923, 17b).

        An overlay that cannot be read leaves the line UNKNOWN and says why; the floor still publishes.
        """
        try:
            health_ov = load_structured_overlay(
                rt.health_overlay.overlay_id,
                ModelCustomerHealthOverlay,
                env,
                file_env=rt.health_overlay.file_env,
            )
        except NodeOverlayError as exc:
            return doc.model_copy(
                update={
                    "health": ModelFloorHealthLine(
                        state="UNKNOWN",
                        line=f"Customer health: UNKNOWN, its overlay was not read ({type(exc).__name__})",
                        generated_at=doc.generated_at,
                        max_age_s=floor_ov.freshness_max_age_s,
                        readings=(),
                        named=(f"overlay {rt.health_overlay.overlay_id} not read",),
                    )
                }
            )
        readings = tuple(
            ModelHealthReadingIn(
                piece=p.piece,
                name=p.name,
                reading_state=p.reading_state,
                reading_age_s=p.reading_age_s,
                reading_max_age_s=p.reading_max_age_s,
            )
            for p in doc.pieces
        )
        health: ModelFloorHealthLine = step(
            "node_product_floor_verdict_compute:decide_customer_health",
            lambda: HandlerCustomerHealth().handle(
                ModelCustomerHealthRequest(
                    now=doc.generated_at, readings=readings, overlay=health_ov
                )
            ),
            lambda out: {
                "readings": len(out.readings),
                "named": len(out.named),
                "working": int(out.state == "WORKING"),
            },
        )
        return doc.model_copy(update={"health": health})

    def _with_mvp_launch(
        self,
        rt: ModelFloorSimpleRuntime,
        env: Mapping[str, str],
        home: Path,
        doc: ModelFloorSimple,
        floor_ov: ModelFloorSimpleOverlay,
        step: Callable[..., Any],
    ) -> ModelFloorSimple:
        """Add the MVP launch block (OMN-23205, plan task M1), read from the producers' scheduled runs.

        An overlay that cannot be read leaves every one of the 17 readings NOT WORKING with the reason, never absent and
        never WORKING; the floor still publishes. A source that cannot be read is that reading's NOT WORKING reason.
        """
        try:
            mvp_ov = load_structured_overlay(
                rt.mvp_launch.overlay.overlay_id,
                ModelMvpLaunchOverlay,
                env,
                file_env=rt.mvp_launch.overlay.file_env,
            )
        except NodeOverlayError as exc:
            return doc.model_copy(
                update={
                    "mvp_launch": HandlerMvpLaunch.refused(
                        now=doc.generated_at,
                        max_age_s=floor_ov.freshness_max_age_s,
                        reason="overlay-unreadable",
                        detail=type(exc).__name__,
                    )
                }
            )
        command = env.get(rt.mvp_launch.command_env, "").strip()
        source = self._mvp_source or (
            CommandMvpRunSource(command, rt.mvp_launch.timeout_seconds)
            if command
            else RecordMvpRunSource(
                home / rt.mvp_launch.reads_relpath,
                home / rt.mvp_launch.candidate_relpath,
                rt.mvp_launch.reads_max_age_seconds,
                doc.generated_at,
            )
        )

        def decide() -> ModelMvpLaunchBlock:
            specs = {s.id: s for s in (*mvp_ov.readings, *mvp_ov.scenarios)}
            histories = {
                i: source.read_history(s)
                for i, s in specs.items()
                if s.kind == "scheduled"
            }
            return HandlerMvpLaunch().handle(
                ModelMvpLaunchRequest(
                    now=doc.generated_at,
                    overlay=mvp_ov,
                    histories=histories,
                    candidate=source.read_candidate(),
                )
            )

        block: ModelMvpLaunchBlock = step(
            "node_product_floor_verdict_compute:decide_mvp_launch",
            decide,
            lambda out: {
                "readings": len(out.readings),
                "named": len(out.named),
                "working": int(out.state == "WORKING"),
            },
        )
        return doc.model_copy(update={"mvp_launch": block})

    @staticmethod
    def _drill(step: Callable[..., Any]) -> None:
        """One defined fault through the real reader: a corrupt floor record payload."""
        cid = uuid4().hex
        try:
            step(
                "node_floor_simple_effect:read_sources",
                lambda: load_record(b"{ drill: not json"),
                lambda _out: {},
                cid_override=cid,
                is_drill=True,
            )
        except FloorSourceError:
            return

    @staticmethod
    def _friction_as_of(path: Path) -> datetime | None:
        """When the friction rollup behind the stoppages was built, or ``None`` when its report cannot be read."""
        try:
            return parse_time(
                json.loads(path.read_text(encoding="utf-8"))["generated_at"]
            )
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _read_ledger(
        self,
        rt: ModelFloorSimpleRuntime,
        ov: ModelFloorSimpleOverlay,
        env: Mapping[str, str],
        now: datetime,
    ) -> ModelLedgerFloorRead:
        """The go and the ledger-written piece events, or the reason the ledger could not be read."""
        try:
            source = self._ledger_source or build_row_source(rt.ledger, env)
        except LedgerRouteError as exc:
            return ModelLedgerFloorRead(error=f"ledger route not configured: {exc}")
        if not isinstance(source, ProtocolLedgerBatchRowSource):
            source = _ConcurrentLedgerSource(
                source, ov.handoff_refusals.controller_lane
            )
        return read_ledger_facts(source, ov, now)

    def _read_jobs(
        self,
        rt: ModelFloorSimpleRuntime,
        ov: ModelFloorSimpleOverlay,
        env: Mapping[str, str],
        now: datetime,
    ) -> ModelFloorJobs | None:
        """The window's ended and claimed jobs from the ledger, or ``None`` when either read fails."""
        try:
            source = self._ledger_source or build_row_source(rt.ledger, env)
        except LedgerRouteError:
            return None
        if not isinstance(source, ProtocolLedgerBatchRowSource):
            source = _ConcurrentLedgerSource(
                source, ov.handoff_refusals.controller_lane
            )
        since = now - timedelta(hours=rt.jobs_window_hours)
        ends, claims = read_queries(
            source,
            [
                ModelLedgerQuery(since=since, until=now, row_type=row_type)
                for row_type in ("TERMINAL", "CLAIM")
            ],
        )
        if ends.error is not None or claims.error is not None:
            return None
        return self.job_counts(ends.rows, claims.rows, now, rt.jobs_window_hours)

    @staticmethod
    def job_counts(
        ends: Sequence[ModelLedgerEvidenceRow],
        claims: Sequence[ModelLedgerEvidenceRow],
        now: datetime,
        window_hours: int,
    ) -> ModelFloorJobs:
        """Each lane once: how its newest TERMINAL of the window ended, and whether a CLAIM of the window ran with RSD."""
        since = now - timedelta(hours=window_hours)
        ended: dict[str, str] = {}
        for row in sorted(ends, key=lambda r: r.stamp):
            if row.lane and row.stamp >= since:
                ended[row.lane] = row.cells.get("outcome") or "unstated"
        claimed: dict[str, bool] = {}
        for row in claims:
            if row.lane and row.stamp >= since:
                claimed[row.lane] = claimed.get(row.lane, False) or (
                    row.cells.get("arm") == "rsd"
                )
        return ModelFloorJobs(
            read_at=now,
            window_hours=window_hours,
            outcomes=tuple(sorted(Counter(ended.values()).items())),
            claimed=len(claimed),
            claimed_rsd=sum(claimed.values()),
        )

    @staticmethod
    def merged_today(
        record: Mapping[str, Any] | None,
    ) -> ModelFloorMergedToday | None:
        """The newest day of the record's merged-running count, or ``None`` when the record carries none."""
        try:
            section: Any = (record or {})["floor"]["merged_running"]
            day = section["days"][0]
            return ModelFloorMergedToday(
                read_at=parse_time(section["generated_at"]),
                merged=day["merged"],
                seen_running=day["running"],
                evidence_unread=bool(section.get("evidence_unread")),
            )
        except (KeyError, IndexError, TypeError, ValueError):
            return None

    @staticmethod
    def _receipts(
        sink: ProtocolEmissionSink,
        ov: ModelFloorSimpleOverlay,
        now: datetime,
        rt: ModelFloorSimpleRuntime,
        go: int | None,
        ledger_events: tuple[ModelNodeEmission, ...],
        go_pieces: tuple[int, ...] = (),
        projected: tuple[ModelNodeEmission, ...] = (),
    ) -> ModelFloorReceipts:
        since = now - timedelta(hours=rt.state.emission_window_hours)
        # A chain is read whole: the closing failure of an abandoned start is stamped the bound after the start, so
        # at the window edge it is inside the window while its start is not. Read back one bound further and keep
        # every chain that has an event inside the window.
        read = merge_emissions(
            sink.read(since - timedelta(seconds=rt.abandon_after_seconds)), projected
        )
        in_window = {
            (e.piece, e.node, e.correlation_id) for e in read if e.emitted_at >= since
        }
        emissions = (
            *(e for e in read if (e.piece, e.node, e.correlation_id) in in_window),
            *ledger_events,
        )
        # A join is judged only into a piece that exists: admitted by the go, a step 0 piece, or one that has emitted.
        judged = tuple(
            sorted(
                {
                    p.piece
                    for p in ov.pieces
                    if (go is not None and p.piece <= go)
                    or p.piece in go_pieces
                    or p.piece in ov.rebuild.step0_pieces
                }
                | {e.piece for e in emissions}
            )
        )
        return HandlerFloorReceipt().handle(
            ModelFloorReceiptInput(
                now=now,
                emissions=emissions,
                pieces=ov.pieces,
                joins=ov.joins,
                freshness_max_age_s=ov.freshness_max_age_s,
                error_max_age_s=ov.error_receipt_max_age_s,
                chain_deadline_s=ov.chain_deadline_s,
                judged_to_pieces=judged,
                declared_chains=(
                    ModelPieceChains(
                        piece=ov.rebuild.lab_state_piece, nodes=rt.pipeline_chains
                    ),
                ),
                join_ends=rt.join_ends,
                join_chains=rt.join_chains,
                real_origins=ov.readiness.real_origins,
            )
        )

    def _served_reader(
        self, rt: ModelFloorSimpleRuntime, env: Mapping[str, str]
    ) -> Callable[[], set[str] | None]:
        if self._served is not None:
            return self._served

        def read() -> set[str] | None:
            for url in self._served_urls(rt, env):
                ids = fetch_served_alarm_ids(url, rt.served_fetch_timeout_seconds)
                if ids is not None:
                    return ids
            return None

        return read

    @staticmethod
    def _served_urls(
        rt: ModelFloorSimpleRuntime, env: Mapping[str, str]
    ) -> tuple[str, ...]:
        """The served record's address on each serving host, in the overlay's order; empty when the overlay is unread."""
        try:
            serve = load_structured_overlay(
                rt.serve_overlay.overlay_id,
                ModelServeOverlay,
                env,
                file_env=rt.serve_overlay.file_env,
            )
        except NodeOverlayError:
            return ()
        return tuple(
            url.rstrip("/") + "/" + rt.served_record_name for url in serve.serve_urls
        )

    @staticmethod
    def _planted_offline(
        read: ModelLabSourceRead, source_id: str
    ) -> ModelLabSourceRead:
        """A planted fault: the named source reads as offline, through the same unread path a real outage takes."""
        if read.id != source_id:
            return read
        return ModelLabSourceRead(
            id=read.id,
            status="unread",
            reason="planted offline for a drill: the source did not answer",
        )

    @staticmethod
    def _slack_from_overlay(
        alarm_ov: ModelAlarmOverlay, env: Mapping[str, str]
    ) -> dict[str, ProtocolSlackApi]:
        return {
            c.id: build_slack_api(
                environ=env,
                token_ref=c.token_ref or "",
                channel_ref=c.channel_ref or "",
                env_file_env=c.env_file_env,
                timeout_s=c.timeout_s,
            )
            for c in alarm_ov.channels
            if c.kind == "slack"
        }

    @staticmethod
    def _outside_goal(
        scope: ModelGoalScope | None, watcher: WatcherReading | None
    ) -> ModelOutsideGoal:
        if scope is None or watcher is None or not watcher.scoped:
            return ModelOutsideGoal(
                read=False,
                text="The landing goal's scope is not read, so nothing is counted in or out of it.",
            )
        return ModelOutsideGoal(
            read=True,
            open_prs=watcher.open_outside,
            merges_in_window=watcher.merges_outside,
            paused_open=watcher.paused_open,
            ruling=scope.ruling,
            text=(
                f"Outside the goal and not counted above: {watcher.open_outside} open pull requests "
                f"({watcher.paused_open} of them on the paused list) and {watcher.merges_outside} merges in the window."
            ),
        )

    def _publish_canary(
        self,
        rt: ModelFloorSimpleRuntime,
        env: Mapping[str, str],
        alarm_ov: ModelAlarmOverlay,
        home: Path,
        step: Callable[..., Any],
        *,
        skip: bool,
    ) -> str:
        """Publish what the served page says about itself for the hosted canary; its own chain, never the cycle's."""
        canary = alarm_ov.canary
        if canary is None:
            return "not_configured"
        if skip:
            return "skipped_drill"
        read = self._served_times
        if read is None:
            urls = self._served_urls(rt, env)
            if not urls:
                return "unpublished_no_serve_address"

            def read_served() -> tuple[datetime | None, datetime | None] | None:
                for url in urls:
                    times = fetch_served_times(url, rt.served_fetch_timeout_seconds)
                    if times is not None:
                        return times
                return None

            read = read_served
        times = read()
        if times is None:
            # Nothing new is published: the canary then reads the old status as silent once it is older than its bound.
            return "unpublished_served_page_unread"
        publish_status = (
            self._canary_publisher
            or GitCanaryPublisher(
                canary, home / rt.state.dir_relpath / rt.state.canary_clone
            ).publish
        )

        def publisher(status: ModelCanaryStatus) -> None:
            # A failed push is its own typed code, never the generic unexpected-error code of a step (OMN-22924, AC2).
            try:
                publish_status(status)
            except CanaryPublishError as exc:
                raise FloorSourceError("canary_push_failed", str(exc)) from exc

        status = ModelCanaryStatus(
            floor_generated_at=times[0],
            alarm_heartbeat_at=times[1],
            published_at=self._clock(),
            floor_max_age_s=canary.floor_max_age_s,
            heartbeat_max_age_s=canary.heartbeat_max_age_s,
        )
        try:
            step(
                "node_lab_state_alarm_effect:publish_canary",
                lambda: publisher(status),
                lambda _out: {"published": 1},
                cid_override=uuid4().hex,
            )
        except FloorSourceError as exc:
            return f"failed_{exc.code}"
        return "published"

    @staticmethod
    def _load_alarm_state(path: Path) -> ModelAlarmState:
        try:
            return ModelAlarmState.model_validate_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return ModelAlarmState()

    @staticmethod
    def _alarm_lines(
        state: ModelAlarmState,
        undelivered: tuple[str, ...],
    ) -> tuple[ModelFloorAlarmLine, ...]:
        lines: list[ModelFloorAlarmLine] = []
        for source_id, open_alarm in sorted(state.open.items()):
            delivered = [s for s in open_alarm.sends if s.delivery == "delivered"]
            send = delivered[-1] if delivered else open_alarm.sends[-1]
            lines.append(
                ModelFloorAlarmLine(
                    alarm_id=open_alarm.alarm.alarm_id,
                    source_id=source_id,
                    title=open_alarm.alarm.title,
                    raised_at=open_alarm.alarm.raised_at,
                    delivery="undelivered"
                    if source_id in undelivered
                    else "delivered"
                    if delivered
                    else "pending",
                    channel=send.channel,
                )
            )
        return tuple(lines)

    @staticmethod
    def _readings(
        path: Path,
        harness_path: Path,
        harness_piece: int,
        ledger_rows: tuple[ModelReadingRow, ...] = (),
    ) -> dict[int, ModelReadingRow] | None:
        """The newest reading row per piece: the reading writer's rows (its file and, when the overlay names them, its ledger rows), and the central test harness's stored result.

        The harness result is one JSON document the harness node writes after each run; it is the reading of the piece
        the contract names, kept apart from the reading writer's rows. A result that is missing or unreadable adds no
        row, so the piece is drawn as having no reading, never as working.
        """
        newest: dict[int, ModelReadingRow] = {}
        for ledger_row in ledger_rows:
            if (
                ledger_row.piece not in newest
                or ledger_row.published_at > newest[ledger_row.piece].published_at
            ):
                newest[ledger_row.piece] = ledger_row
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = None
        for line in lines or ():
            try:
                row = ModelReadingRow.model_validate(json.loads(line))
            except ValueError:
                continue
            if (
                row.piece not in newest
                or row.published_at > newest[row.piece].published_at
            ):
                newest[row.piece] = row
        harness = HandlerFloorSimpleTick._harness_row(harness_path, harness_piece)
        if harness is not None and (
            harness.piece not in newest
            or harness.published_at > newest[harness.piece].published_at
        ):
            newest[harness.piece] = harness
        if lines is None and not newest:
            return None
        return newest

    @staticmethod
    def _harness_row(path: Path, piece: int) -> ModelReadingRow | None:
        try:
            body = json.loads(path.read_text(encoding="utf-8"))
            return ModelReadingRow(
                piece=piece,
                state=body["state"],
                probed_at=body["probed_at"],
                published_at=body["published_at"],
                max_age_s=body["max_age_seconds"],
            )
        except (OSError, ValueError, KeyError, TypeError):
            return None

    @staticmethod
    def _history(
        path: Path,
        now: datetime,
        watcher: WatcherReading | None,
        rt: ModelFloorSimpleRuntime,
    ) -> int | None:
        """Record this cycle's open count and return the count about an hour earlier, if one was kept."""
        try:
            kept = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            kept = []
        if watcher is None or watcher.open_prs is None:
            return None
        cutoff = now - timedelta(minutes=rt.state.history_keep_minutes)
        entries = [
            e for e in kept if isinstance(e, dict) and parse_time(e["t"]) >= cutoff
        ]
        target = now - timedelta(minutes=60)
        near = [
            (abs((parse_time(e["t"]) - target).total_seconds()), e["open_prs"])
            for e in entries
        ]
        before = min(near)[1] if near and min(near)[0] <= 20 * 60 else None
        entries.append({"t": now.isoformat(), "open_prs": watcher.open_prs})
        write_atomic(path, json.dumps(entries).encode("utf-8"))
        return int(before) if before is not None else None


def check_overlays(root: Path, env: Mapping[str, str] | None = None) -> list[str]:
    """Load the three overlays this cycle reads from ``root``; return one line per overlay. Raises on the first bad one."""
    rt = load_runtime()
    base = {"ONEX_SKILL_OVERLAY_ROOTS": str(root)}
    lines = []
    for ref, model in (
        (rt.floor_overlay, ModelFloorSimpleOverlay),
        (rt.lab_overlay, ModelLabStateOverlay),
        (rt.alarm_overlay, ModelAlarmOverlay),
    ):
        load_structured_overlay(ref.overlay_id, model, base)
        lines.append(f"ok {ref.overlay_id}")
    return lines
