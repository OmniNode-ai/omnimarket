# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every model keeps its own test verdict and time (OMN-26620 AC68, AC72).

The operator's Providers page offers "t test again" under a failing model, and
its status counts the models. The independent review of that page found:

  E1  `t` tests only the first model, so the failure shown is never retried.
  E2  testing a second model of a key loses the first one's verdict.
  E3  a throttled test leaves no trace, so Last test stays at the old time.
  E4  a throttled test must still not turn into a verdict on the key.
  E5  removing a provider leaves its models' old verdicts behind.

The delegation is a stub printing what `onex delegate --json` prints. No network.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from omnimarket.cli.cli_secret import models_group
from omnimarket.handlers.model_catalog import stored_status_by_model
from omnimarket.handlers.routing import byok_model_discovery
from omnimarket.inference.local_byok_credential_adapter import (
    local_byok_key_test_failed,
    local_model_tests_path,
)
from omnimarket.nodes.node_onex_setup_effect.cli_usage import _tests as read_tests

pytestmark = pytest.mark.unit

_HANDLER = "omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup"
_KEY = "sk-or-v1-synthetic-omn26620-key-never-printed"
_A, _B = "vendor/stub-chat-model", "aion-labs/aion-2.0"


def _stub(tmp_path: Path, calls: list[str], **outcomes: str) -> Any:
    """``outcomes``: "throttled" or "failed" for the model named a or b."""
    by_model = {_A: outcomes.get("a", "passed"), _B: outcomes.get("b", "passed")}

    def run(backend_id: str, model: str | None = None) -> tuple[int, str, str]:
        asked = model or _A
        calls.append(asked)
        if by_model[asked] == "passed":
            path = tmp_path / "receipt.json"
            path.write_text(
                json.dumps(
                    {"status": "success", "backend_id": backend_id, "model": asked}
                )
            )
            return 0, "", f"receipt: {path.as_posix()}"
        throttled = by_model[asked] == "throttled"
        attempt = {
            "backend_id": backend_id,
            "failure_class": "rate_limited" if throttled else "model_error",
            "error_message": "429" if throttled else "the model failed",
        }
        out = json.dumps({"result": {"attempts": [attempt]}}) + "\n"
        return 1, out, f"onex delegate failed: {attempt['error_message']}\n"

    return run


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    db_path = tmp_path / "delegation.sqlite"
    monkeypatch.setattr(
        "omnimarket.inference.local_byok_credential_adapter.default_evidence_db_path",
        lambda: db_path,
    )
    monkeypatch.setattr(f"{_HANDLER}.default_evidence_db_path", lambda: db_path)
    monkeypatch.setattr(
        byok_model_discovery,
        "get_models_json",
        lambda **_: {"data": [{"id": _A}, {"id": _B}]},
    )
    monkeypatch.setattr(f"{_HANDLER}.run_pinned_delegation", _stub(tmp_path, []))
    added = CliRunner().invoke(
        models_group,
        ["add", "openrouter", "--model", _A, "--model", _B],
        input=_KEY,
    )
    assert added.exit_code == 0, added.output


def _test(monkeypatch: pytest.MonkeyPatch, run: Any, *flags: str) -> list[dict]:
    monkeypatch.setattr(f"{_HANDLER}.run_pinned_delegation", run)
    done = CliRunner().invoke(models_group, ["test", "openrouter", *flags, "--json"])
    return [
        json.loads(line) for line in done.output.splitlines() if line.startswith("{")
    ]


def _statuses() -> dict[str, str]:
    done = CliRunner().invoke(models_group, ["list", "--json"])
    rows = [json.loads(x) for x in done.output.splitlines() if x.startswith("{")]
    row = next(r for r in rows if r["provider"] == "openrouter")
    return {m: stored_status_by_model(row, m)[0] for m in row["models"]}


def test_each_model_is_tested_and_keeps_its_verdict(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """E1, E2."""
    calls: list[str] = []
    shown = _test(monkeypatch, _stub(tmp_path, calls, b="failed"), "--each-model")
    assert calls == [_A, _B]
    assert [(r["model"], r["status"]) for r in shown] == [
        (_A, "passed"),
        (_B, "failed"),
    ]
    assert _statuses() == {_A: "ready", _B: "failed"}
    assert local_byok_key_test_failed("openrouter") is False

    calls.clear()
    _test(monkeypatch, _stub(tmp_path, calls), "--each-model")
    assert calls == [_A, _B]
    assert _statuses() == {_A: "ready", _B: "ready"}


def test_the_plain_test_still_tests_one_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Control: the command the key flow and the terminal use is unchanged."""
    calls: list[str] = []
    assert len(_test(monkeypatch, _stub(tmp_path, calls))) == 1
    assert calls == [_A]


def test_a_throttled_test_moves_last_test_and_keeps_the_verdict(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """E3, E4."""
    _test(monkeypatch, _stub(tmp_path, []), "--each-model")
    path = local_model_tests_path()
    saved = json.loads(path.read_text())
    for record in saved.values():
        record["tested_at"] = "2026-12-01T12:00:00+00:00"
    path.write_text(json.dumps(saved))

    shown = _test(
        monkeypatch, _stub(tmp_path, [], a="throttled", b="throttled"), "--each-model"
    )
    assert {r["status"] for r in shown} == {"throttled"}
    providers, models = read_tests(path)
    assert providers["openrouter"].date().isoformat() != "2026-12-01"
    tried = models[f"openrouter\t{_B}"].tested_at
    assert tried is not None
    assert tried.date().isoformat() != "2026-12-01"
    assert _statuses() == {_A: "ready", _B: "ready"}
    assert local_byok_key_test_failed("openrouter") is False


def test_removing_the_provider_forgets_every_model_verdict(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """E5."""
    _test(monkeypatch, _stub(tmp_path, [], b="throttled"), "--each-model")
    removed = CliRunner().invoke(models_group, ["remove", "openrouter", "--allow-last"])
    assert removed.exit_code == 0, removed.output
    left = json.loads(local_model_tests_path().read_text())
    assert not [k for k in left if "openrouter" in k], left
