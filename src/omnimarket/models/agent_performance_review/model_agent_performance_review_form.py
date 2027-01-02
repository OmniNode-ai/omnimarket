# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Local form address, contract facts, and per-node settings."""

from __future__ import annotations

import re
from ipaddress import IPv4Address
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit, urlunsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StrictFloat,
    StrictInt,
    StrictStr,
    field_validator,
)


def _loopback_host(host: str) -> str:
    if not IPv4Address(host).is_loopback:
        raise ValueError("Expected a numeric IPv4 loopback address.")
    return host


_LoopbackHost = Annotated[StrictStr, AfterValidator(_loopback_host)]
_PathPrefix = Annotated[StrictStr, Field(pattern=r"^/(?:[a-z0-9/-]*/)?$")]


class ModelAgentPerformanceReviewFormAddress(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    base_url: StrictStr
    review_path_prefix: _PathPrefix

    @field_validator("base_url")
    @classmethod
    def _require_local_http_origin(cls, origin: str) -> str:
        # Check the spelling before parsing, as urlsplit discards some whitespace.
        if not re.fullmatch(r"http://[0-9.]+(?::[0-9]+)?/?", origin):
            raise ValueError("Expected a loopback HTTP origin.")
        parts = urlsplit(origin)
        _loopback_host(parts.hostname or "")
        if parts.port == 0:
            raise ValueError("Expected a port from 1 to 65535.")
        return origin.rstrip("/")

    def review_url(self, token: SecretStr) -> str:
        value = token.get_secret_value()
        if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
            raise ValueError("Expected a URL-safe review token.")
        origin = urlsplit(self.base_url)
        path = f"{self.review_path_prefix}{value}/"
        return urlunsplit((origin.scheme, origin.netloc, path, "", ""))


class ModelAgentPerformanceReviewFormFacts(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    process_stamp_argv: Annotated[tuple[StrictStr, ...], Field(min_length=1)]
    review_path_prefix: _PathPrefix


class ModelAgentPerformanceReviewSettingsPathOverlay(BaseModel):
    """The form's named override validated by the settings-store loader."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    settings_path: StrictStr = Field(alias="OMNIMARKET_APR_SETTINGS")

    @field_validator("settings_path")
    @classmethod
    def _require_settings_file_path(cls, value: str) -> str:
        if not (Path(value).is_absolute() or value.startswith("~/")):
            raise ValueError("Expected an absolute or home-relative settings file path")
        return value


class ModelAgentPerformanceReviewFormOverlay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    bind_host: _LoopbackHost
    port: Annotated[StrictInt, Field(ge=1, le=65535)]
    startup_timeout_s: Annotated[StrictFloat, Field(gt=0, le=120, allow_inf_nan=False)]
    probe_timeout_s: Annotated[StrictFloat, Field(gt=0, le=30, allow_inf_nan=False)]
    read_timeout_s: Annotated[StrictFloat, Field(gt=0, le=60, allow_inf_nan=False)]
    max_body_bytes: Annotated[StrictInt, Field(ge=1024, le=65536)]


class ModelAgentPerformanceReviewStoreOverlay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    data_dir: Path
    sqlite_busy_timeout_ms: Annotated[StrictInt, Field(ge=1, le=10000)]

    @field_validator("data_dir")
    @classmethod
    def _require_absolute_data_directory(cls, value: Path) -> Path:
        if not value.is_absolute():
            raise ValueError("Expected an absolute data directory.")
        return value

    #: State root `onex delegate` writes receipts under. Unset falls back to
    #: ONEX_STATE_DIR, then ONEX_STATE_ROOT.
    delegation_state_root: Path | None = None
