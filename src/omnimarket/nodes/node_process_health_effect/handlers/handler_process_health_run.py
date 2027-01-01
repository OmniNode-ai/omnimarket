# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the sources, run the pure process-health compute and write its JSON to the contract's path."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import yaml
from pydantic import JsonValue

from omnimarket.handlers.floor_projection import (
    max_record_bytes,
    publish_envelope,
    split_envelope,
)
from omnimarket.handlers.ledger_rows_via_node import read_ledger_rows_range_via_node
from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus, workspace_root
from omnimarket.models.floor_projection import (
    ModelFloorProjectionEnvelope,
    ModelFloorProjectionPublishOverlay,
)
from omnimarket.models.process_health import (
    ModelProcessHealthConfig,
    ModelProcessHealthRequest,
)
from omnimarket.nodes import node_process_health_compute as compute_package
from omnimarket.nodes.node_process_health_compute.handlers.handler_process_health import (
    HandlerProcessHealth,
)
from omnimarket.nodes.node_process_health_effect.handlers.source_readers import (
    ProtocolRowsReader,
    Sources,
    UnsetEnvError,
    expand,
    read_git,
    read_landing,
    read_landing_metrics,
    read_ledger,
    read_linear,
    read_repo_status,
)
from omnimarket.nodes.node_process_health_effect.models.model_process_health_run import (
    ModelProcessHealthRunRequest,
    ModelProcessHealthRunResult,
    ModelProcessHealthRunSource,
)

EFFECT_CONTRACT = Path(__file__).resolve().parent.parent / "contract.yaml"
COMPUTE_CONTRACT = (
    Path(compute_package.__file__ or "").resolve().parent / "contract.yaml"
)


class OutputPathError(RuntimeError):
    """No output path could be resolved."""


def load_config(
    path: Path = COMPUTE_CONTRACT, *, overlay_path: Path | None = None
) -> ModelProcessHealthConfig:
    """The metric config the compute node's contract declares."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    settings = dict(contract["config"]["process_health"])
    if overlay_path is not None:
        overlay = yaml.safe_load(overlay_path.read_text(encoding="utf-8"))
        if (
            not isinstance(overlay, dict)
            or set(overlay) != {"process_health"}
            or not isinstance(overlay["process_health"], dict)
        ):
            raise ValueError(
                "the config overlay must contain one process_health mapping"
            )
        settings.update(overlay["process_health"])
    return ModelProcessHealthConfig.model_validate(settings)


def load_runtime_io(path: Path = EFFECT_CONTRACT) -> dict[str, Any]:
    """The runtime_io block of this node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return dict(contract["runtime_io"])


def read_sources(
    config: ModelProcessHealthConfig,
    runtime_io: Mapping[str, Any],
    request: ModelProcessHealthRunRequest,
    rows_reader: ProtocolRowsReader = read_ledger_rows_range_via_node,
) -> Sources:
    """Read every source; keep the series window plus the summary's look-back."""
    environ = request.environ
    generated_at = request.generated_at
    series_start = generated_at - timedelta(
        days=max(config.series_days, config.range_history_days) + 1
    )
    summary_start = min(
        config.reset_at - timedelta(hours=config.summary_max_hours),
        config.reset_at - (generated_at - config.reset_at),
    ) - timedelta(days=1)
    keep_from = min(series_start, summary_start)
    git_since = min(
        keep_from, generated_at - timedelta(days=int(runtime_io["git"]["since_days"]))
    )
    out = Sources()
    read_ledger(runtime_io["ledger"], keep_from, generated_at, out, rows_reader)
    read_landing(
        runtime_io["landing"],
        environ,
        config.fix_dispatch_kind,
        config.fix_dispatch_outcome,
        keep_from,
        out,
    )
    read_repo_status(runtime_io["repo_status"], environ, out)
    read_landing_metrics(runtime_io["landing_metrics_history"], environ, out)
    read_linear(runtime_io["linear_snapshot"], environ, out)
    read_git(runtime_io["git"], environ, git_since, out)
    return out


def build_request(
    config: ModelProcessHealthConfig,
    sources: Sources,
    request: ModelProcessHealthRunRequest,
) -> ModelProcessHealthRequest:
    """The typed compute request from what was read."""
    return ModelProcessHealthRequest(
        generated_at=request.generated_at,
        config=config,
        sources=tuple(sources.reads),
        ledger_rows=tuple(sources.ledger_rows),
        repo_status_events=tuple(sources.repo_status_events),
        merges=tuple(sources.merges),
        decisions=tuple(sources.decisions),
        leases=tuple(sources.leases),
        delegation_rows=tuple(sources.delegation_rows),
        landing_metrics=tuple(sources.landing_metrics),
        linear_issues=tuple(sources.linear_issues),
    )


def resolve_output(
    runtime_io: Mapping[str, Any], request: ModelProcessHealthRunRequest
) -> Path:
    """The explicit override, else the contract's environment variable, else its default."""
    output = runtime_io["output"]
    if request.output_override:
        return Path(request.output_override)
    if request.environ.get(output["env_var"]):
        return Path(request.environ[output["env_var"]])
    try:
        return Path(expand(output["default"], request.environ))
    except UnsetEnvError as exc:
        raise OutputPathError(str(exc)) from exc


def write_output(path: Path, text: str) -> None:
    """Write through a temporary file so a reader never sees half a document."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


async def _send_parts(
    overlay: ModelFloorProjectionPublishOverlay,
    environ: Mapping[str, str],
    topic: str,
    envelope: ModelFloorProjectionEnvelope,
    headroom_bytes: int,
) -> None:
    """Every record of the publication on one bus; a summary over the producer's limit goes out in parts."""
    bootstrap = overlay.kafka_bootstrap
    async with open_lane_bus(
        bus="kafka",
        lane=None if bootstrap else overlay.bus_lane,
        kafka_bootstrap=bootstrap,
        root=workspace_root(environ),
    ) as bus:
        for part in split_envelope(envelope, max_record_bytes(headroom_bytes)):
            await publish_envelope(
                bus, topic, part, size_warning_share=overlay.size_warning_share
            )


def publish_series(
    document: dict[str, JsonValue],
    generated_at: datetime,
    environ: Mapping[str, str],
    runtime_io: Mapping[str, Any],
) -> str:
    """Publish the series as the ``process_health`` floor projection; the answer says what happened.

    The publish settings are the file the contract's variable names. ``not configured`` when it names none,
    ``not published`` for the in-memory bus.
    """
    settings = runtime_io["publish"]
    named = environ.get(settings["file_env"], "")
    if not named:
        return "not configured"
    overlay = ModelFloorProjectionPublishOverlay.model_validate(
        yaml.safe_load(Path(named).read_text(encoding="utf-8"))
    )
    if overlay.bus == "inmemory":
        return "not published"
    envelope = ModelFloorProjectionEnvelope(
        projection_id=overlay.projection_id,
        as_of=generated_at,
        producer="node_process_health_effect",
        payload={
            key: value
            for key, value in document.items()
            if key not in settings["omitted_keys"]
        },
    )
    asyncio.run(
        _send_parts(
            overlay,
            environ,
            settings["topic"],
            envelope,
            int(settings["envelope_headroom_bytes"]),
        )
    )
    return "published"


class HandlerProcessHealthRun:
    """Effect: read the named sources, call the pure compute, write the JSON."""

    def __init__(
        self, rows_reader: ProtocolRowsReader = read_ledger_rows_range_via_node
    ) -> None:
        self._rows_reader = rows_reader

    def handle(
        self, request: ModelProcessHealthRunRequest
    ) -> ModelProcessHealthRunResult:
        runtime_io = load_runtime_io()
        overlay = request.environ.get(runtime_io["config_overlay"]["env_var"], "")
        config = load_config(overlay_path=Path(overlay) if overlay else None)
        output = resolve_output(runtime_io, request)
        sources = read_sources(config, runtime_io, request, self._rows_reader)
        result = HandlerProcessHealth().handle(build_request(config, sources, request))
        write_output(output, result.model_dump_json(indent=2) + "\n")
        try:
            projection = publish_series(
                result.model_dump(mode="json"),
                request.generated_at,
                request.environ,
                runtime_io,
            )
        except Exception as exc:  # a bus that refuses is a reading: the projection ages and the floor reads it unknown
            projection = f"not published ({type(exc).__name__}: {exc})"
        return ModelProcessHealthRunResult(
            output_path=str(output),
            projection=projection,
            sources=tuple(
                ModelProcessHealthRunSource(
                    name=r.name, status=r.status, reason=r.reason
                )
                for r in sources.reads
            ),
        )
