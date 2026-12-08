# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A model setup refusal shows one plain onex sentence, never raw text (OMN-26620 amendment 25).

``ModelSetupRefusedError`` is printed by ``onex models`` and ``onex secret models``. Each test
plants a failure that today puts an OS error, a parser message, an exception's class name or a
spelled-out home folder into that sentence, and fails if any of it is shown. The raw text goes to
``~/.onex/logs/onex.log``. The refusal type is kept: callers catch it.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from omnimarket.cli.cli_secret import models_group
from omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup import (
    HandlerModelSetup,
    ModelSetupRefusedError,
)
from omnimarket.nodes.node_model_setup_effect.models.model_model_setup_request import (
    ModelModelSetupRequest,
)

pytestmark = pytest.mark.unit

_NODE = "node_model_setup_effect"
#: Text that only a Python, OS or YAML-parser message carries.
_RAW = (
    "Errno",
    "Is a directory",
    "while parsing",
    "while scanning",
    "expected",
    "UnicodeDecodeError",
    "Traceback",
    "NodeOverlayError",
    "line 1",
)


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / ".onex").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("BIFROST_CONTRACT_PATH", raising=False)
    monkeypatch.delenv("ONEX_OPENROUTER_DEFAULT_MODEL", raising=False)
    monkeypatch.delenv("ONEX_SKILL_OVERLAY_ROOTS", raising=False)
    overlay = home / ".onex" / "bifrost_overrides.yaml"
    monkeypatch.setenv("BIFROST_OVERLAY_PATH", str(overlay))
    return home


def _log(home: Path) -> str:
    log = home / ".onex" / "logs" / "onex.log"
    return log.read_text(encoding="utf-8") if log.exists() else ""


def _assert_plain(shown: str, home: Path, tmp_path: Path) -> None:
    for raw in _RAW:
        assert raw not in shown, f"raw text {raw!r} shown: {shown}"
    assert str(home) not in shown, f"home folder spelled out: {shown}"
    assert str(tmp_path) not in shown, f"a full path is shown: {shown}"


def _refusal(action: object) -> str:
    assert callable(action)
    with pytest.raises(ModelSetupRefusedError) as raised:
        action()
    return str(raised.value)


def test_an_unreadable_overlay_is_plain_and_the_os_text_is_logged(
    home: Path, tmp_path: Path
) -> None:
    (home / ".onex" / "bifrost_overrides.yaml").mkdir()  # reading a folder: an OSError
    shown = _refusal(HandlerModelSetup()._overlay_text)
    _assert_plain(shown, home, tmp_path)
    assert "~/.onex/bifrost_overrides.yaml" in shown
    assert "Is a directory" in _log(home)


def test_an_overlay_with_bad_yaml_is_plain_and_the_parser_text_is_logged(
    home: Path, tmp_path: Path
) -> None:
    (home / ".onex" / "bifrost_overrides.yaml").write_text(
        "backends: [unclosed\n  - : :\n", encoding="utf-8"
    )
    shown = _refusal(HandlerModelSetup()._overlay_text)
    _assert_plain(shown, home, tmp_path)
    assert "~/.onex/bifrost_overrides.yaml" in shown
    assert "while parsing" in _log(home) or "expected" in _log(home)


def test_an_overlay_that_is_not_a_mapping_names_the_file_from_the_home_folder(
    home: Path, tmp_path: Path
) -> None:
    (home / ".onex" / "bifrost_overrides.yaml").write_text(
        "- a\n- b\n", encoding="utf-8"
    )
    shown = _refusal(HandlerModelSetup()._overlay_text)
    _assert_plain(shown, home, tmp_path)
    assert "~/.onex/bifrost_overrides.yaml" in shown


def test_an_edit_that_would_change_other_entries_names_the_file_from_the_home_folder(
    home: Path, tmp_path: Path
) -> None:
    handler = HandlerModelSetup()
    shown = _refusal(lambda: handler._write_overlay({"other": 1}, "other: 2\n", []))
    _assert_plain(shown, home, tmp_path)
    assert "~/.onex/bifrost_overrides.yaml" in shown


def test_a_contract_bound_without_an_overlay_names_the_file_from_the_home_folder(
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    contract = tmp_path / "bifrost_delegation.yaml"
    contract.write_text("backends: []\n", encoding="utf-8")
    monkeypatch.setenv("BIFROST_CONTRACT_PATH", str(contract))
    monkeypatch.delenv("BIFROST_OVERLAY_PATH", raising=False)
    handler = HandlerModelSetup()
    shown = _refusal(handler._refuse_unread_overlay)
    _assert_plain(shown, home, tmp_path)
    assert str(handler.overrides_path()) not in shown
    assert str(Path.home()) not in shown
    assert "BIFROST_OVERLAY_PATH" in shown
    assert "Nothing was changed" in shown


def _overlay_root(tmp_path: Path, body: str | bytes) -> Path:
    root = tmp_path / "overlays"
    (root / _NODE).mkdir(parents=True)
    target = root / _NODE / "overlay.yaml"
    if isinstance(body, bytes):
        target.write_bytes(body)
    else:
        target.write_text(body, encoding="utf-8")
    return root


@pytest.mark.parametrize(
    "body",
    [b"openrouter_default_model: \xff\xfe\n", "- not\n- a mapping\n", "other: x\n"],
    ids=["unreadable", "not-a-mapping", "unknown-field"],
)
def test_a_broken_default_model_overlay_is_plain_and_its_text_is_logged(
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    body: str | bytes,
) -> None:
    root = _overlay_root(tmp_path, body)
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(root))
    request = ModelModelSetupRequest(operation="default_model", provider="openrouter")
    shown = _refusal(lambda: HandlerModelSetup().handle(request))
    _assert_plain(shown, home, tmp_path)
    assert "onex models add openrouter --model" in shown
    assert "overlay.yaml" in _log(home)


def test_the_models_command_prints_only_the_plain_sentence_for_a_broken_overlay(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _overlay_root(tmp_path, b"openrouter_default_model: \xff\xfe\n")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(root))
    result = CliRunner().invoke(models_group, ["default-model", "openrouter"])
    assert result.exit_code != 0
    _assert_plain(result.output, home, tmp_path)
