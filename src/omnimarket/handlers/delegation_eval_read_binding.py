# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Runtime binding of the delegation eval read sources (OMN-20577).

The label-record and eval-run nodes read ``delegation_events`` and
``delegation_eval_items`` through a reader bound to the command's tenant. The one
deployment fact that reader needs, the name of the environment variable holding the read
DSN, comes from the settings document ``delegation_eval_sources`` (field ``read_dsn_env``); the DSN itself is read from that variable. The document is read from the settings store alone (OMN-27465). There is no
packaged default: with either absent the binding refuses with an error that names how to
supply it, and never prints a value.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from omnibase_spi.protocols.storage import ProtocolOverlayStore
from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.projection.postgres_read_database import PostgresReadDatabaseAdapter
from omnimarket.protocols.protocol_tenant_row_query import ProtocolTenantRowQuery

OVERLAY_ID = "delegation_eval_sources"
READ_DSN_ENV_FIELD = "read_dsn_env"


class ModelDelegationEvalSources(BaseModel):
    """The ``delegation_eval_sources`` settings document: the name of the variable that holds the read DSN."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    read_dsn_env: str = Field(min_length=1)


MISSING_KEY = f"{OVERLAY_ID}.{READ_DSN_ENV_FIELD}"


def build_tenant_row_query(
    tenant_id: str | None,
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> ProtocolTenantRowQuery:
    """Return a read-only reader bound to ``tenant_id`` over the DSN the settings document names.

    The variable name is read from the injected settings store, else the process's declared store (OMN-27465); no overlay file is read.
    A miss refuses naming the one key, ``delegation_eval_sources.read_dsn_env``.
    """
    env = os.environ if environ is None else environ
    try:
        sources = load_store_setting(
            OVERLAY_ID,
            ModelDelegationEvalSources,
            env,
            store=store,
            missing_message=(
                f"{MISSING_KEY}: not configured; set the settings store key {MISSING_KEY} "
                "to the name of the variable that holds the read DSN"
            ),
        )
    except NodeOverlayError as exc:
        text = str(exc)
        raise NodeOverlayError(
            text if MISSING_KEY in text else f"{MISSING_KEY}: {text}"
        ) from None
    dsn = env.get(sources.read_dsn_env, "").strip()
    if not dsn:
        raise NodeOverlayError(
            f"{OVERLAY_ID}: the variable named by {READ_DSN_ENV_FIELD} is not set in the runtime environment"
        )
    return PostgresReadDatabaseAdapter(dsn, tenant_id=tenant_id)
