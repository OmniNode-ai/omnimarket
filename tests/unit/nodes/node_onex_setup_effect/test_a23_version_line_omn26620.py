# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The welcome and header show onex's own version, never an internal package's
(OMN-26620 Amendment 23, operator report 2026-12-06).

Failure modes:
  R1  without the customer package (a source checkout, a test run) the header
      fell back to the omnimarket package and showed "v0.4.339", a number no
      customer has ever installed;
  R2  with the customer package installed, its version is not the one shown;
  R3  with no onex version known, the brand line shows a dangling "· v".
"""

from __future__ import annotations

import importlib.metadata

import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_tui


def _installed(versions: dict[str, str]):
    def version(package: str) -> str:
        if package in versions:
            return versions[package]
        raise importlib.metadata.PackageNotFoundError(package)

    return version


def test_the_customer_version_is_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        importlib.metadata,
        "version",
        _installed({"omninode-onex": "0.0.3", "omnimarket": "0.4.339"}),
    )
    text = cli_tui.welcome_renderable(diagram=False).plain
    assert "OmniNode Delegation · v0.0.3" in text, text
    assert "0.4.339" not in cli_tui.header_renderable(None, 120).plain


def test_an_internal_package_version_is_never_shown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        importlib.metadata, "version", _installed({"omnimarket": "0.4.339"})
    )
    welcome = cli_tui.welcome_renderable(diagram=False).plain
    header = cli_tui.header_renderable(None, 120).plain
    assert "0.4.339" not in welcome + header, (welcome, header)
    assert "OmniNode Delegation" in welcome, welcome
    assert "· v" not in welcome, welcome
    assert " v " not in header, header
