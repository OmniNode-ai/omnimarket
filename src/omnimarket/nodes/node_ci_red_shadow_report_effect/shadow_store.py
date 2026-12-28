# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The node's settings and the shape of its shadow table.

The settings are the injected settings store's record; with no record they are the model's defaults, which the contract declares.
"""

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.nodes.node_ci_red_shadow_report_effect.models import (
    ModelCiRedShadowReportOverlay,
)

NODE_NAME = "node_ci_red_shadow_report_effect"

RECORDS_DDL = """
CREATE TABLE IF NOT EXISTS ci_red_shadow_records (
    record_key TEXT PRIMARY KEY,
    emitted_at TEXT NOT NULL,
    record     TEXT NOT NULL
)
"""


def load_overlay() -> ModelCiRedShadowReportOverlay:
    return load_store_setting(
        NODE_NAME,
        ModelCiRedShadowReportOverlay,
        default=ModelCiRedShadowReportOverlay(),
    )
