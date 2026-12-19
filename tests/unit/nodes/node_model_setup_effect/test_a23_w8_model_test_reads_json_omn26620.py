# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The model test reads the failure from the ``onex delegate --json`` stdout
(OMN-26620 Amendment 23, item 11).

``onex delegate --json`` now prints ONE plain line on stderr when a run fails
("No model answered: ..."), so the test cannot read "onex delegate failed: "
lines or a ``/receipt.json`` token there any more. The typed cause, the attempt
failure class and the run id are on stdout.

Failure modes, listed before the change:
  R1  the typed reason is lost: the test says "exited with status 1".
  R2  a 429 is not seen as a throttle, so a throttled model is marked failed and
      the next stored model is not tried.
  R3  a refused key or a 5xx is taken for a throttle.
  R4  the receipt is not found, so a run that did answer cannot be checked.
  R5  a run id from stdout is trusted as a path (``../``) and a file outside the
      run folders is read.
  R6  an older onex that still prints the old stderr lines stops working.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnimarket.nodes.node_model_setup_effect.handlers import handler_model_setup as hms

pytestmark = pytest.mark.unit

_RUN_ID = "1207feb0-1cca-4d28-b1ce-82d391fec71a"
_CORRELATION_ID = "5b0f1c2e-3d4a-4e6f-8a9b-0c1d2e3f4a5b"
_PLAIN_LINE = "No model answered: it did not answer."

# name -> (cause, reason, error, attempt failure_class, expected reason, throttled)
_CASES = {
    "no_key": (
        "no_provider_key",
        "no model configured",
        "Set PROVIDER_KEY to enable this backend",
        None,
        "no_provider_key: no model configured; Set PROVIDER_KEY to enable this backend",
        False,
    ),
    "key_refused": (
        "provider_key_rejected",
        "the provider refused the key",
        "HTTP 401 Unauthorized",
        "provider_auth_failed",
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 4): the provider's own
        # sentence about a refused key can carry part of the key, so the stored reason
        # is onex's plain words and drops the provider's "HTTP 401 Unauthorized".
        "provider_key_rejected: the provider refused the key",
        False,
    ),
    "http_429": (
        "rate_limited",
        "the provider is limiting requests",
        "HTTP 429 Too Many Requests",
        "rate_limited",
        "rate_limited: the provider is limiting requests; HTTP 429 Too Many Requests",
        True,
    ),
    "http_5xx": (
        "provider_error",
        "the provider had an error",
        "HTTP 503 Service Unavailable",
        "model_unavailable",
        "provider_error: the provider had an error; HTTP 503 Service Unavailable",
        False,
    ),
    "timeout": (
        "timeout",
        "no answer in time",
        "exceeded hard timeout of 60s",
        "timeout",
        "timeout: no answer in time; exceeded hard timeout of 60s",
        False,
    ),
}


def _stdout(cause: str, reason: str, error: str, failure_class: str | None) -> str:
    attempts = (
        [{"backend_id": "b1", "failure_class": failure_class, "error_message": error}]
        if failure_class
        else []
    )
    # The line the CLI prints (OMN-27610): the typed envelope names the node it ran
    # and both ids, and a dispatched failure carries the event envelope that delivered
    # the terminal (it has ``envelope_id``) in ``result.terminal_payload``.
    envelope = {
        "skill_name": "node_delegate_skill_orchestrator",
        "node_name": "node_delegate_skill_orchestrator",
        "status": "failed",
        "run_id": _RUN_ID,
        "correlation_id": _CORRELATION_ID,
        "exit_code": 1,
        "result_model": (
            "omnibase_infra.cli.model_receipt_runtime_summary.ModelReceiptRuntimeSummary"
        ),
        "result": {
            "workflow_result": "failed",
            "terminal_payload": {
                "envelope_id": "6d98083b-28f6-5848-8365-5ca1b8aa5fef",
                "payload": {
                    "attempts": attempts,
                    "status": "failed",
                    "terminal_failure_cause": cause,
                    "terminal_failure_reason": reason,
                    "error_message": error,
                },
            },
        },
    }
    return json.dumps(envelope) + "\n"


@pytest.fixture
def state_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    root = tmp_path / "state"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("ONEX_STATE_DIR", str(root))
    run = root / "runs" / _RUN_ID
    run.mkdir(parents=True)
    (run / "receipt.json").write_text(
        json.dumps(
            {
                "status": "failed",
                "backend_id": "b1",
                "run_id": _RUN_ID,
                "correlation_id": _CORRELATION_ID,
            }
        )
    )
    return root


@pytest.mark.parametrize("name", list(_CASES))
def test_the_typed_reason_comes_from_the_json(name: str) -> None:
    """R1."""
    cause, reason, error, klass, expected, _ = _CASES[name]
    assert hms._failure_reason(
        _stdout(cause, reason, error, klass), _PLAIN_LINE, 1
    ) == (expected)


@pytest.mark.parametrize("name", list(_CASES))
def test_the_throttle_flag_comes_from_the_json(name: str) -> None:
    """R2, R3: only a 429 throttles."""
    cause, reason, error, klass, _, throttled = _CASES[name]
    assert hms._was_throttled(_stdout(cause, reason, error, klass), _PLAIN_LINE) is (
        throttled
    )


def test_a_429_with_no_attempt_rows_is_still_a_throttle() -> None:
    """R2: the cause alone says it."""
    cause, reason, error, _, _, _ = _CASES["http_429"]
    assert hms._was_throttled(_stdout(cause, reason, error, None), _PLAIN_LINE)


@pytest.mark.parametrize("name", list(_CASES))
def test_the_receipt_is_found_from_the_run_id(name: str, state_root: Path) -> None:
    """R4: stderr has no path, so the run id on stdout names the run folder."""
    cause, reason, error, klass, _, _ = _CASES[name]
    receipt = hms._receipt(_PLAIN_LINE, _stdout(cause, reason, error, klass))
    assert receipt["run_id"] == _RUN_ID
    assert receipt["status"] == "failed"


def test_a_run_id_that_is_a_path_is_not_followed(
    state_root: Path, tmp_path: Path
) -> None:
    """R5."""
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "receipt.json").write_text('{"status": "success"}')
    evil = json.loads(_stdout("x", "y", "z", None))
    evil["run_id"] = "../../outside"
    assert hms._receipt(_PLAIN_LINE, json.dumps(evil)) == {}


def test_older_onex_stderr_lines_still_work(tmp_path: Path) -> None:
    """R6: no JSON, the old stderr lines."""
    receipt_path = tmp_path / "receipt.json"
    receipt_path.write_text('{"status": "success"}')
    stderr = (
        "onex delegate failed: rate_limited: slow down (run r1; full receipt "
        f"{receipt_path}; pass --json for the receipt as JSON)\n"
    )
    assert hms._failure_reason("", stderr, 1) == "rate_limited: slow down"
    assert hms._was_throttled("", stderr) is True
    assert hms._receipt(
        f"onex delegate: model m, 1.0 s, full receipt {receipt_path}"
    ) == {"status": "success"}
