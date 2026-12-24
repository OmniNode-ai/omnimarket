# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_topic_retention_apply_effect [plan|apply]``.

``plan`` (the default) prints the difference between the settings store and the live topics and changes
nothing. ``apply`` sets the settings that differ.

Exit codes: 0 planned or applied; 1 refused; 3 a deployment fact is missing (settings record, lane login).
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.nodes.node_topic_retention_apply_effect.adapters.broker_retention import (
    ConfluentTopicRetentionBroker,
)
from omnimarket.nodes.node_topic_retention_apply_effect.adapters.data_volume import (
    MetricsDataVolume,
)
from omnimarket.nodes.node_topic_retention_apply_effect.handlers.handler_topic_retention_apply import (
    HandlerTopicRetentionApply,
)
from omnimarket.nodes.node_topic_retention_apply_effect.models.model_topic_retention import (
    EnumRetentionMode,
    ModelTopicRetentionCommand,
    ModelTopicRetentionResult,
)
from omnimarket.nodes.node_topic_retention_apply_effect.overlay import (
    NODE_NAME,
    load_overlay,
)


def _report(result: ModelTopicRetentionResult) -> None:
    for diff in result.differences:
        sys.stdout.write(
            f"DIFF topic={diff.topic} setting={diff.setting} "
            f"live={diff.live} wanted={diff.wanted}\n"
        )
    if result.volume is not None:
        sys.stdout.write(
            f"VOLUME total_bytes={result.volume.total_bytes} "
            f"free_bytes={result.volume.free_bytes} read_at={result.volume.read_at}\n"
        )
    sys.stdout.write(
        f"SUMMARY mode={result.mode.value} status={result.status} "
        f"wanted_total_bytes={result.wanted_total_bytes} "
        f"changed={','.join(result.changed_topics) or '-'} "
        f"refusal={','.join(result.refusal_reasons) or '-'}\n"
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=NODE_NAME, description=__doc__)
    parser.add_argument(
        "verb",
        nargs="?",
        default=EnumRetentionMode.PLAN.value,
        choices=[mode.value for mode in EnumRetentionMode],
    )
    parser.add_argument("--out", help="write the result JSON to this path")
    args = parser.parse_args(argv)
    try:
        overlay = load_overlay()
        handler = HandlerTopicRetentionApply(
            overlay=overlay,
            broker=ConfluentTopicRetentionBroker.connect(
                overlay.bus_lane, timeout_seconds=overlay.request_timeout_seconds
            ),
            volume=MetricsDataVolume(
                overlay.volume_metrics_url,
                timeout_seconds=overlay.request_timeout_seconds,
            ),
        )
        now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        result = handler.handle(
            ModelTopicRetentionCommand(
                correlation_id=f"topic-retention-{now}",
                mode=EnumRetentionMode(args.verb),
            )
        )
        if args.out:
            Path(args.out).write_text(
                result.model_dump_json(indent=2), encoding="utf-8"
            )
    except (NodeOverlayError, ValidationError, ValueError, OSError) as exc:
        sys.stderr.write(f"INDETERMINATE: {type(exc).__name__}: {exc}\n")
        return 3
    _report(result)
    return 1 if result.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
