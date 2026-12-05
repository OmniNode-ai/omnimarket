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
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml
from click.testing import CliRunner

from omnimarket.cli.cli_secret import models_group
from omnimarket.handlers.routing import byok_model_discovery
from omnimarket.inference.local_byok_credential_adapter import (
    LocalByokCredentialStore,
    resolve_local_byok_credential_models,
    resolve_local_byok_credential_ref,
)
from tests.unit.cli.test_model_setup_local_url_omn21162 import server

pytestmark = pytest.mark.unit

__all__ = ["server"]

_HANDLER = "omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup"
_A = "qwen3-coder-30b"
_B = "llama-3.3-8b"
_KEY_A = "openai/gpt-5-nano"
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
            provider = backend_id.removeprefix("byok-")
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
    assert "did not respond" in done.output
    assert "Nothing was" in done.output
    assert _backends(state) == []
