# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 30 (AC188): "tasks today" counts the tasks a model was asked.

Seen 2026-12-23: with no model set up, four tasks were refused before anything was
sent. The TUI said "4 tasks today", and the day's bar gave them to a model that was
never asked.

Failure modes:
  T1  a task refused before it was sent is counted as a task, as a failure or in the
      day's bar.
  T2  a task that a model failed, or that went back to Claude after one, is left out.
  T3  where the day is a UTC day, its stored total still holds the refused task.
  T4  the Delegation page no longer counts the refused task that Claude did.
  T5  a task whose model's server was off is counted: no model was reached. One that
      a server answered with an error, or a second model answered, is left out.
  T6  a task whose only model was skipped, as it failed its last test, is counted:
      no model was asked. One that ended with no try kept for another reason, or
      in a store that keeps none, is left out.
  T7  a task that ended before its model was asked is counted: the key it needs
      is missing, its server does not have the model, no model was chosen for its
      key, its key has no model that onex uses, or it is larger than the model may
      take. One whose key was refused by the provider it was sent to is left out.
  T8  a task that a server answered with an error, with an error status or inside a
      normal reply, is left out, because the server's own text holds words that
      delegation uses for a try that was never sent.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from omnimarket import pricing
from omnimarket.enums.enum_secret_source import EnumSecretSource
from omnimarket.handlers.model_failure_words import NOT_ASKED
from omnimarket.handlers.routing.byok_model_discovery import (
    ModelByokModelDiscovery,
    describe_discovery_refusal,
    model_not_chosen_message,
)
from omnimarket.handlers.routing.byok_provider_backends import (
    resolve_byok_provider_backend,
)
from omnimarket.inference.provider_response_error import ModelProviderResponseError
from omnimarket.local_deployment.tenant_identity import mint_local_tenant_identity
from omnimarket.models.delegation.local_credential_refusal import (
    EnumLocalCredentialRefusalReason,
    ModelLocalCredentialRefusal,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    LocalDelegationDispatchPort,
)
from omnimarket.nodes.node_llm_delegation_call_effect import (
    ModelLlmDelegationCallRequest,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_llm_delegation_call as call,
)
from omnimarket.nodes.node_onex_setup_effect.cli_usage import read_usage
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_usage import (
    ModelTuiUsage,
)
from omnimarket.projection import sqlite_metering_summary
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter
from tests.unit.cli.test_hand_written_model_omn26620_a30 import (
    _B,
    _entry,
    _models,
    _Pinned,
    _test_local,
    _write,
    customers_machine,
    pinned,
    server,
    state,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    command,
    offline,
    one,
    start,
    text_in,
)

__all__ = [
    "customers_machine",
    "offline",
    "pinned",
    "pytestmark",
    "server",
    "state",
]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
CLAUDE = "session:abc"
TYPED = "unattributed:laptop"
REFUSED = "refused_before_dispatch"
#: Tries as delegation records them: a server that is off, one whose provider could
#: not name a model, one that broke off, one that answered with an error, an answer.
OFF, UNNAMED, CUT, BROKEN, ANSWERED = (
    {"failure_class": found, "http_status": status, "error_message": said}
    for found, status, said in (
        (
            "model_unavailable",
            None,
            "endpoint http://127.0.0.1:1/v1/chat/completions failed health probe",
        ),
        (
            "model_unavailable",
            None,
            "could not read openrouter's model list at https://openrouter.ai/api/v1/models"
            " to resolve this route's model; no request was sent",
        ),
        (
            "model_unavailable",
            None,
            "Server disconnected without sending a response.",
        ),
        ("model_unavailable", 503, "Server error '503 Service Unavailable'"),
        (None, 200, ""),
    )
)


@pytest.fixture
def zone(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[str], None]]:
    def use(name: str) -> None:
        monkeypatch.setenv("TZ", name)
        time.tzset()

    yield use
    monkeypatch.undo()
    time.tzset()


def _read(
    folder: Path,
    tasks: list[tuple[str | None, str | None]],
    tries: list[list[dict[str, object]] | None],
) -> ModelTuiUsage:
    """What the TUI reads from a store of today's tasks, each a (cause, lane), and
    of each one's tries."""
    db = folder / "delegation.sqlite"
    tenant = str(mint_local_tenant_identity(db_path=db).tenant_uuid)
    store = SqliteDatabaseAdapter(db)
    priced = pricing.resolve_baseline_model(overlay={}, store={}).model
    for n, (cause, lane) in enumerate(tasks):
        store.upsert(
            "delegation_events",
            "correlation_id",
            {
                "correlation_id": f"t{n}",
                "tenant_id": tenant,
                "created_at": (NOW - timedelta(minutes=60 - n)).isoformat(),
                "prompt_text": "p",
                "response_text": "r",
                "delegated_to": priced,
                "model_name": priced,
                "task_type": "",
                "terminal_failure_cause": cause,
                "caller_lane": lane,
                "tokens_input": 100,
                "tokens_output": 10,
                "cost_usd": "0.5",
                "attempt_history": tries[n],
            },
        )
    sqlite_metering_summary.refresh_metering_summary(
        db,
        tenant,
        priced,
        NOW,
    )
    return read_usage(db_path=db, tests_path=folder / "none.json", now=NOW)


@pytest.mark.parametrize("where", ["UTC", "Asia/Kolkata"])
@pytest.mark.parametrize("lane", [None, CLAUDE], ids=["typed", "from Claude"])
async def test_ac188_a_task_that_was_never_sent_is_no_task_of_today(
    tmp_path: Path, zone: Callable[[str], None], where: str, lane: str | None
) -> None:
    zone(where)
    got = await asyncio.to_thread(_read, tmp_path, [(REFUSED, lane)] * 4, [[]] * 4)
    the_app = app(reading=lambda: got)
    async with the_app.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "config")
        said = " ".join(text_in(the_app, one(the_app, "#page-title")).split())
    assert "0 tasks today" in said, said
    assert "failed" not in said, said
    bar = got.days[-1]
    assert (bar.tasks, bar.by_model) == (0, ())  # T1, T3
    assert got.kept_today == (4 if lane else 0)  # T4


@pytest.mark.parametrize("where", ["UTC", "Asia/Kolkata"])
def test_ac188_a_task_a_model_was_asked_still_counts(
    tmp_path: Path, zone: Callable[[str], None], where: str
) -> None:
    """T2."""
    zone(where)
    got = _read(
        tmp_path,
        [
            (None, None),
            ("every_rung_failed", None),
            ("returned_to_caller", CLAUDE),
            (REFUSED, None),
            (REFUSED, CLAUDE),
        ],
        [[ANSWERED], [BROKEN], [BROKEN], [], []],
    )
    assert (got.handled_today, got.kept_today, got.failed_today) == (1, 2, 1)
    assert got.tasks_today == 3
    bar = got.days[-1]
    assert (bar.tasks, bar.tokens, bar.spent_usd) == (3, 330, Decimal("1.5"))


@pytest.mark.parametrize("where", ["UTC", "Asia/Kolkata"])
def test_ac188_a_task_whose_models_were_all_off_is_no_task_of_today(
    tmp_path: Path, zone: Callable[[str], None], where: str
) -> None:
    """T5: a server that is off was never reached, one that answers with an error was."""
    zone(where)
    tries = [[OFF], [OFF, UNNAMED], [BROKEN], [CUT], [OFF, ANSWERED]]
    for n, lane in enumerate((TYPED, CLAUDE)):
        (folder := tmp_path / str(n)).mkdir()
        got = _read(folder, [("returned_to_caller", lane)] * len(tries), [*tries])
        assert got.tasks_today == 3
        assert got.days[-1].tasks == 3


def test_ac188_with_no_try_kept_only_a_task_given_back_is_no_task(
    tmp_path: Path,
) -> None:
    """T6: one that ran out of time may have asked a model, and an older store does
    not say."""
    causes = ("returned_to_caller", "timeout", "returned_to_caller")
    got = _read(tmp_path, [(cause, TYPED) for cause in causes], [[], [], None])
    assert got.tasks_today == 2
    assert got.days[-1].tasks == 2


def _found(outcome: str) -> ModelByokModelDiscovery:
    """What reading the models of a key came to."""
    return ModelByokModelDiscovery.model_validate(
        {"provider": "gemini", "plan": "free", "outcome": outcome, "listed_count": 3}
    )


def _found_no_model(outcome: str) -> str:
    """What a try records when none of its key's models is one that onex uses."""
    return describe_discovery_refusal(_found(outcome)) or ""


def _key_refusal(reason: EnumLocalCredentialRefusalReason) -> str:
    """What a try records when its key is missing, or was refused by the provider."""
    absent = reason is EnumLocalCredentialRefusalReason.CREDENTIAL_ABSENT
    return ModelLocalCredentialRefusal(
        reason=reason,
        credential_ref="env://A_KEY",
        backend_ref="https://a.example/v1/chat/completions",
        model_id="house-model:8b",
        correlation_id="c",
        http_status=None if absent else 401,
    ).message


@pytest.mark.parametrize(
    ("said", "tasks"),
    [
        (model_not_chosen_message("openrouter"), 0),
        (
            "input 9000 tokens exceeds backend local-coder's declared grounding budget"
            " of 4096 tokens; escalating rather than truncating.",
            0,
        ),
        (_found_no_model("no_match"), 0),
        (_key_refusal(EnumLocalCredentialRefusalReason.CREDENTIAL_ABSENT), 0),
        (_key_refusal(EnumLocalCredentialRefusalReason.CREDENTIAL_REJECTED), 1),
    ],
    ids=[
        "no model chosen",
        "larger than allowed",
        "no model of the key is used",
        "key missing",
        "key refused",
    ],
)
def test_ac188_a_try_that_was_never_sent_is_no_task_of_today(
    tmp_path: Path, said: str, tasks: int
) -> None:
    """T7."""
    refused = {"failure_class": "any", "http_status": None, "error_message": said}
    got = _read(tmp_path, [("every_rung_failed", TYPED)], [[OFF, refused]])
    assert got.tasks_today == tasks
    assert got.days[-1].tasks == tasks


def test_ac188_a_key_whose_models_could_not_be_read_is_no_task_of_today(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T7, in the words the call itself writes."""
    row = resolve_byok_provider_backend("gemini")
    assert row is not None
    monkeypatch.setattr(
        call,
        "resolve_api_key_with_source_loop_safe",
        lambda *_, **__: ("a", EnumSecretSource.LOCAL_STORE),
    )
    monkeypatch.setattr(
        call, "discover_byok_model_sync", lambda *_, **__: _found("inconclusive")
    )
    asked = ModelLlmDelegationCallRequest(
        request_id="r",
        correlation_id="c",
        causation_id="c",
        model_id="house-model:8b",
        endpoint_ref="https://a.example/v1/chat/completions",
        prompt_hash="h",
        timeout_seconds=5,
        secret_ref="env://A_KEY",
    )
    refused = call.HandlerLlmDelegationCall()._resolve_byok_model(
        asked, row, exclude=()
    )
    one = {
        "failure_class": "model_unavailable",
        "http_status": refused.http_status,
        "error_message": refused.error_message,
    }
    got = _read(tmp_path, [("every_rung_failed", TYPED)], [[one]])
    assert (got.tasks_today, got.days[-1].tasks) == (0, 0), one


@pytest.mark.parametrize("words", NOT_ASKED)
@pytest.mark.parametrize("status", [500, None], ids=["error status", "normal reply"])
def test_ac188_a_servers_own_words_do_not_hide_its_task(
    tmp_path: Path, status: int | None, words: str
) -> None:
    """T8."""
    said = (
        ModelProviderResponseError(message=words, code=502).as_error_message()
        if status is None
        else f"Server error '500 Internal Server Error' | provider response: {words}"
    )
    answered = {
        "failure_class": "model_unavailable",
        "http_status": status,
        "error_message": said,
    }
    got = _read(tmp_path, [("every_rung_failed", TYPED)], [[answered]])
    assert (got.tasks_today, got.days[-1].tasks) == (1, 1)


@pytest.mark.parametrize(
    "why",
    [
        "failed health probe",
        "failed its last test",
        "model_attribution_mismatch",
    ],
)
def test_ac188_a_run_that_reached_no_model_is_no_task_of_today(
    customers_machine: Path, server: str, pinned: _Pinned, tmp_path: Path, why: str
) -> None:
    """T5 to T7, through delegation's own call: what it records is read here."""
    if why == "failed health probe":
        _write(customers_machine, _entry("http://127.0.0.1:1"))
    elif why == "model_attribution_mismatch":
        _write(customers_machine, _entry(server, model="third-model"))
    else:
        added = _models("add", "local", "--url", server, "--model", _B)
        assert added.exit_code == 0, added.output
        _test_local(pinned, "local-url")
    db = tmp_path / "delegation.sqlite"
    tenant = str(mint_local_tenant_identity(db_path=db).tenant_uuid)
    port = LocalDelegationDispatchPort(
        evidence_db_path=db, effect_process_boundary=False
    )
    result = asyncio.run(
        port.dispatch(
            prompt="explain the tradeoff",
            task_type="research",
            correlation_id=uuid4(),
            max_tokens=256,
            source_file_path=None,
            source_session_id=None,
            wait=True,
            execution_timeout_seconds=240,
            terminal_delivery_margin_seconds=60,
            quality_contract_mode="extend_task_class",
            acceptance_criteria=(),
            tenant_id=tenant,
        )
    )
    assert result["status"] != "completed", result
    assert why in result["error_message"], result
    got = read_usage(
        db_path=db, tests_path=tmp_path / "none.json", now=datetime.now(UTC)
    )
    assert (got.handled_today, got.tasks_today) == (0, 0)
    assert got.days[-1].tasks == 0
