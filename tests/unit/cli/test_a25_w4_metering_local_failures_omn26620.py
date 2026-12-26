# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 amendment 25 (AC167, AC168, AC170): metering, local, dashboard, setup and update
fail in plain onex words.

Each test plants one failure at a raise site that used to put raw text in the shown line
(SQLite text and database paths, a stored identity value, file paths, sha256 digests, file modes,
a YAML parser's text, a runtime's error text, another program's stderr, a URL), runs the real
command, and fails if any of the raw text reaches the shown line. The raw text must reach
~/.onex/logs/onex.log instead, for support.

Failure modes this catches:
1. A database path or SQLite's own words reach the shown line (onex metering).
2. A stored identity value or a tenant uuid reaches the shown line (onex local).
3. A file path (other than onex's own, shown as ~/...), a digest or a file mode reaches the
   shown line (onex local init, runtime lane).
4. A bind value the person typed is echoed back (onex dashboard).
5. The runtime's error text reaches the shown line (onex setup).
6. Another program's stderr, the person's tool folder or a URL reaches the shown line (onex update).
7. The raw text is lost instead of kept in the log.
"""

from __future__ import annotations

import sqlite3
import subprocess
from pathlib import Path
from typing import IO, Any
from uuid import uuid4

import httpx
import pytest
from click.testing import CliRunner, Result
from omnibase_core.errors.model_onex_error import ModelOnexError

from omnimarket.cli import cli_metering
from omnimarket.cli.cli_local import dashboard_command, local_group
from omnimarket.handlers import cli_failure
from omnimarket.handlers import local_settings_file as settings_file
from omnimarket.local_deployment.tenant_identity import (
    LOCAL_DEPLOYMENT_IDENTITY_TABLE,
    LOCAL_TENANT_IDENTITY_KEY,
    LocalTenantIdentityError,
    mint_local_tenant_identity,
    require_local_tenant_identity,
    reset_local_tenant_identity_cache,
)
from omnimarket.models.model_local_runtime_lane import (
    LocalRuntimeLaneError,
    declare_local_runtime_lane,
    local_runtime_lane_path,
)
from omnimarket.nodes.node_onex_setup_effect import cli as setup_cli
from omnimarket.nodes.node_onex_setup_effect.models.model_onex_setup import (
    ModelOnexSetupRequest,
)
from omnimarket.nodes.node_onex_update_effect import cli as update_cli
from omnimarket.nodes.node_onex_update_effect.handlers import handler_onex_update
from omnimarket.nodes.node_onex_update_effect.handlers.handler_onex_update import (
    HandlerOnexUpdate,
)
from omnimarket.nodes.node_onex_update_effect.models.model_onex_update import (
    EnumOnexUpdateStatus,
    ModelOnexPinChange,
    ModelOnexUpdatePlan,
)
from omnimarket.projection.sqlite_metering_reader import (
    MeteringRecordsUnavailableError,
    read_metering_records,
)

pytestmark = pytest.mark.unit

_RAW_WORDS = (
    "sqlite",
    "Errno",
    "Traceback",
    "Permission denied",
    "not a database",
    "delegation_events",
    "sha256",
    "stderr",
    "Exception",
)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    reset_local_tenant_identity_cache()
    return tmp_path


def _log(home: Path) -> str:
    log = home / ".onex" / "logs" / cli_failure.LOG_NAME
    return log.read_text(encoding="utf-8") if log.exists() else ""


def _assert_plain(shown: str, home: Path, *raw: str) -> None:
    """The shown text has no home folder, no raw-text marker and none of ``raw``."""
    assert str(home) not in shown, shown
    for marker in (*_RAW_WORDS, *raw):
        assert marker not in shown, f"{marker!r} shown: {shown}"


def _garbage(path: Path) -> Path:
    path.write_bytes(b"this is not a sqlite database " * 40)
    return path


def _metering(home: Path, *args: str) -> Result:
    return CliRunner().invoke(
        cli_metering.metering_command, list(args), env={"HOME": str(home)}
    )


# --- onex metering ------------------------------------------------------------------------


def test_metering_with_no_store_names_no_path(home: Path) -> None:
    db = home / "evidence" / "delegation.sqlite"
    result = _metering(home, "--db", str(db))
    assert result.exit_code != 0
    _assert_plain(result.output, home, str(db), "delegation.sqlite")
    assert cli_failure.say("metering_store_missing") in result.output
    assert str(db) in _log(home)


def test_metering_with_a_store_of_the_wrong_shape_shows_no_sqlite_text(
    home: Path,
) -> None:
    db = home / "records.db"
    mint_local_tenant_identity(db_path=db)
    with sqlite3.connect(db) as conn:  # a delegation_events table of the wrong shape
        conn.execute("DROP TABLE IF EXISTS delegation_events")
        conn.execute("CREATE TABLE delegation_events (unrelated INTEGER)")
    reset_local_tenant_identity_cache()
    result = _metering(home, "--db", str(db))
    assert result.exit_code != 0
    _assert_plain(result.output, home, str(db), "records.db", "no such column")
    assert cli_failure.say("metering_store_unreadable") in result.output
    assert "no such column" in _log(home), "the raw text was not kept for support"


def test_metering_with_a_garbage_store_shows_no_sqlite_text(home: Path) -> None:
    db = _garbage(home / "records.db")
    result = _metering(home, "--db", str(db))
    assert result.exit_code != 0
    _assert_plain(result.output, home, str(db))
    # Amendment 25 review: a damaged store is the settings-file sentence (Amendment 23, shared
    # with the onex TUI), not the delegation-records one; the file is named from the home
    # folder, and the log records the command with that same detail and no SQLite words.
    assert settings_file.SETTINGS_UNREADABLE_START in result.output
    assert cli_failure.say("metering_store_unreadable") not in result.output
    assert "~/records.db" in result.output
    logged = _log(home)
    assert "onex metering" in logged
    assert settings_file.SETTINGS_UNREADABLE_START in logged
    assert "not a database" not in logged


def test_metering_read_refusal_detail_is_not_shown(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = home / "delegation.sqlite"
    mint_local_tenant_identity(db_path=db)
    raw = f"disk I/O error at {db}"

    class _Refused:
        ok = False
        error = "store_error"
        http_status = 503
        detail = raw

    class _Handler:
        def __init__(self, **_: Any) -> None:
            pass

        async def handle(self, _request: object) -> _Refused:
            return _Refused()

    monkeypatch.setattr(cli_metering, "HandlerProjectionRead", _Handler)
    monkeypatch.setattr(cli_metering.words, "said_no_tasks", lambda *_a, **_k: False)
    monkeypatch.setattr(cli_metering, "served_baseline", lambda *_a, **_k: "baseline-x")
    result = _metering(home, "--db", str(db))
    assert result.exit_code != 0
    _assert_plain(result.output, home, "disk I/O", "503", "store_error", str(db))
    assert cli_failure.say("metering_store_unreadable") in result.output
    assert "disk I/O error" in _log(home)


def test_the_reader_error_is_plain_and_keeps_the_raw_text_apart(home: Path) -> None:
    db = _garbage(home / "records.db")
    with pytest.raises(MeteringRecordsUnavailableError) as raised:
        read_metering_records(db_path=db)
    _assert_plain(str(raised.value), home, str(db))
    assert str(db) in raised.value.detail


# --- onex local identity and init ---------------------------------------------------------


def _store(home: Path) -> Path:
    return home / "store" / "delegation.sqlite"


def _local(home: Path, *args: str) -> Result:
    return CliRunner().invoke(
        local_group, [*args, "--store", str(_store(home))], env={"HOME": str(home)}
    )


def test_a_malformed_stored_identity_is_not_echoed(home: Path) -> None:
    mint_local_tenant_identity(db_path=_store(home))
    planted = "not-a-uuid-xyzzy-/srv/secret"
    with sqlite3.connect(_store(home)) as conn:
        conn.execute(
            f"UPDATE {LOCAL_DEPLOYMENT_IDENTITY_TABLE} SET value = ? WHERE key = ?",
            (planted, LOCAL_TENANT_IDENTITY_KEY),
        )
    reset_local_tenant_identity_cache()
    result = _local(home, "identity")
    assert result.exit_code != 0
    _assert_plain(result.output, home, "xyzzy", "/srv/secret", "OMN-")
    assert cli_failure.say("local_identity_malformed") in result.output
    assert "xyzzy" in _log(home)


def test_an_identity_conflict_shows_no_tenant_uuid(home: Path) -> None:
    existing = mint_local_tenant_identity(db_path=_store(home)).tenant_uuid
    other = uuid4()
    result = _local(home, "init", "--tenant-id", str(other))
    assert result.exit_code != 0
    _assert_plain(result.output, home, str(existing), str(other), "OMN-")
    assert cli_failure.say("local_identity_conflict") in result.output
    assert str(other) in _log(home)


def test_a_tenant_id_that_is_not_a_uuid_is_not_echoed(home: Path) -> None:
    result = _local(home, "init", "--tenant-id", "my-private-tenant-name")
    assert result.exit_code != 0
    _assert_plain(result.output, home, "my-private-tenant-name")
    assert cli_failure.say("local_tenant_id_not_uuid") in result.output


def test_the_identity_error_message_is_plain_and_typed(home: Path) -> None:
    with pytest.raises(LocalTenantIdentityError) as raised:
        require_local_tenant_identity(db_path=_store(home))
    assert str(raised.value) == cli_failure.say("local_identity_absent")
    assert "OMN-" not in str(raised.value)
    assert "tenant" in raised.value.refusal.detail  # the detail field keeps its words


# --- the runtime lane ---------------------------------------------------------------------


def _lane_file(home: Path) -> Path:
    declare_local_runtime_lane(home=home)
    lane_id = next((home / ".omninode" / "config" / "local").iterdir()).name
    return local_runtime_lane_path(home=home, lane_id=lane_id)


def test_a_different_lane_file_shows_no_path_and_no_digest(home: Path) -> None:
    path = _lane_file(home)
    path.write_bytes(b'{"changed": "by the person"}')
    result = _local(home, "init")
    assert result.exit_code != 0
    _assert_plain(result.output, home, str(path))
    assert cli_failure.say("lane_file_differs", file=cli_failure.shown_path(path)) in (
        result.output
    )
    assert "sha256" in _log(home)


def test_a_lane_file_others_can_read_shows_no_mode_and_a_short_chmod(
    home: Path,
) -> None:
    path = _lane_file(home)
    path.chmod(0o644)
    result = _local(home, "init")
    assert result.exit_code != 0
    _assert_plain(result.output, home, "0644", "0o644")
    shown = cli_failure.shown_path(path)
    assert f"chmod 600 {shown}" in result.output
    assert shown.startswith("~/")


def test_a_damaged_onex_config_shows_no_parser_text(home: Path) -> None:
    (home / ".onex").mkdir()
    (home / ".onex" / "config.yaml").write_text("config_source: [unclosed\n  : :\n")
    result = _local(home, "init")
    assert result.exit_code != 0
    _assert_plain(result.output, home, "line ", "column", "expected")
    assert (
        cli_failure.say("lane_config_unreadable", file="~/.onex/config.yaml")
        in result.output
    )
    assert _log(home), "the parser text was not kept for support"


def test_another_config_source_shows_no_value(home: Path) -> None:
    (home / ".onex").mkdir()
    (home / ".onex" / "config.yaml").write_text("config_source: hidden-source-q\n")
    result = _local(home, "init")
    assert result.exit_code != 0
    _assert_plain(result.output, home, "hidden-source-q")
    assert (
        cli_failure.say("lane_config_source_taken", file="~/.onex/config.yaml")
        in result.output
    )
    assert "hidden-source-q" in _log(home)


def test_the_lane_error_stays_typed(home: Path) -> None:
    path = _lane_file(home)
    path.chmod(0o666)
    with pytest.raises(LocalRuntimeLaneError) as raised:
        declare_local_runtime_lane(home=home)
    assert "0666" not in str(raised.value)


# --- onex dashboard -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("bind", "word"),
    [
        ("evil.example.com:9", "dashboard_bind_host"),
        ("8.8.8.8:9000", "dashboard_bind_host"),
        ("justahostname", "dashboard_bind_format"),
        ("127.0.0.1:notaport", "dashboard_bind_port"),
        ("127.0.0.1:99999", "dashboard_bind_port"),
    ],
)
def test_a_bad_dashboard_bind_is_not_echoed(home: Path, bind: str, word: str) -> None:
    overlay = home / "overlay.yaml"
    overlay.write_text(f'dashboard:\n  bind: "{bind}"\n')
    result = CliRunner().invoke(
        dashboard_command, ["--overlay", str(overlay)], env={"HOME": str(home)}
    )
    assert result.exit_code != 0
    _assert_plain(result.output, home, bind, "evil.example.com", "99999", "notaport")
    assert cli_failure.say(word) in result.output
    assert bind.split(":")[0] in _log(home)


def test_the_reserved_dashboard_port_is_named_without_the_value_typed(
    home: Path,
) -> None:
    from omnimarket.nodes.node_local_dashboard_serve_effect.models import (
        model_local_dashboard as model,
    )

    port = model._STANDALONE_API_PORT
    overlay = home / "overlay.yaml"
    overlay.write_text(f'dashboard:\n  bind: "127.0.0.1:{port}"\n')
    result = CliRunner().invoke(
        dashboard_command, ["--overlay", str(overlay)], env={"HOME": str(home)}
    )
    assert result.exit_code != 0
    _assert_plain(result.output, home, "127.0.0.1", "projection")
    assert cli_failure.say("dashboard_bind_reserved", port=port) in result.output


# --- onex setup ---------------------------------------------------------------------------


def test_a_runtime_failure_in_setup_shows_no_runtime_text(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = (
        f"Node 'node_onex_setup_effect' hosted in process ended failed: "
        f"PermissionError: [Errno 13] Permission denied: '{home}/.onex/settings.json'"
    )

    def refuse(*_: object, **__: object) -> dict[str, object]:
        raise ModelOnexError(message=raw)

    monkeypatch.setattr(setup_cli.ModelRunNodeHosted, "run", staticmethod(refuse))
    request = ModelOnexSetupRequest.model_construct(key=None)
    result = CliRunner().invoke(
        _command_around(lambda: setup_cli._run_through_runtime(request)),
        [],
        env={"HOME": str(home)},
    )
    assert result.exit_code != 0
    _assert_plain(result.output, home, "PermissionError", "settings.json", "hosted")
    assert cli_failure.say("setup_runtime_failed") in result.output
    assert "PermissionError" in _log(home)


def _command_around(body: Any) -> Any:
    import click

    @click.command()
    def around() -> None:
        body()

    return around


# --- onex update --------------------------------------------------------------------------


def _handler(home: Path) -> HandlerOnexUpdate:
    env = home / "tools" / "omninode-onex"
    env.mkdir(parents=True)
    return HandlerOnexUpdate(tool_env=env, home=home)


def _update(handler: HandlerOnexUpdate, home: Path, monkeypatch: Any) -> Result:
    monkeypatch.setattr(update_cli, "HandlerOnexUpdate", lambda: handler)
    return CliRunner().invoke(
        update_cli.update_command, ["--yes"], env={"HOME": str(home)}
    )


def _plan() -> ModelOnexUpdatePlan:
    return ModelOnexUpdatePlan(
        status=EnumOnexUpdateStatus.UPDATE,
        installed="0.0.3",
        target="0.0.4",
        changes=(
            ModelOnexPinChange(name="omninode-onex", installed="0.0.3", target="0.0.4"),
        ),
    )


def _applying(handler: HandlerOnexUpdate, monkeypatch: Any, **patched: Any) -> None:
    monkeypatch.setattr(handler, "plan", lambda _request: _plan())
    monkeypatch.setattr(handler, "_uv", lambda: "/usr/bin/uv")
    monkeypatch.setattr(handler, "_added_requirements", lambda: [])
    monkeypatch.setattr(handler, "_dashboard_running", lambda: False)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **_k: subprocess.CompletedProcess(a, 0, "", ""),
    )
    # uv itself, and the check of what it made, run through _run; here both succeed.
    monkeypatch.setattr(handler, "_run", lambda *_a, **_k: 0)
    for name, value in patched.items():
        monkeypatch.setattr(handler, name, value)


def test_an_install_that_made_nothing_shows_no_tool_folder(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler = _handler(home)
    _applying(handler, monkeypatch)
    result = _update(handler, home, monkeypatch)
    assert result.exit_code != 0
    _assert_plain(result.output, home, "tools", "omninode-onex/")
    assert "onex 0.0.3 is still installed" in " ".join(result.output.split())
    assert str(home) in _log(home)


def test_a_broken_new_install_shows_no_stderr_and_no_uv_folders(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler = _handler(home)

    def cannot_load(command: list[str], output: IO[str], *_a: Any, **_k: Any) -> int:
        if command[0] == "/usr/bin/uv":
            return 0
        output.write("Traceback\nImportError: no name 'x' in '/srv/tools/lib/x.py'\n")
        return 1

    _applying(handler, monkeypatch, _run=cannot_load)
    monkeypatch.setattr(
        handler_onex_update,
        "installed_versions",
        lambda env: {"omninode-onex": "0.0.3" if env == handler._env else "0.0.4"},
    )
    result = _update(handler, home, monkeypatch)
    assert result.exit_code != 0
    _assert_plain(result.output, home, "ImportError", "/srv/tools", "UV_TOOL_DIR")
    assert (
        cli_failure.say("update_new_cannot_start", target="0.0.4", now="0.0.3")
        in result.output
    )
    assert "ImportError" in _log(home)


def test_an_index_that_will_not_answer_shows_no_url(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler = _handler(home)
    secret_index = "https://user:hunter2@pypi.example.test/pypi"
    monkeypatch.setattr(handler, "_requirements", lambda: [])
    monkeypatch.setattr(
        handler, "_installed_versions", lambda: {"omninode-onex": "0.0.3"}
    )

    def down(_url: str, **_: object) -> dict[str, object]:
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(httpx, "get", down)
    monkeypatch.setattr(update_cli, "HandlerOnexUpdate", lambda: handler)
    result = CliRunner().invoke(
        update_cli.update_command,
        ["--index-url", secret_index],
        env={"HOME": str(home)},
    )
    assert result.exit_code != 0
    _assert_plain(result.output, home, "hunter2", "pypi.example.test", "http")
    assert cli_failure.say("update_page_offline", now="0.0.3") in result.output
    assert "onex 0.0.3 still works." in result.output


def test_a_version_the_index_cannot_give_shows_no_url(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler = _handler(home)
    monkeypatch.setattr(handler, "_requirements", lambda: [])
    monkeypatch.setattr(
        handler, "_installed_versions", lambda: {"omninode-onex": "0.0.3"}
    )

    def down(_url: str, **_: object) -> dict[str, object]:
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(httpx, "get", down)
    monkeypatch.setattr(update_cli, "HandlerOnexUpdate", lambda: handler)
    result = CliRunner().invoke(
        update_cli.update_command,
        ["--to", "0.0.9", "--index-url", "https://user:hunter2@pypi.example.test/pypi"],
        env={"HOME": str(home)},
    )
    assert result.exit_code != 0
    _assert_plain(result.output, home, "hunter2", "pypi.example.test", "http")
    said = cli_failure.say("update_page_offline", now="0.0.3")
    assert said in result.output
    assert "onex 0.0.3 still works." in result.output


def test_a_version_that_is_not_a_release_is_not_echoed(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler = _handler(home)
    monkeypatch.setattr(handler, "_requirements", lambda: [])
    monkeypatch.setattr(
        handler, "_installed_versions", lambda: {"omninode-onex": "0.0.3"}
    )
    monkeypatch.setattr(update_cli, "HandlerOnexUpdate", lambda: handler)
    result = CliRunner().invoke(
        update_cli.update_command,
        ["--to", "banana-/srv/x", "--index-url", "https://pypi.example.test/pypi"],
        env={"HOME": str(home)},
    )
    assert result.exit_code != 0
    _assert_plain(result.output, home, "banana", "/srv/x")
    assert cli_failure.say("update_not_a_release", now="0.0.3") in result.output


def test_an_error_that_is_not_the_updates_own_shows_the_generic_sentence(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler = _handler(home)

    def raw(_request: object) -> None:
        raise ModelOnexError(message="Errno 2 at /srv/someone/.config/x")

    monkeypatch.setattr(handler, "plan", raw)
    result = _update(handler, home, monkeypatch)
    assert result.exit_code != 0
    _assert_plain(result.output, home, "/srv/someone")
    assert cli_failure.say("cli_failed_try_doctor") in result.output
    assert "/srv/someone" in _log(home)
