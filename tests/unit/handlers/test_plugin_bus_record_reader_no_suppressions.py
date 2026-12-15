# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Contract tests for plugin_bus_record_reader and node_gateway_batch_pull_effect metadata."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

_HANDLER_SRC = (
    Path(__file__).parents[3]
    / "src"
    / "omnimarket"
    / "handlers"
    / "plugin_bus_record_reader.py"
)
_METADATA_YAML = (
    Path(__file__).parents[3]
    / "src"
    / "omnimarket"
    / "nodes"
    / "node_gateway_batch_pull_effect"
    / "metadata.yaml"
)

# Built from parts so this file carries none of the markers it looks for.
_HASH = "#"
_FORBIDDEN_MARKERS: tuple[str, ...] = (
    f"{_HASH} type: ignore",
    f"{_HASH} noqa",
    f"{_HASH} NOSONAR",
    "string-id" + "-ok",
    f"{_HASH} pragma",
)


def test_plugin_bus_record_reader_carries_no_suppression_comments() -> None:
    """plugin_bus_record_reader.py must not contain any suppression or waiver markers."""
    source = _HANDLER_SRC.read_text(encoding="utf-8")
    lines = source.splitlines()

    offenders: list[tuple[int, str, str]] = []
    for lineno, line in enumerate(lines, start=1):
        for marker in _FORBIDDEN_MARKERS:
            if marker in line:
                offenders.append((lineno, marker, line.strip()))

    if offenders:
        detail_lines = [
            "Suppression/waiver markers found in plugin_bus_record_reader.py:",
        ]
        for lineno, marker, text in offenders:
            detail_lines.append(f"  line {lineno}: found {marker!r} → {text}")
        pytest.fail("\n".join(detail_lines))


def test_node_metadata_declares_pydantic_core() -> None:
    """node_gateway_batch_pull_effect metadata.yaml must list pydantic-core as a dependency."""
    raw = _METADATA_YAML.read_text(encoding="utf-8")
    data = yaml.safe_load(raw)

    dependencies: list[str] = data.get("dependencies", [])

    # Extract package names by splitting at the first occurrence of <, >, =, !
    package_names: list[str] = []
    for dep in dependencies:
        name = dep
        for ch in "<>=!":
            idx = name.find(ch)
            if idx != -1:
                name = name[:idx]
        package_names.append(name.strip())

    assert "pydantic-core" in package_names, (
        f"Expected 'pydantic-core' in dependencies, got: {package_names}"
    )
