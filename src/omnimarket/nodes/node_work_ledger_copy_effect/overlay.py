# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay of node_work_ledger_copy_effect: every deployment fact, none in code.

Found at ``<root>/node_work_ledger_copy_effect/overlay.yaml`` under a root named in
``ONEX_SKILL_OVERLAY_ROOTS``, or at the file ``ONEX_LEDGER_COPY_OVERLAY`` names. The package ships
``overlay.example.yaml`` with synthetic values. No key has a default.
"""

from __future__ import annotations

from collections.abc import Mapping

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    load_structured_overlay,
)
from omnimarket.nodes.node_work_ledger_copy_effect.models import (
    ModelCopyOverlay,
    ModelDailyOverlay,
    ModelSnapshotOverlay,
)
from omnimarket.nodes.node_work_ledger_copy_effect.models.model_database_offsite_copy import (
    ModelOffsiteOverlay,
)

#: Re-exported so a tick main catches the overlay refusal without reading the overlay reader itself.
OverlayError = NodeOverlayError

NODE_NAME = "node_work_ledger_copy_effect"
OVERLAY_FILE_ENV = "ONEX_LEDGER_COPY_OVERLAY"


def load_overlay(environ: Mapping[str, str] | None = None) -> ModelCopyOverlay:
    return load_structured_overlay(
        NODE_NAME, ModelCopyOverlay, environ, file_env=OVERLAY_FILE_ENV
    )


SNAPSHOT_OVERLAY_ID = "node_work_ledger_copy_effect_drill"
SNAPSHOT_OVERLAY_FILE_ENV = "ONEX_LEDGER_DRILL_OVERLAY"


def load_snapshot_overlay(
    environ: Mapping[str, str] | None = None,
) -> ModelSnapshotOverlay:
    """The snapshot job and restore drill overlay: ``<root>/node_work_ledger_copy_effect_drill/overlay.yaml``
    or the file ``ONEX_LEDGER_DRILL_OVERLAY`` names."""
    return load_structured_overlay(
        SNAPSHOT_OVERLAY_ID,
        ModelSnapshotOverlay,
        environ,
        file_env=SNAPSHOT_OVERLAY_FILE_ENV,
    )


DAILY_OVERLAY_ID = "node_work_ledger_copy_effect_daily"
DAILY_OVERLAY_FILE_ENV = "ONEX_LEDGER_DAILY_OVERLAY"


def load_daily_overlay(
    environ: Mapping[str, str] | None = None,
) -> ModelDailyOverlay:
    """The daily snapshot overlay: ``<root>/node_work_ledger_copy_effect_daily/overlay.yaml``
    or the file ``ONEX_LEDGER_DAILY_OVERLAY`` names (OMN-27588)."""
    return load_structured_overlay(
        DAILY_OVERLAY_ID,
        ModelDailyOverlay,
        environ,
        file_env=DAILY_OVERLAY_FILE_ENV,
    )


#: The settings store record that holds the off-site copy's bucket, region, storage class and part size (OMN-28366).
OFFSITE_RECORD = "node_work_ledger_copy_effect_offsite"


def load_offsite_settings(
    environ: Mapping[str, str] | None = None,
) -> ModelOffsiteOverlay:
    """The off-site copy's record, read from the settings store's table; no file holds a value of it."""
    from omnimarket.handlers.settings.settings_cli import open_live_settings_table

    return load_structured_overlay(
        OFFSITE_RECORD,
        ModelOffsiteOverlay,
        environ,
        store=open_live_settings_table()[0],
        files=False,
    )
