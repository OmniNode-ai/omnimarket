# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 amendment 25 (AC167, AC168, AC170), review round 2 of ``onex secret``.

Failure modes this catches:
  W2-1  register-tenant-key shows a credential store error's text (an exception type name).
  W2-2  register-tenant-key shows the SQLite exception class name when the catalog write fails.
  W2-3  store-captured shows the store's detail (a path or exception name) for a refused write.
  W2-4  secret set / list crash on a broken store; the unreadable pending file and the second
        failure while saving it lose their raw text instead of logging it.
  W2-5  check-captured's credentials-file refusal and the bus opener refusal are untested, and
        the secret words are not in their block, not "onex CLI", or do not end with the fix.
"""

from __future__ import annotations

import asyncio
import re
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import click
import pytest
from click.testing import CliRunner
from omnibase_core.enums.enum_core_error_code import EnumCoreErrorCode
from omnibase_core.errors.model_onex_error import ModelOnexError

from omnimarket.cli import cli_secret
from omnimarket.handlers import handler_model_keys as model_keys
from omnimarket.handlers.cli_failure import LOG_NAME
from omnimarket.handlers.routing.gateway_tenant_key_client import (
    refusals_as_click_messages,
)
from omnimarket.nodes.node_captured_secret_store_effect.models.model_captured_secret_store_result import (
    EnumCapturedSecretStoreOutcome,
    ModelCapturedSecretStoreResult,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from omnimarket.nodes.node_projection_tenant_credentials import local_catalog_fold
from omnimarket.projection.credential_publisher import (
    CredentialStoreConfigurationError,
)

_YAML = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_onex_setup_effect/tui_design.yaml"
)
_RAW = (
    "OperationalError",
    "ValueError",
    "DatabaseError",
    "INFISICAL",
    "Errno",
    "credentials.json mode",
    "/srv/",
    "file is not a database",
    "Underlying error type",
)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: tmp_path))
    return tmp_path


def _log(home: Path) -> str:
    path = home / ".onex" / "logs" / LOG_NAME
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _plain(shown: str, home: Path) -> None:
    assert str(home) not in shown, shown
    for raw in _RAW:
        assert raw not in shown, (raw, shown)


def _word(name: str, **values: object) -> str:
    return str(tui_design().words[name]).format(**values)


def _store_misconfigured() -> None:
    raise CredentialStoreConfigurationError(
        "bootstrap INFISICAL_PROJECT_ID is malformed. Underlying error type: ValueError."
    )


def test_w2_1_a_credential_store_error_shows_one_sentence(home: Path) -> None:
    with pytest.raises(click.ClickException) as raised, refusals_as_click_messages():
        _store_misconfigured()
    assert raised.value.message == _word("cli_failed_try_doctor")
    _plain(raised.value.message, home)
    assert "Underlying error type: ValueError" in _log(home)


def test_w2_2_a_catalog_write_failure_hides_the_sqlite_class(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object) -> None:
        raise sqlite3.OperationalError("unable to open database file /srv/x.db")

    monkeypatch.setattr(local_catalog_fold, "apply_credential_registered", broken)
    response = SimpleNamespace(
        provider="openrouter",
        name="n",
        api_key_ref="cred_t_openrouter_1",
        plan=None,
        model=None,
        models=(),
        expected_version=1,
        expires_at=None,
        bound_host=None,
        workspace_id=None,
        base_url=None,
    )
    store = SimpleNamespace(db_path=home / ".onex" / "x.db")
    with pytest.raises(click.ClickException) as raised:
        local_catalog_fold.fold_registered_tenant_key(response, "t1", cast(Any, store))
    assert raised.value.message == _word(
        "secret_catalog_not_recorded", ref="cred_t_openrouter_1"
    )
    _plain(raised.value.message, home)
    assert "unable to open database file /srv/x.db" in _log(home)


@pytest.mark.parametrize(
    ("outcome", "word"),
    [
        (
            EnumCapturedSecretStoreOutcome.NOT_CONFIGURED,
            "secret_captured_not_configured",
        ),
        (EnumCapturedSecretStoreOutcome.MISCONFIGURED, "secret_captured_misconfigured"),
        (
            EnumCapturedSecretStoreOutcome.STORE_UNREACHABLE,
            "secret_captured_unreachable",
        ),
        (EnumCapturedSecretStoreOutcome.LOGIN_REFUSED, "secret_captured_login_refused"),
        (EnumCapturedSecretStoreOutcome.WRITE_REFUSED, "secret_captured_write_failed"),
        (EnumCapturedSecretStoreOutcome.WRITE_FAILED, "secret_captured_write_failed"),
    ],
)
def test_w2_3_store_captured_hides_the_detail(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    outcome: EnumCapturedSecretStoreOutcome,
    word: str,
) -> None:
    result = ModelCapturedSecretStoreResult(
        outcome=outcome, detail="OSError /srv/store/credentials.json mode 0644"
    )
    monkeypatch.setattr(
        cli_secret.HandlerCapturedSecretStore, "handle", lambda _self, _request: result
    )
    runner = CliRunner()
    shown = runner.invoke(cli_secret.secret_group, ["store-captured"], input="v\n")
    assert shown.exit_code != 0
    assert _word(word) in shown.output
    _plain(shown.output, home)
    assert "credentials.json mode 0644" in _log(home)


def test_w2_3_store_captured_success_shows_no_detail(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = ModelCapturedSecretStoreResult(
        outcome=EnumCapturedSecretStoreOutcome.EXISTS,
        reference="cap.ref.1",
        detail="Errno 17 /srv/x",
    )
    monkeypatch.setattr(
        cli_secret.HandlerCapturedSecretStore, "handle", lambda _self, _request: result
    )
    shown = CliRunner().invoke(cli_secret.secret_group, ["store-captured"], input="v\n")
    assert shown.exit_code == 0
    assert "cap.ref.1" in shown.output
    assert "Errno" not in shown.output


def _broken_store(monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(*_: object, **__: object) -> Any:
        raise sqlite3.DatabaseError("file is not a database")

    monkeypatch.setattr(cli_secret.LocalByokCredentialStore, "get_secret", broken)
    monkeypatch.setattr(cli_secret.LocalByokCredentialStore, "list_keys", broken)


def test_w2_4_list_on_a_broken_store_shows_one_sentence(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _broken_store(monkeypatch)
    result = CliRunner().invoke(cli_secret.secret_group, ["list"])
    assert result.exit_code != 0
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert _word("cli_failed_try_doctor") in result.output
    _plain(result.output, home)
    assert "file is not a database" in _log(home)


def test_w2_4_set_on_a_broken_store_shows_one_sentence(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _broken_store(monkeypatch)
    result = CliRunner().invoke(
        cli_secret.secret_group, ["set", "llm.openrouter.api_key"], input="k\n"
    )
    assert result.exit_code != 0
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert _word("cli_failed_try_doctor") in result.output
    _plain(result.output, home)
    assert "file is not a database" in _log(home)


def test_w2_4_an_unreadable_pending_file_is_logged(home: Path) -> None:
    pending = home / ".onex" / model_keys.PENDING_CREDENTIAL_EVENTS_NAME
    pending.parent.mkdir(parents=True)
    pending.write_text("{not json\n", encoding="utf-8")
    with pytest.raises(model_keys.ModelKeyRefusedError):
        model_keys._read_pending(pending)
    assert "{not json" in _log(home) or "Expecting" in _log(home)


def test_w2_4_the_second_failure_while_saving_is_logged(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _Event:
        def model_dump(self, mode: str = "json") -> dict[str, str]:
            return {}

    def broken(*_: object) -> None:
        raise sqlite3.OperationalError("first failure")

    def cannot_save(*_: object) -> None:
        raise OSError(28, "No space left on device")

    db = home / ".onex" / "store.db"
    db.parent.mkdir(parents=True)
    monkeypatch.setattr(model_keys, "_apply_events", broken)
    monkeypatch.setattr(model_keys, "_write_pending", cannot_save)
    monkeypatch.setattr(model_keys, "ModelCredentialRegisteredEvent", _Event)
    result = SimpleNamespace(
        events=(_Event(),), operation="set", secret_ref="llm.openrouter.api_key"
    )
    with pytest.raises(model_keys.ModelKeyRefusedError):
        model_keys.fold_credential_events(cast(Any, result), db)
    assert "No space left on device" in _log(home)


def test_w2_5_check_captured_credentials_file_refusal(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(_home: Path) -> None:
        raise ModelOnexError(
            message="credentials.json mode 0644 at /srv/store/credentials.json",
            error_code=EnumCoreErrorCode.VALIDATION_ERROR,
        )

    monkeypatch.setattr(cli_secret, "reader_for_this_machine", refused)
    result = CliRunner().invoke(cli_secret.secret_group, ["check-captured", "ref.one"])
    assert result.exit_code != 0
    assert _word("secret_credentials_file_refused") in result.output
    _plain(result.output, home)
    assert "credentials.json mode 0644" in _log(home)


def test_w2_5_a_changed_bus_opener_shows_one_sentence(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.delegated_test_loop import lane_bus

    def changed(bus: str, lane: str) -> Any:
        raise AssertionError("never called")

    monkeypatch.setattr(lane_bus, "open_lab_run_bus", changed)
    monkeypatch.setattr(cli_secret, "_tenant_key_event_bus", lambda: None)
    monkeypatch.setattr(cli_secret, "_environment_names_broker", lambda: False)

    async def register(_bus: Any) -> None:
        return None

    with pytest.raises(click.ClickException) as raised:
        asyncio.run(cli_secret._register_on_declared_bus(register, lane="lane-a"))
    assert raised.value.message == _word("secret_bus_opener_changed")
    assert "bus lane" in raised.value.message
    assert "bus" in _log(home)


def _secret_block() -> dict[str, str]:
    text = _YAML.read_text(encoding="utf-8")
    block = text.split("# a25 words: secret and model keys\n", 1)[1].split(
        "  # a25 words:", 1
    )[0]
    names = re.findall(r"^  ([a-z0-9_]+):", block, re.MULTILINE)
    words = tui_design().words
    return {n: str(words[n]) for n in names}


_MINE = {
    "secret_bus_lane_failed",
    "secret_bus_opener_changed",
    "secret_reader_not_configured",
    "secret_captured_request_invalid",
    "secret_credentials_file_refused",
    "secret_review_gateway_options",
    "secret_catalog_not_recorded",
    "secret_captured_not_configured",
    "secret_captured_misconfigured",
    "secret_captured_unreachable",
    "secret_captured_login_refused",
    "secret_captured_write_failed",
    "model_key_plan_barred",
    "model_key_pending_unreadable",
    "model_key_pending_not_applied",
    "model_key_page_not_updated_saved",
    "model_key_page_not_updated_lost",
}


def test_w2_5_the_secret_words_sit_in_their_own_block() -> None:
    assert set(_secret_block()) >= _MINE, sorted(_MINE - set(_secret_block()))


@pytest.mark.parametrize("name", sorted(_MINE))
def test_w2_5_the_secret_words_are_plain_onex_cli_sentences(name: str) -> None:
    text = _secret_block()[name]
    if name == "model_key_plan_barred":
        assert text.startswith("Nothing was stored."), text
        return
    assert text.startswith("The onex CLI ") or text.startswith("{ref} is "), text
    assert not re.search(r"\bthe app\b", text, re.IGNORECASE)
    assert not re.search(r"\bonex (could|has|review)", text), text
    assert text.endswith("."), text
