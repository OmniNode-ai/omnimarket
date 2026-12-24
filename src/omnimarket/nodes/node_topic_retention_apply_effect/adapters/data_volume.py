# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The broker data volume's size and free space, from the broker's public metrics page."""

from __future__ import annotations

import re
import urllib.request
from datetime import UTC, datetime

from omnimarket.nodes.node_topic_retention_apply_effect.models.model_topic_retention import (
    ModelVolumeReading,
)
from omnimarket.nodes.node_topic_retention_apply_effect.protocols import (
    TopicRetentionReadError,
)

_LINE = re.compile(
    r"^redpanda_storage_disk_(?P<kind>free|total)_bytes(?:\{[^}]*\})? (?P<value>[0-9.eE+]+)$"
)


def parse_data_volume(text: str, *, read_at: str) -> ModelVolumeReading:
    """The smallest total and free space any broker on the page reports."""
    values: dict[str, list[int]] = {"free": [], "total": []}
    for line in text.splitlines():
        match = _LINE.match(line)
        if match is not None:
            values[match["kind"]].append(int(float(match["value"])))
    if not values["free"] or not values["total"]:
        raise TopicRetentionReadError("no_disk_metrics")
    return ModelVolumeReading(
        total_bytes=min(values["total"]),
        free_bytes=min(values["free"]),
        read_at=read_at,
    )


class MetricsDataVolume:
    def __init__(self, url: str, *, timeout_seconds: int) -> None:
        self._url = url
        self._timeout = timeout_seconds

    def read(self) -> ModelVolumeReading:
        try:
            # The overlay model admits only http and https addresses.
            with urllib.request.urlopen(self._url, timeout=self._timeout) as response:
                text = response.read().decode("utf-8")
        except (OSError, UnicodeError) as exc:
            raise TopicRetentionReadError(type(exc).__name__) from None
        read_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        return parse_data_volume(text, read_at=read_at)


__all__ = ["MetricsDataVolume", "parse_data_volume"]
