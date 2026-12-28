# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 amendment 25: fixes for the review of the metering, local, dashboard and update commits.

1. ``onex local init`` fails in one plain sentence when its store is not a database or cannot be
   written; the SQLite and OS text is kept in the log, not shown, and no traceback appears.
2. ``onex dashboard --overlay`` does the same for an overlay that is not valid YAML or not text.
3. Every sentence ``onex update`` refuses with comes from tui_design.yaml and ends with the fix.
4. No customer word tells a person to remove a plugin package with ``onex uninstall``, which after
   the rename removes onex itself.
"""

from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path
from typing import Any, cast

import pytest
from click.testing import CliRunner, Result

import omnimarket
from omnimarket.cli.cli_local import dashboard_command, local_group
from omnimarket.handlers import cli_failure
from omnimarket.local_deployment.tenant_identity import (
    reset_local_tenant_identity_cache,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from omnimarket.nodes.node_onex_update_effect.handlers import handler_onex_update
from omnimarket.nodes.node_onex_update_effect.handlers.handler_onex_update import (
    INSTALL_LINE,
    HandlerOnexUpdate,
    OnexUpdateRefusedError,
)
from omnimarket.nodes.node_onex_update_effect.models.model_onex_update import (
    EnumOnexUpdateStatus,
    ModelOnexPinChange,
    ModelOnexUpdatePlan,
)

pytestmark = pytest.mark.unit

_RAW = (
    "sqlite",
    "SQLITE",
    "Errno",
    "Traceback",
    "header_hex",
    "ParserError",
    "UnicodeDecodeError",
    "NotADirectoryError",
    "while parsing",
    "unclosed",
    "line 1",
)
_ROOT = Path(omnimarket.__file__).resolve().parent


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    reset_local_tenant_identity_cache()
    return tmp_path


def _log(home: Path) -> str:
    log = home / ".onex" / "logs" / cli_failure.LOG_NAME
    return log.read_text(encoding="utf-8") if log.exists() else ""


def _clean(result: Result, home: Path, word: str) -> None:
    """The command stopped with one onex sentence: a clean exit, no traceback, no raw text."""
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code != 0
    assert str(home) not in result.output, result.output
    for marker in _RAW:
        assert marker not in result.output, f"{marker!r} shown: {result.output}"
    assert cli_failure.say(word) in result.output, result.output


# --- finding 1: onex local init -----------------------------------------------------------


def test_local_init_on_a_store_that_is_not_a_database_is_plain(home: Path) -> None:
    store = home / "records.db"
    store.write_bytes(b"this is not a sqlite database " * 40)
    result = CliRunner().invoke(local_group, ["init", "--store", str(store)])
    _clean(result, home, "local_store_unreadable")
    assert "SqliteStoreNotADatabaseError" in _log(home), "the raw text was not kept"


def test_local_init_on_a_store_that_cannot_be_written_is_plain(home: Path) -> None:
    blocker = home / "afile"
    blocker.write_text("x", encoding="utf-8")
    result = CliRunner().invoke(
        local_group, ["init", "--store", str(blocker / "records.db")]
    )
    _clean(result, home, "local_store_unreadable")
    assert "NotADirectoryError" in _log(home), "the raw text was not kept"


# --- finding 2: onex dashboard --overlay --------------------------------------------------


@pytest.mark.parametrize(
    ("body", "kept"),
    [(b"a: [unclosed\n", "while parsing"), (b"\xff\xfe\x00", "invalid start byte")],
    ids=["bad-yaml", "not-text"],
)
def test_dashboard_overlay_that_cannot_be_read_is_plain(
    home: Path, body: bytes, kept: str
) -> None:
    overlay = home / "overlay.yaml"
    overlay.write_bytes(body)
    result = CliRunner().invoke(dashboard_command, ["--overlay", str(overlay)])
    _clean(result, home, "dashboard_overlay_unreadable")
    assert kept in _log(home), "the raw text was not kept"


# --- finding 4: onex update sentences are words, and end with the fix ---------------------


def _handler(home: Path) -> HandlerOnexUpdate:
    env = home / "tools" / "omninode-onex"
    told = env / "lib/python3.12/site-packages/omninode_onex-0.0.3.dist-info"
    told.mkdir(parents=True)
    (told / "METADATA").write_text("Name: omninode-onex\nVersion: 0.0.3\n")
    return HandlerOnexUpdate(tool_env=env, home=home)


def _plan() -> ModelOnexUpdatePlan:
    return ModelOnexUpdatePlan(
        status=EnumOnexUpdateStatus.UPDATE,
        installed="0.0.3",
        target="0.0.4",
        changes=(
            ModelOnexPinChange(name="omninode-onex", installed="0.0.3", target="0.0.4"),
        ),
    )


def _refusal(action: Any) -> str:
    with pytest.raises(OnexUpdateRefusedError) as raised:
        action()
    return str(raised.value.message)


def _apply_with_uv_failing(home: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    handler = _handler(home)
    # A uv that cannot start, so no real uv runs here (the handler starts uv with Popen).
    missing_uv = str(home / "no-such-uv")
    monkeypatch.setattr(handler, "_uv", lambda: missing_uv)
    monkeypatch.setattr(handler, "_added_requirements", lambda: [])
    monkeypatch.setattr(handler, "_dashboard_running", lambda: False)
    monkeypatch.setattr(
        handler_onex_update.subprocess,
        "run",
        lambda *_a, **_k: subprocess.CompletedProcess([], 2),
    )
    request = type("Request", (), {"find_links": None})()
    return _refusal(lambda: handler.apply(cast(Any, request), _plan()))


def test_a_failed_install_that_leaves_onex_in_place_says_so_and_the_fix(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    said = _apply_with_uv_failing(home, monkeypatch)
    assert said == cli_failure.say(
        "update_install_failed_kept", target="0.0.4", now="0.0.3"
    )


def test_an_added_package_from_a_local_source_is_a_word(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler = _handler(home)
    monkeypatch.setattr(
        handler,
        "_requirements",
        lambda: [{"name": "mypkg", "directory": "/somewhere"}],
    )
    said = _refusal(handler._added_requirements)
    assert said == cli_failure.say(
        "update_added_package_unsupported", package="mypkg", now="0.0.3"
    )


def test_a_socks_proxy_refusal_is_a_word(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _import_error(*_a: object, **_k: object) -> None:
        raise ImportError("socksio")

    monkeypatch.setattr(handler_onex_update.httpx, "get", _import_error)
    said = _refusal(lambda: _handler(home)._get("https://index.invalid/x"))
    assert said == cli_failure.say("update_socks_proxy", now="0.0.3", line=INSTALL_LINE)


@pytest.mark.parametrize("found", [None, "/usr/bin/uv"], ids=["missing", "too-old"])
def test_a_missing_or_old_uv_is_a_word(
    home: Path, monkeypatch: pytest.MonkeyPatch, found: str | None
) -> None:
    handler = _handler(home)
    monkeypatch.setattr(handler_onex_update.shutil, "which", lambda _n: found)
    monkeypatch.setattr(handler, "_recent_enough", lambda _uv: False)
    monkeypatch.setattr(handler, "_data_homes", lambda: [])
    said = _refusal(handler._uv)
    name = "update_uv_too_old" if found else "update_uv_missing"
    assert said == cli_failure.say(
        name,
        minimum=handler_onex_update.UV_MIN_VERSION,
        now="0.0.3",
        line=INSTALL_LINE,
    )


def test_not_installed_by_the_installer_is_a_word(home: Path) -> None:
    said = _refusal(_handler(home)._requirements)
    assert said == cli_failure.say("update_not_ours", line=INSTALL_LINE)


def test_every_update_refusal_takes_its_sentence_from_the_words() -> None:
    """No OnexUpdateRefusedError is raised with a sentence composed in Python."""
    source = (
        _ROOT
        / "nodes"
        / "node_onex_update_effect"
        / "handlers"
        / "handler_onex_update.py"
    )
    tree = ast.parse(source.read_text(encoding="utf-8"))
    composed: list[int] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "OnexUpdateRefusedError"
        ):
            first = node.args[0]
            said = isinstance(first, ast.Call) and (
                (isinstance(first.func, ast.Name) and first.func.id == "say")
                or (
                    isinstance(first.func, ast.Attribute)
                    and first.func.attr == "_not_ours"
                )
            )
            if not said:
                composed.append(node.lineno)
    assert not composed, f"sentences composed in Python at lines {composed}"


def test_ac232_every_refusal_of_an_update_says_that_the_installed_onex_still_works() -> (
    None
):
    """Each sentence an update can refuse with is found in its code. The one exception is
    an onex that is really not complete any more."""
    source = Path(handler_onex_update.__file__).read_text(encoding="utf-8")
    words = {name: str(said) for name, said in tui_design().words.items()}
    refusals = {"update_not_ours"}
    for call in ast.walk(ast.parse(source)):
        if not isinstance(call, ast.Call) or not call.args:
            continue
        called = getattr(call.func, "id", getattr(call.func, "attr", ""))
        if called not in ("OnexUpdateRefusedError", "_unread"):
            continue
        for argument in call.args:
            for part in ast.walk(argument):
                name = part.value if isinstance(part, ast.Constant) else ""
                if not str(name).startswith("update_"):
                    continue
                if str(name).endswith("_"):  # one word for each reason
                    refusals |= {word for word in words if word.startswith(str(name))}
                else:
                    refusals.add(str(name))
    assert len(refusals) > 25, sorted(refusals)
    works = re.compile(
        r"onex \{now\} (still works|stays|is still installed)|and it still works"
        r"|This onex still works"
    )
    silent = {name for name in refusals if not works.search(words[name])}
    assert silent == {"update_not_complete"}


def test_every_new_update_and_local_sentence_ends_with_the_fix() -> None:
    words = tui_design().words
    for name in (
        "local_store_unreadable",
        "dashboard_overlay_unreadable",
        "update_install_failed_kept",
        "update_new_cannot_start",
        "update_launcher_taken",
        "update_cannot_write",
        "update_another_runs",
        "update_added_package_unsupported",
        "update_socks_proxy",
        "update_uv_too_old",
        "update_uv_missing",
        "update_not_ours",
    ):
        sentence = str(words[name])
        assert re.search(r"\b(run|check|remove|unset|try|then)\b", sentence, re.I), name
        assert "the app" not in sentence, name


# --- the plugin words: onex uninstall removes onex itself ---------------------------------


def test_no_customer_word_tells_a_person_to_remove_a_plugin_with_onex_uninstall() -> (
    None
):
    """After the rename ``onex uninstall`` removes onex itself, so only a sentence about
    removing onex may say it. The plugin command is ``onex plugins uninstall``."""
    offenders = [
        name
        for name, sentence in tui_design().words.items()
        if re.search(r"\bonex uninstall\b", str(sentence))
        and "remove onex" not in str(sentence).lower()
    ]
    plugins = (_ROOT / "nodes" / "node_onex_setup_effect" / "cli_plugins.py").read_text(
        encoding="utf-8"
    )
    offenders += [
        f"cli_plugins.py:{number}"
        for number, line in enumerate(plugins.splitlines(), start=1)
        if re.search(r"\bonex uninstall\b", line)
    ]
    assert not offenders, offenders
