# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25070 AC34: `onex uninstall` removes onex itself, so a plugin message must not send people to it.

When a package owns more than one plugin, `onex plugins uninstall` refuses and says how to remove the
package. That line used to name `onex uninstall`; once onex owns that name it would remove onex.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from omnimarket.nodes.node_onex_setup_effect import cli_plugins

pytestmark = pytest.mark.unit


def test_shared_package_message_names_plugins_uninstall_not_onex_uninstall(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = SimpleNamespace(
        packages={"alpha": "vendor-pack", "beta": "vendor-pack"},
        manifests=lambda: [SimpleNamespace(id="alpha"), SimpleNamespace(id="beta")],
    )
    monkeypatch.setattr(cli_plugins, "_registry", lambda: registry)
    result = CliRunner().invoke(cli_plugins.plugins_group, ["uninstall", "alpha"])
    assert result.exit_code == 1, result.output
    assert "That package also owns the plugins beta." in result.output
    assert "onex plugins uninstall" in result.output
    assert "with onex uninstall" not in result.output


def test_no_plugin_message_sends_people_to_onex_uninstall() -> None:
    """Every sentence in the plugins command that names a removal command, not just the shared-package one."""
    from pathlib import Path

    source = Path(cli_plugins.__file__).read_text()
    assert "with onex uninstall" not in source
    # The sentences live in the words file since OMN-26620 amendment 25.
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
        tui_design,
    )

    words = tui_design().words
    plugin_words = {k: v for k, v in words.items() if k.startswith("plugins_")}
    assert plugin_words, "no plugins_ sentences were read"
    for name, text in plugin_words.items():
        assert "with onex uninstall" not in str(text), name
