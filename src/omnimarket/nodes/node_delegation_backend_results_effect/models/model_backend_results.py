# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of the per-backend delegation results read (OMN-27910)."""

from __future__ import annotations

from importlib.resources import files
from typing import Annotated

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

_BOUNDS = yaml.safe_load(
    (
        files("omnimarket.nodes.node_delegation_backend_results_effect")
        / "contract.yaml"
    ).read_text(encoding="utf-8")
)["read_bounds"]

DataSourceName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$")]


class ModelBackendResultsSettings(BaseModel):
    """Where the delegation projection is read: the remote shell launcher, the variable that holds its target and the remote database command.

    ``remote_command`` is the argument list of a command that reads SQL on its standard input and prints rows unaligned
    and tuples only (a ``psql -tA`` session on the projection database, wherever it runs). The read never names a host:
    the remote target is the value of the environment variable ``ssh_host_env`` names.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    ssh_host_env: str = Field(min_length=1)
    remote_shell: tuple[str, ...] = Field(min_length=1)
    remote_command: tuple[str, ...] = Field(min_length=1)
    ssh_connect_timeout_seconds: int = Field(
        default=_BOUNDS["ssh_connect_timeout_seconds"], gt=0
    )
    read_timeout_seconds: int = Field(default=_BOUNDS["read_timeout_seconds"], gt=0)


class ModelBackendResultsRequest(BaseModel):
    """One read: the trailing window and the projection's data sources it counts."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    window_hours: int = Field(default=_BOUNDS["window_hours"], ge=1, le=24 * 90)
    data_sources: tuple[DataSourceName, ...] = Field(default=("real",), min_length=1)


class ModelBackendResultRow(BaseModel):
    """What one backend did in the window.

    ``runs`` is every projected run that named the backend. ``accepted`` is the runs the quality gate passed and whose
    terminal did not fail; ``rejected`` is every other run, and ``not_routed`` is the part of those that were refused
    before any model answered. The latency median and the tokens per second read only runs a model answered.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    backend_id: str
    model_name: str
    runs: int = Field(ge=0)
    accepted: int = Field(ge=0)
    rejected: int = Field(ge=0)
    not_routed: int = Field(ge=0)
    median_latency_ms: float | None = None
    tokens_per_second: float | None = None
    last_seen: str = ""


class ModelBackendResultsResult(BaseModel):
    """The rows, or the reason there are none; an empty window with ``ok`` true is an answer, not a failure."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ok: bool
    reason: str = ""
    window_hours: int
    rows: tuple[ModelBackendResultRow, ...] = ()
    table: str = ""


__all__: list[str] = [
    "ModelBackendResultRow",
    "ModelBackendResultsRequest",
    "ModelBackendResultsResult",
    "ModelBackendResultsSettings",
]
