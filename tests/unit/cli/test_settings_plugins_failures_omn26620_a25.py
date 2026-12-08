# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 amendment 25 (AC167, AC168, AC170): onex settings and onex plugins fail in one plain sentence.

Failure modes this catches, each by planting the failure and reading what the person sees:
1. A value that is not JSON shows the parser's message (line, column, class name).
2. A setter that fails shows its raw stderr line (class name, text) next to the exit code.
3. A bootstrap file, an intake file or an overlay file that cannot be read or written shows the OS
   error: its errno, its text and its path.
4. A seeding failure (RuntimeError, a refused connection) shows the exception's class and text.
5. A store that does not answer ends in a traceback instead of a sentence.
6. A plugin change that fails with an OSError or a ValueError shows str(error).
7. A plugin manifest or a plugin command that cannot be loaded shows the import error.
8. The raw text is lost instead of kept in ~/.onex/logs/onex.log.
9. The new sentences are written outside the a25 settings-and-plugins block of tui_design.yaml.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner, Result

from omnimarket.handlers.overlay_store.bootstrap_file import BOOTSTRAP_BINDINGS
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.handlers.settings import settings_cli
from omnimarket.handlers.settings.settings_cli import settings_group
from omnimarket.nodes.node_onex_setup_effect import cli_plugins
from omnimarket.nodes.node_onex_setup_effect.cli_plugins import plugins_group
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design

_OVERLAY = "delegation_check_responders"
_SECRET_PATH = "/srv/secret-zone/settings.json"
_RAW_OS = f"[Errno 13] Permission denied: '{_SECRET_PATH}'"
_RAW_PARTS = (
    "Errno",
    "Permission denied",
    "secret-zone",
    "Traceback",
    "Expecting",
    "line 1 column",
    "OSError",
    "RuntimeError",
    "ValueError",
    "JSONDecodeError",
    "ConnectionRefused",
    "ModuleNotFound",
    "No module named",
    "broker-host-7",
)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


def _shown(result: Result) -> str:
    leaked = result.exception and not isinstance(result.exception, SystemExit)
    return result.output + (repr(result.exception) if leaked else "")


def _log(home: Path) -> str:
    path = home / ".onex" / "logs" / "onex.log"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _assert_plain(result: Result, home: Path, sentence: str, *extra: str) -> None:
    assert result.exit_code != 0, result.output
    shown = _shown(result)
    assert sentence in shown, shown
    for raw in (*_RAW_PARTS, str(home), *extra):
        assert raw not in shown.replace(sentence, ""), (raw, shown)
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(
        result.exception
    )


def _word(name: str, **values: object) -> str:
    return str(tui_design().words[name]).format(**values)


def _settings(args: list[str], table: Any | None = None) -> Result:
    return CliRunner().invoke(
        settings_group, args, obj={"table": table or InMemoryOverlayStore()}
    )


# --- onex settings ---------------------------------------------------------------------------


def test_set_with_a_value_that_is_not_json_shows_the_onex_sentence(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings_cli, "_set_main", lambda _a: pytest.fail("called"))
    result = _settings(["set", _OVERLAY, "responders", "{bad json", "--actor", "x"])
    _assert_plain(result, home, _word("settings_value_not_json"))
    assert "Expecting" in _log(home)
    assert "onex settings set" in _log(home)


def test_a_failing_setter_keeps_its_exit_code_and_hides_its_stderr_line(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing(_argv: list[str]) -> int:
        sys.stderr.write(f"node_overlay_setting_set_effect: OSError: {_RAW_OS}\n")
        return 65

    monkeypatch.setattr(settings_cli, "_set_main", failing)
    result = _settings(["set", _OVERLAY, "responders", "[]", "--actor", "x"])
    assert result.exit_code == 65
    shown = _shown(result)
    assert _word("settings_setter_failed") in shown
    for raw in ("OSError", "Errno", "Permission denied", "secret-zone"):
        assert raw not in shown
    assert "Permission denied" in _log(home)


def test_a_setter_that_raises_shows_the_onex_sentence(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def raising(_argv: list[str]) -> int:
        raise ConnectionRefusedError(
            "[Errno 111] Connection refused broker-host-7:9092"
        )

    monkeypatch.setattr(settings_cli, "_set_main", raising)
    result = _settings(["set", _OVERLAY, "responders", "[]", "--actor", "x"])
    _assert_plain(result, home, _word("settings_setter_failed"))
    assert "broker-host-7" in _log(home)


def _overlay_root(home: Path, monkeypatch: pytest.MonkeyPatch, text: str) -> Path:
    root = home / "roots"
    folder = root / _OVERLAY
    folder.mkdir(parents=True)
    file = folder / "overlay.yaml"
    file.write_text(text, encoding="utf-8")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(root))
    return file


def test_an_overlay_file_that_is_not_a_mapping_does_not_show_its_path(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = _overlay_root(home, monkeypatch, "- just\n- a list\n")
    monkeypatch.setattr(settings_cli, "_set_main", lambda _a: 0)
    result = _settings(["set", _OVERLAY, "responders", '["x"]', "--actor", "x"])
    _assert_plain(
        result, home, _word("settings_overlay_file_shape", overlay=_OVERLAY), str(file)
    )


def test_an_overlay_file_the_yaml_parser_refuses_shows_no_parser_text(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _overlay_root(home, monkeypatch, "responders: [unclosed\n  : :\n")
    monkeypatch.setattr(settings_cli, "_set_main", lambda _a: 0)
    result = _settings(["set", _OVERLAY, "responders", '["x"]', "--actor", "x"])
    _assert_plain(
        result,
        home,
        _word("settings_overlay_file_unusable"),
        "while parsing",
        "mapping",
    )
    assert "onex settings set" in _log(home)


def test_an_overlay_file_that_cannot_be_read_shows_no_os_error(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = _overlay_root(home, monkeypatch, "schema_version: 1\n")
    monkeypatch.setattr(settings_cli, "_set_main", lambda _a: 0)
    real = Path.read_text

    def refuse(self: Path, *a: Any, **k: Any) -> str:
        if self == file:
            raise PermissionError(13, "Permission denied", _SECRET_PATH)
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", refuse)
    result = _settings(["set", _OVERLAY, "responders", '["x"]', "--actor", "x"])
    _assert_plain(result, home, _word("settings_overlay_file_unusable"))
    assert "Permission denied" in _log(home)


class _FailingStore:
    """A settings store that does not answer, as a refused bus connection does."""

    async def read_current(self, overlay_id: str) -> object:
        raise ConnectionRefusedError(
            "[Errno 111] Connection refused broker-host-7:9092 /srv/secret-zone/valkey.sock"
        )


@pytest.mark.parametrize(
    "args", [["get", _OVERLAY, "responders"], ["list", "--overlay", _OVERLAY]]
)
def test_a_store_that_does_not_answer_shows_the_onex_sentence(
    home: Path, args: list[str]
) -> None:
    result = _settings(args, _FailingStore())
    _assert_plain(result, home, _word("settings_store_unreachable"))
    assert "broker-host-7" in _log(home)


def test_get_of_an_unset_value_and_an_undeclared_key_use_the_onex_sentences(
    home: Path,
) -> None:
    unset = _settings(["get", _OVERLAY, "responders"])
    assert _word("settings_no_value", key="responders", overlay=_OVERLAY) in _shown(
        unset
    )
    undeclared = _settings(["get", _OVERLAY, "nope"])
    assert _word("settings_unknown_key", key="nope", overlay=_OVERLAY) in _shown(
        undeclared
    )


def _bootstrap(home: Path, text: str) -> Path:
    path = home / "bootstrap.env"
    path.write_text(text, encoding="utf-8")
    return path


def _seed_pipeline(
    table: InMemoryOverlayStore, write: Any | None = None
) -> dict[str, object]:
    async def default_write(record: Mapping[str, Any]) -> None:
        await table.write_version(dict(record))

    return {"table": table, "seed_write": write or default_write}


def _seed(path: Path, obj: dict[str, object]) -> Result:
    return CliRunner().invoke(
        settings_group, ["seed", "--bootstrap-file", str(path)], obj=obj
    )


def test_a_bootstrap_file_that_cannot_be_read_shows_no_os_error_or_path(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _overlay_root(home, monkeypatch, "schema_version: 1\nresponders: [old]\n")
    folder = home / "a-folder-not-a-file"
    folder.mkdir()
    result = _seed(folder, _seed_pipeline(InMemoryOverlayStore()))
    _assert_plain(
        result,
        home,
        _word("settings_bootstrap_unreadable"),
        "a-folder-not-a-file",
        "Is a directory",
    )
    assert "a-folder-not-a-file" in _log(home)


def test_a_bootstrap_file_with_a_name_outside_the_bindings_shows_none_of_its_text(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _overlay_root(home, monkeypatch, "schema_version: 1\nresponders: [old]\n")
    path = _bootstrap(home, "SECRET_NAME_IN_THE_FILE=1\n")
    result = _seed(path, _seed_pipeline(InMemoryOverlayStore()))
    _assert_plain(result, home, _word("settings_bootstrap_unreadable"), "SECRET_NAME")
    assert "SECRET_NAME_IN_THE_FILE" in _log(home)


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("seed write refused: [Errno 111] broker-host-7 /srv/secret-zone"),
        ConnectionRefusedError("[Errno 111] Connection refused broker-host-7:9092"),
    ],
    ids=["RuntimeError", "ConnectionRefusedError"],
)
def test_a_seeding_failure_shows_the_onex_sentence(
    home: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    _overlay_root(home, monkeypatch, "schema_version: 1\nresponders: [old]\n")
    path = _bootstrap(home, "".join(f"{n}=v\n" for n in BOOTSTRAP_BINDINGS))

    async def failing(_record: Mapping[str, Any]) -> None:
        raise error

    result = _seed(path, _seed_pipeline(InMemoryOverlayStore(), failing))
    _assert_plain(result, home, _word("settings_seed_failed"))
    assert "broker-host-7" in _log(home)
    assert "onex settings seed" in _log(home)


def test_a_seed_with_no_bootstrap_file_named_says_how_to_name_it(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _overlay_root(home, monkeypatch, "schema_version: 1\n")
    monkeypatch.delenv("ONEX_BOOTSTRAP_FILE", raising=False)
    result = CliRunner().invoke(
        settings_group, ["seed"], obj={"table": InMemoryOverlayStore()}
    )
    assert _word("settings_bootstrap_unnamed") in _shown(result)
    assert result.exit_code != 0


def test_bootstrap_file_with_an_input_missing_names_it_in_the_onex_sentence(
    home: Path,
) -> None:
    intake = home / "intake.env"
    names = list(BOOTSTRAP_BINDINGS)
    missing = names.pop()
    intake.write_text("".join(f"{n}=v\n" for n in names), encoding="utf-8")
    result = CliRunner().invoke(
        settings_group,
        ["bootstrap-file", "--intake", str(intake), "--out", str(home / "out.env")],
    )
    assert result.exit_code != 0
    assert _word("settings_intake_missing", binding=missing) in _shown(result)
    assert not (home / "out.env").exists()


def test_bootstrap_file_that_cannot_be_written_shows_no_os_error_or_path(
    home: Path,
) -> None:
    intake = home / "intake.env"
    intake.write_text("".join(f"{n}=v\n" for n in BOOTSTRAP_BINDINGS), encoding="utf-8")
    out = home / "a-folder-not-a-file"
    out.mkdir()
    result = CliRunner().invoke(
        settings_group, ["bootstrap-file", "--intake", str(intake), "--out", str(out)]
    )
    _assert_plain(
        result,
        home,
        _word("settings_file_not_written"),
        "a-folder-not-a-file",
        "Is a directory",
    )
    assert "a-folder-not-a-file" in _log(home)


def test_bootstrap_file_with_an_intake_file_that_is_not_there_shows_no_path(
    home: Path,
) -> None:
    missing = home / "no-such-intake.env"
    result = CliRunner().invoke(
        settings_group,
        ["bootstrap-file", "--intake", str(missing), "--out", str(home / "out.env")],
    )
    _assert_plain(
        result,
        home,
        _word("settings_intake_unreadable"),
        "no-such-intake",
        "does not exist",
    )
    assert "no-such-intake" in _log(home)


# --- onex plugins ----------------------------------------------------------------------------


def _plugins(args: list[str]) -> Result:
    return CliRunner().invoke(plugins_group, args)


class _Known:
    """A registry that knows every plugin name."""

    def plugin(self, name: str) -> object:
        return object()


class _Lifecycle:
    def __init__(self, error: Exception) -> None:
        self._error = error

    def __call__(self, *_a: Any, **_k: Any) -> _Lifecycle:
        return self

    def handle(self, _action: object) -> object:
        raise self._error


@pytest.mark.parametrize(
    "error",
    [
        PermissionError(13, "Permission denied", _SECRET_PATH),
        ValueError(f"Plugin lifecycle failed: x; see {_SECRET_PATH} Errno 13"),
    ],
    ids=["OSError", "ValueError"],
)
@pytest.mark.parametrize("action", ["enable", "disable"])
def test_a_plugin_change_that_fails_shows_the_onex_sentence(
    home: Path, monkeypatch: pytest.MonkeyPatch, error: Exception, action: str
) -> None:
    monkeypatch.setattr(cli_plugins, "HandlerSetupPluginLifecycle", _Lifecycle(error))
    monkeypatch.setattr(cli_plugins, "_registry", lambda: _Known())
    result = _plugins([action, "dashboard"])
    state = "on" if action == "enable" else "off"
    _assert_plain(
        result, home, _word("plugins_change_refused", plugin="dashboard", state=state)
    )
    assert "secret-zone" in _log(home)
    assert f"onex plugins {action}" in _log(home)


def test_a_plugin_change_keeps_its_json_fields(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_onex_setup_effect.models.model_setup_plugin import (
        ModelSetupPluginActionResult,
    )

    class _Ok:
        def __call__(self, *_a: Any, **_k: Any) -> _Ok:
            return self

        def handle(self, action: Any) -> ModelSetupPluginActionResult:
            return ModelSetupPluginActionResult(
                plugin=action.plugin, enabled=True, changed=True
            )

    monkeypatch.setattr(cli_plugins, "HandlerSetupPluginLifecycle", _Ok())
    monkeypatch.setattr(cli_plugins, "_registry", lambda: _Known())
    result = _plugins(["enable", "dashboard", "--json"])
    assert result.exit_code == 0, result.output
    assert set(json.loads(result.output)) == {"plugin", "enabled", "changed"}


def test_manifests_that_cannot_be_read_show_the_onex_sentence_and_keep_the_cause(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(self: object) -> None:
        raise OSError(13, "Permission denied", _SECRET_PATH)

    monkeypatch.setattr(cli_plugins.HandlerSetupPlugins, "manifests", boom)
    result = _plugins(["list"])
    _assert_plain(result, home, _word("plugins_registry_invalid"))
    assert "Permission denied" in _log(home)
    assert "onex plugins" in _log(home)


def test_info_of_an_unknown_plugin_uses_the_onex_sentence(home: Path) -> None:
    result = _plugins(["info", "no-such-plugin"])
    assert result.exit_code != 0
    assert _word("plugins_unknown", plugin="no-such-plugin") in _shown(result)
    assert "Unknown setup plugin" not in _shown(result)


def test_a_plugin_command_that_cannot_be_loaded_shows_no_import_error(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _Plugin:
        id = "broken"
        commands = {"go": "no_such_module_zz:go"}

    class _Registry:
        def manifests(self) -> tuple[object, ...]:
            return (_Plugin(),)

        def plugin(self, _name: str) -> object:
            return _Plugin()

        def is_enabled(self, _plugin: object) -> bool:
            return True

    monkeypatch.setattr(cli_plugins, "_registry", lambda: _Registry())
    result = _plugins(["run", "broken", "go"])
    _assert_plain(
        result,
        home,
        _word("plugins_command_invalid", plugin="broken"),
        "no_such_module_zz",
    )
    assert "no_such_module_zz" in _log(home)


def test_a_plugin_command_reference_with_no_colon_shows_the_onex_sentence(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reference without a colon is a broken plugin, not a raw ValueError."""

    class _Plugin:
        id = "colonless"
        commands = {"go": "no_colon_here"}

    class _Registry:
        def manifests(self) -> tuple[object, ...]:
            return (_Plugin(),)

        def plugin(self, _name: str) -> object:
            return _Plugin()

        def is_enabled(self, _plugin: object) -> bool:
            return True

    monkeypatch.setattr(cli_plugins, "_registry", lambda: _Registry())
    result = _plugins(["run", "colonless", "go"])
    _assert_plain(result, home, _word("plugins_command_invalid", plugin="colonless"))
    assert "no_colon_here" in _log(home)


def test_install_of_a_bad_name_and_uninstall_of_a_built_in_use_the_onex_sentences(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad = _plugins(["install", "not a package!!"])
    assert _word("plugins_package_name") in _shown(bad)

    class _Registry:
        packages = {"dashboard": "omnimarket"}

        def manifests(self) -> tuple[object, ...]:
            return ()

    monkeypatch.setattr(cli_plugins, "_registry", lambda: _Registry())
    builtin = _plugins(["uninstall", "dashboard", "--yes"])
    assert _word("plugins_builtin_uninstall", plugin="dashboard") in _shown(builtin)


# --- the words -------------------------------------------------------------------------------

_MY_WORDS = (
    "settings_value_not_json",
    "settings_unknown_key",
    "settings_no_value",
    "settings_value_not_mapping",
    "settings_setter_failed",
    "settings_overlay_file_shape",
    "settings_overlay_file_unusable",
    "settings_store_unreachable",
    "settings_bootstrap_unnamed",
    "settings_bootstrap_unreadable",
    "settings_seed_failed",
    "settings_intake_missing",
    "settings_intake_unreadable",
    "settings_file_not_written",
    "plugins_registry_invalid",
    "plugins_unknown",
    "plugins_change_refused",
    "plugins_selection_invalid",
    "plugins_command_invalid",
    "plugins_package_name",
    "plugins_no_capability",
    "plugins_builtin_uninstall",
    "plugins_package_shared",
    "plugins_removal_failed",
)


def test_the_new_sentences_sit_in_the_settings_and_plugins_block_of_tui_design() -> (
    None
):
    path = (
        Path(__file__).parents[3]
        / "src/omnimarket/nodes/node_onex_setup_effect/tui_design.yaml"
    )
    lines = path.read_text(encoding="utf-8").splitlines()
    start = lines.index("  # a25 words: settings and plugins")
    end = next(
        i
        for i, line in enumerate(lines)
        if i > start and line.startswith("  # a25 words:")
    )
    block = "\n".join(lines[start:end])
    for name in _MY_WORDS:
        assert f"  {name}:" in block, name
        assert f"  {name}:" not in "\n".join(lines[:start] + lines[end:]), name


@pytest.mark.parametrize("name", _MY_WORDS)
def test_each_new_sentence_says_onex_cli_never_the_app_and_has_no_emoji(
    name: str,
) -> None:
    sentence = str(tui_design().words[name])
    assert "the app" not in sentence.lower()
    assert all(ord(ch) < 0x2190 or ch == "\u276f" for ch in sentence), sentence
    assert sentence.rstrip().endswith("."), sentence
