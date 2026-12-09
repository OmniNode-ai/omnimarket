# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A failed model add saves nothing, and model errors read plainly (OMN-26620).

Failure modes:
  S1  a local model whose first test fails stays declared or recorded (AC52).
  S2  a failed add disturbs what was saved before it (AC52).
  S3  a key whose first test fails is stored, or replaces a working one (AC52).
  S4  the add prints a store path or a credential id (AC52).
  E1  add, test or list prints routing codes instead of what to do (AC51).
  E2  the detail is lost: --verbose no longer shows it (AC51).
  R1  an add that was rolled back reads as saved (review of f8cca3e7).
  R2  a silent model is not said in AC51's sentence.
  R3  the app shows a failed add's routing codes or a terminal command.
  R4  a failed openai_compatible add with --url leaves a key or a base URL.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml
from click.testing import CliRunner

from omnimarket.cli.cli_secret import models_group
from omnimarket.handlers import handler_model_keys as model_keys
from omnimarket.handlers import openai_compatible_endpoint as endpoints
from omnimarket.handlers.routing import byok_model_discovery
from omnimarket.inference.local_byok_credential_adapter import (
    LocalByokCredentialStore,
    resolve_local_byok_credential_models,
    resolve_local_byok_credential_ref,
)
from omnimarket.nodes.node_model_setup_effect.models.model_model_setup_result import (
    ModelModelTestResult,
)
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from tests.unit.cli.test_model_setup_local_url_omn21162 import server

pytestmark = pytest.mark.unit

__all__ = ["server"]

_HANDLER = "omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup"
_A = "stub-coder-local"
_B = "local-stub-b"
_KEY_A = "openai/stub-chat-model"
_KEY_B = "google/gemma-4-31b-it:free"
_FIRST_KEY = "sk-or-v1-synthetic-first-omn26620"
_SECOND_KEY = "sk-or-v1-synthetic-second-omn26620"
_REF = "llm.openrouter.api_key"


def _framed(cause: str, reason: str = "every_rung_failed") -> str:
    """A pinned test's failure line, as ``onex delegate`` writes it."""
    return (
        f"onex delegate failed: returned_to_caller: {reason}; no model you chose "
        f"finished the task; do the task in this session (reason: {reason}; last "
        "error: pinned_backend_failed: the run is pinned to backend 'local-url' and "
        f"does not move to another backend: {cause})\n"
    )


_UNREACHABLE = _framed(
    "endpoint http://127.0.0.1:9/v1/chat/completions failed health probe",
    "no_rung_reachable",
)
_FAILURES = {
    "unreachable": (_UNREACHABLE, "did not respond"),
    "wrong-model": (
        _framed(
            "model_attribution_mismatch: configured model_name='x' is not in the "
            "served ids ['y'] reported by http://127.0.0.1:9/v1/models (OMN-16419)"
        ),
        "does not offer",
    ),
    "key-refused": (
        _framed(
            "Delegation refused: credential_rejected for the backend's provider "
            "credential on backend 'http://127.0.0.1:9/v1/chat/completions'"
        ),
        "refused",
    ),
    "quality": (
        _framed("quality gate vetoed the answer", "quality_veto"),
        "not with what the test asked",
    ),
    "unknown": (_framed("something nobody has seen"), "did not pass"),
}
_CODES = (
    "returned_to_caller",
    "do the task in this session",
    "pinned_backend_failed",
    "no_rung_reachable",
    "every_rung_failed",
    "quality_veto",
    "model_attribution_mismatch",
    "credential_rejected",
    "backend",
    "local-url",
    "tenant",
    "OMN-",
)


class _Pinned:
    """The pinned test delegation: ``failing`` maps a model to its failure line."""

    def __init__(self, tmp_path: Path, state: Path) -> None:
        self.tmp_path = tmp_path
        self.state = state
        self.failing: dict[str, str] = {}

    def __call__(
        self, backend_id: str, model: str | None = None
    ) -> tuple[int, str, str]:
        local = next(
            (
                b["model_name"]
                for b in _backends(self.state)
                if b["backend_id"] == backend_id
            ),
            None,
        )
        tested = model or local
        if tested is None:
            # Amended 2026-12-06 (OMN-26620 Amendment 23, item 13): Anthropic's
            # default row is the native one, backend id "byok-anthropic-native".
            provider = (
                backend_id.removeprefix("byok-")
                .removesuffix("-native")
                .replace("-", "_")
            )
            tested = resolve_local_byok_credential_models(provider)[0]
        if tested in self.failing:
            return 1, "", self.failing[tested]
        receipt = self.tmp_path / f"run-{uuid4().hex}" / "receipt.json"
        receipt.parent.mkdir()
        receipt.write_text(
            json.dumps(
                {
                    "status": "success",
                    "backend_id": backend_id,
                    "model": tested,
                    "endpoint": "stub",
                }
            ),
            encoding="utf-8",
        )
        return 0, "hello\n", f"receipt: {receipt}\n"


@pytest.fixture
def state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    db_path = state_dir / "delegation.sqlite"
    monkeypatch.setattr(f"{_HANDLER}.default_evidence_db_path", lambda: db_path)
    monkeypatch.setattr(
        "omnimarket.inference.local_byok_credential_adapter.default_evidence_db_path",
        lambda: db_path,
    )
    monkeypatch.setenv(
        "BIFROST_OVERLAY_PATH", str(state_dir / "bifrost_overrides.yaml")
    )
    monkeypatch.setattr(
        byok_model_discovery,
        "get_models_json",
        lambda **_: {"data": [{"id": _KEY_A}, {"id": _KEY_B}]},
    )
    return state_dir


@pytest.fixture
def pinned(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, state: Path) -> _Pinned:
    fake = _Pinned(tmp_path, state)
    monkeypatch.setattr(f"{_HANDLER}.run_pinned_delegation", fake)
    return fake


def _backends(state: Path) -> list[dict[str, Any]]:
    path = state / "bifrost_overrides.yaml"
    if not path.exists():
        return []
    return list(yaml.safe_load(path.read_text("utf-8")).get("backends") or [])


def _models(*args: str, key: str | None = None) -> Any:
    return CliRunner().invoke(models_group, list(args), input=key)


def _row(provider: str) -> dict[str, Any]:
    shown = _models("list", "--json")
    assert shown.exit_code == 0, shown.output
    rows = [json.loads(line) for line in shown.output.splitlines()]
    return next(row for row in rows if row["provider"] == provider)


def _add_local(server: str, *models: str) -> Any:
    named = [part for model in models for part in ("--model", model)]
    return _models("add", "local", "--url", server, *named)


def _add_key(key: str, model: str) -> Any:
    return _models("add", "openrouter", "--model", model, key=key)


def _stored_key(provider: str = "openrouter") -> str | None:
    ref = f"llm.{provider}.api_key"
    return asyncio.run(LocalByokCredentialStore().get_secret(ref))


def _plain(text: str) -> None:
    assert [code for code in _CODES if code in text] == [], text


def test_failed_add_saves_nothing(server: str, state: Path, pinned: _Pinned) -> None:
    pinned.failing = {"no-such-model": _FAILURES["wrong-model"][0]}
    done = _add_local(server, "no-such-model")
    assert done.exit_code == 1, done.output
    assert "no-such-model" in done.output
    assert "Nothing was saved" in done.output
    assert _backends(state) == []
    assert _row("local")["set_up"] is False
    assert _row("local")["last_test"] is None


@pytest.mark.parametrize("models", [(_B,), (_A, _B)], ids=["alone", "beside-a-pass"])
def test_a_failed_add_leaves_what_was_there(
    server: str, state: Path, pinned: _Pinned, models: tuple[str, ...]
) -> None:
    assert _add_local(server, _A).exit_code == 0
    overlay = (state / "bifrost_overrides.yaml").read_text("utf-8")
    before = _row("local")
    pinned.failing = {_B: _UNREACHABLE}
    assert _add_local(server, *models).exit_code == 1
    assert (state / "bifrost_overrides.yaml").read_text("utf-8") == overlay
    assert _row("local") == before


@pytest.mark.parametrize("provider", ["openrouter", "openai", "gemini", "anthropic"])
def test_invalid_key_not_stored_any_provider(pinned: _Pinned, provider: str) -> None:
    pinned.failing = {_KEY_A: _FAILURES["key-refused"][0]}
    done = _models("add", provider, "--model", _KEY_A, key="synthetic-omn26620-bad")
    assert done.exit_code == 1, done.output
    assert "Nothing was saved" in done.output
    assert _stored_key(provider) is None
    assert resolve_local_byok_credential_ref(provider) is None
    assert _row(provider)["set_up"] is False
    assert _row(provider)["last_test"] is None


def test_a_failed_replacement_keeps_the_working_key(pinned: _Pinned) -> None:
    assert _add_key(_FIRST_KEY, _KEY_A).exit_code == 0
    before = _row("openrouter")
    pinned.failing = {_KEY_B: _UNREACHABLE}
    done = _add_key(_SECOND_KEY, _KEY_B)
    assert done.exit_code == 1, done.output
    assert isinstance(done.exception, SystemExit), done.exception
    assert _stored_key() == _FIRST_KEY
    assert resolve_local_byok_credential_models("openrouter") == (_KEY_A,)
    assert _row("openrouter") == before


def test_no_credential_id_or_path_in_output(state: Path, pinned: _Pinned) -> None:
    done = _add_key(_FIRST_KEY, _KEY_A)
    assert done.exit_code == 0, done.output
    ref = resolve_local_byok_credential_ref("openrouter")
    assert ref is not None
    for hidden in (ref, _REF, str(state), "delegation.sqlite", "route key"):
        assert hidden not in done.output


@pytest.mark.parametrize("kind", list(_FAILURES))
def test_model_errors_plain(server: str, pinned: _Pinned, kind: str) -> None:
    raw, said = _FAILURES[kind]
    pinned.failing = {_B: raw}
    added = _add_local(server, _B)
    assert added.exit_code == 1, added.output
    pinned.failing = {}
    assert _add_local(server, _A).exit_code == 0
    pinned.failing = {_A: raw}
    tested = _models("test", "local")
    listed = _models("list")
    for done in (added, tested, listed):
        _plain(done.output)
        assert said in done.output, done.output
    assert "onex models" in tested.output + listed.output


@pytest.mark.parametrize("command", [("test", "local"), ("list",)])
def test_verbose_keeps_the_detail(
    server: str, pinned: _Pinned, command: tuple[str, ...]
) -> None:
    assert _add_local(server, _A).exit_code == 0
    pinned.failing = {_A: _UNREACHABLE}
    _models("test", "local")
    shown = _models(*command, "--verbose")
    assert "returned_to_caller" in shown.output, shown.output


def test_a_server_that_answers_nothing_is_said_plainly(
    state: Path, pinned: _Pinned
) -> None:
    pinned.failing = {_A: _UNREACHABLE}
    done = _add_local("http://127.0.0.1:9", _A)
    assert done.exit_code == 1, done.output
    _plain(done.output)
    assert (
        "No model answered: the local model at http://127.0.0.1:9 did not respond. "
        "Check it is running, then add it again." in done.output
    ), done.output
    assert "Nothing was" in done.output
    assert _backends(state) == []


def test_models_test_says_the_silent_model_in_the_whole_sentence(
    server: str, pinned: _Pinned
) -> None:
    """R2."""
    assert _add_local(server, _A).exit_code == 0
    pinned.failing = {_A: _UNREACHABLE}
    done = _models("test", "local")
    assert re.search(
        r"No model answered: the local model at http://\S+ did not respond\. "
        r"Check it is running, then run onex models test\.",
        done.output,
    ), done.output


def test_a_failed_add_says_the_silent_model_and_no_test_command(
    server: str, pinned: _Pinned
) -> None:
    """R2. Nothing was saved, so there is nothing to test."""
    pinned.failing = {_A: _UNREACHABLE}
    done = _add_local(server, _A)
    assert done.exit_code == 1, done.output
    assert "No model answered: the local model" in done.output, done.output
    assert "then run onex models test" not in done.output
    assert "Nothing was saved." in done.output


@pytest.mark.parametrize("status", ["not_set_up", "failed"])
def test_a_rolled_back_add_never_reads_as_saved(
    monkeypatch: pytest.MonkeyPatch, state: Path, status: str
) -> None:
    """R1. The CLI keeps exactly what ``add_key`` keeps."""
    result = ModelModelTestResult(
        provider="openrouter",
        status=status,
        tested_at="2026-12-05T00:00:00+00:00",
        model=_KEY_A,
    )
    monkeypatch.setattr(model_keys, "add_key", lambda *_a, **_k: result)
    done = _add_key(_FIRST_KEY, _KEY_A)
    assert done.exit_code == 1, done.output
    assert "Nothing was saved." in done.output, done.output


@pytest.mark.parametrize("kind", list(_FAILURES))
def test_the_app_says_a_failed_add_without_codes_or_commands(kind: str) -> None:
    """R3."""
    raw, said = _FAILURES[kind]
    row = {
        "provider": "local",
        "status": "failed",
        "model": _A,
        "reason": raw,
        "endpoint": "http://127.0.0.1:9/v1/chat/completions",
    }
    line = cli_tui._not_saved(("models", "add", "local"), [row])
    assert line is not None
    _plain(line)
    assert said.removeprefix("not with ") in line, line
    assert "onex " not in line
    assert "--" not in line


def _add_endpoint(url: str, key: str) -> Any:
    return _models("add", "openai_compatible", "--url", url, "--model", _KEY_A, key=key)


def test_a_failed_openai_compatible_add_stores_no_key_and_no_url(
    state: Path, pinned: _Pinned
) -> None:
    """R4."""
    pinned.failing = {_KEY_A: _UNREACHABLE}
    done = _add_endpoint("http://127.0.0.1:9/v1", _FIRST_KEY)
    assert done.exit_code == 1, done.output
    assert "Nothing was saved." in done.output, done.output
    assert _stored_key("openai_compatible") is None
    assert resolve_local_byok_credential_ref("openai_compatible") is None
    assert endpoints.stored_base_url("openai_compatible") is None


def test_a_failed_openai_compatible_replacement_keeps_the_key_and_url(
    state: Path, pinned: _Pinned
) -> None:
    """R4."""
    first = _add_endpoint("http://127.0.0.1:9/v1", _FIRST_KEY)
    assert first.exit_code == 0, first.output
    url = endpoints.stored_base_url("openai_compatible")
    assert url is not None
    pinned.failing = {_KEY_A: _UNREACHABLE}
    done = _add_endpoint("http://127.0.0.1:10/v1", _SECOND_KEY)
    assert done.exit_code == 1, done.output
    assert _stored_key("openai_compatible") == _FIRST_KEY
    assert endpoints.stored_base_url("openai_compatible") == url
