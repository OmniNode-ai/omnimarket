# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 30, AC189: a model written in the settings file, not added in
onex, shows and works everywhere.

Found 2026-12-22: ``onex models list``, the Models page and the TUI's own check kept
only the models onex had added. And a model written exactly as onex's own refusal
shows (``local-coder`` alone) was refused for an ordinary question, because on a
machine with no declared input sizes the ladder's local tier is empty (since
2026-11-18). The commands, the pages and the run here are the real ones; only the
model server's answer is a stand-in.

Failure modes:
  H1   the list says "not set up" for a model that answers.
  H2   the Models page has no row for it, or does not say it is from the file.
  H3   the TUI counts no model, so it refuses a task the model would answer.
  H4   with only the entry onex's refusal shows, an ordinary question is refused.
  H5   an entry under a name of the person's own is refused.
  H6   an entry that answers no chat, or that another onex command wrote, is listed.
  H7   one model written for two kinds of task is listed twice.
  H8   it answers although a model was added in onex, or the list says it would.
  H9   onex changes what the person wrote, or does not say where to change it.
  H10  the list says to test it, and the test cannot reach it.
  H11  the list says it stands in for an added model that stopped working, and a
       run does not ask it (OMN-23413 AC22: what is added in onex answers alone).
  H12  left in the file beside an added model, it fails ``onex models test``, is
       counted as not tested, or stands among the models a run asks.
  H13  a command prints a log line about the file under its own words.
  H14  the only key added in onex failed its test, so a run asks the file's model,
       and the list or the page says it is not used.
  H15  a key that works, for a provider onex has no route of its own to (OpenAI),
       is passed over for the file's model.
  H16  beside a named connection the file's model is tested, or listed as in use.
  H17  with two in the file, onex picks one for each task: one that some kind of
       task asks is called not used, or is left out of a test or of the list.
  H18  a model both added in onex and written in the file is two models.
  H19  the file now names another model, and the test of the one before is shown
       for it.
  H20  of two added in onex the first one answers, and the list shows only that
       the second one's test failed.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml
from click.testing import CliRunner

from omnimarket.cli.cli_secret import secret_group
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    LocalDelegationDispatchPort,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers import (
    handler_delegation_routing as routing,
)
from omnimarket.nodes.node_model_setup_effect.cli_model_group import models_group
from omnimarket.nodes.node_model_setup_effect.models.model_endpoint_connection import (
    ModelEndpointConnection,
)
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from tests.helpers.tenant_registry import mirror_tenant_in_store
from tests.unit.cli.test_local_failed_skip_omn26620 import (
    _A,
    _ANSWER,
    _B,
    _HANDLER,
    _KEY_MODEL,
    _endpoint,
    _key,
    _local_row,
    _models,
    _Pinned,
    _rows,
    _test_local,
    _two_models,
    pinned,
    state,
)
from tests.unit.cli.test_model_setup_local_url_omn21162 import server
from tests.unit.nodes.node_onex_setup_effect import tui_parts
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    command,
    no_usage,
    offline,
    screen_text,
    settle,
    start,
    until,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _root, _type

from omnimarket.nodes.node_llm_delegation_call_effect import (  # isort: skip
    ModelLlmDelegationCallRequest,
    ModelLlmDelegationCallResult,
)

#: A name replaced in cli_tui is replaced in every file of the onex TUI (OMN-26620 AC203).
monkeypatch = tui_parts.monkeypatch

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

__all__ = ["offline", "pinned", "pytestmark", "server", "state"]

_FILE = "bifrost_overrides.yaml"
_MARK = "settings file"
_CUSTOMER = str(uuid4())
_ONE_COMMAND = threading.Lock()


def _entry(
    server: str, name: str = "local-coder", model: str = _A, **more: Any
) -> dict[str, Any]:
    """An entry as onex's own "declare a local model" sentence shows it."""
    return {
        "backend_id": name,
        "endpoint_url": _endpoint(server),
        "model_name": model,
        **more,
    }


def _own(server: str, name: str = "my-server", **more: Any) -> dict[str, Any]:
    """An entry under a name of the person's own, with all the fields that needs."""
    fields = {
        "provider": "local",
        "tier": "local",
        "timeout_ms": 60000,
        "max_tokens": 512,
        "secret_ref": None,
        **more,
    }
    return _entry(server, name, **fields)


def _write(state: Path, *entries: dict[str, Any]) -> Path:
    path = state / _FILE
    text = yaml.safe_dump({"backends": list(entries)}, sort_keys=False)
    path.write_text(f"# my own models\n{text}", encoding="utf-8")
    return path


def _listed() -> str:
    """The Local Provider's lines of ``onex models list``."""
    shown = _models("list")
    assert shown.exit_code == 0, shown.output
    lines = shown.output.splitlines()
    first = next(i for i, line in enumerate(lines) if line.startswith("Local"))
    more: list[str] = []
    for line in lines[first + 1 :]:
        if not line.startswith("  "):
            break
        more.append(line)
    return "\n".join([lines[first], *more])


class _Answers:
    """The model's side of a run: records who was asked, and answers."""

    def __init__(self, *, keyed: bool = False) -> None:
        self.asked: list[tuple[str, str]] = []
        self.keyed = keyed

    def __call__(
        self, request: ModelLlmDelegationCallRequest
    ) -> ModelLlmDelegationCallResult:
        assert self.keyed or request.secret_ref is None, request.secret_ref
        self.asked.append((request.model_id, request.endpoint_ref))
        return ModelLlmDelegationCallResult(
            request_id=request.request_id,
            success=True,
            content=_ANSWER,
            served_model_id=request.model_id,
            tokens_in=11,
            tokens_out=22,
        )


@pytest.fixture(autouse=True)
def own_connections(monkeypatch: pytest.MonkeyPatch, state: Path) -> None:
    """The named connections of the machine these tests run on are not theirs."""
    monkeypatch.setattr(
        "omnimarket.nodes.node_model_setup_effect.handlers"
        ".handler_endpoint_connections.default_evidence_db_path",
        lambda: state / "delegation.sqlite",
    )


@pytest.fixture
def customers_machine(monkeypatch: pytest.MonkeyPatch, state: Path) -> Path:
    """An install with no house settings: no declared input sizes and no key."""
    for name in (
        "ONEX_SKILL_OVERLAY_ROOTS",
        "BIFROST_CONTRACT_PATH",
        "DELEGATION_ROUTING_TIERS_PATH",
        "TASK_CLASS_CONTRACT_PATH",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        routing, "api_key_ref_available", lambda api_key_ref, **_: not api_key_ref
    )
    routing._load_bifrost_endpoints.cache_clear()
    return state


def _ask(
    tmp_path: Path, task_type: str, *, keyed: bool = False
) -> tuple[_Answers, dict[str, Any]]:
    """``onex delegate`` for one question, up to the call to the model."""
    answers = _Answers(keyed=keyed)
    store = tmp_path / "evidence.sqlite"
    mirror_tenant_in_store(store, _CUSTOMER)
    port = LocalDelegationDispatchPort(
        effect_handler=answers, evidence_db_path=store, effect_process_boundary=False
    )
    result: dict[str, Any] = asyncio.run(
        port.dispatch(
            prompt="explain the tradeoff",
            task_type=task_type,
            correlation_id=uuid4(),
            max_tokens=256,
            source_file_path=None,
            source_session_id=None,
            wait=True,
            execution_timeout_seconds=240,
            terminal_delivery_margin_seconds=60,
            quality_contract_mode="extend_task_class",
            acceptance_criteria=(),
            tenant_id=_CUSTOMER,
        )
    )
    return answers, result


class _RealModels(Backend):
    """The TUI's runner, with onex's real ``models`` commands behind it."""

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:1] != ("models",):
            return await super().capture(argv, stdin)
        self.calls.append(argv)
        self.stdins.append(stdin)

        def run() -> tuple[int, str, str]:
            with _ONE_COMMAND:  # CliRunner takes the process's own stdout
                done = CliRunner().invoke(models_group, list(argv[1:]))
            return done.exit_code, done.stdout, ""

        return await asyncio.to_thread(run)


def test_ac189_the_list_shows_it_and_says_where_it_is_kept(
    server: str, state: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """H1, H13."""
    _write(state, _entry(server))
    shown = _listed()
    assert "not set up" not in shown, shown
    assert _A in shown, shown
    assert _MARK in shown, shown
    assert _FILE in shown, shown
    row = _local_row()
    assert row["set_up"] is True
    assert row["models"] == [_A]
    assert _A in _models("list", "--ladder", "--json").output
    logged = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert not logged, logged


def _in_the_tui(
    monkeypatch: pytest.MonkeyPatch,
    look: Callable[[Any, cli_tui.OnexTui, _RealModels], Awaitable[None]],
) -> None:
    """``look`` at the real TUI, over the real ``models`` commands."""
    backend = _RealModels()
    monkeypatch.setattr(cli_tui, "HandlerOnexCommand", lambda: backend)
    monkeypatch.setattr(cli_tui, "sign_in_required", lambda: False)
    monkeypatch.setattr(cli_tui, "signed_in_account", lambda: None)
    monkeypatch.setattr(cli_tui, "who_and_how", lambda _node: (None, ""))

    async def usage() -> Any:
        return no_usage()

    async def run() -> None:
        the_app = cli_tui.OnexTui(
            root=_root,
            runner=backend,
            load_status=cli_tui.load_status,
            load_usage=usage,
        )
        async with the_app.run_test(size=(140, 40)) as pilot:
            await start(pilot)
            assert await until(pilot, lambda: the_app._status_read, 30)
            await look(pilot, the_app, backend)

    asyncio.run(run())


async def _models_page(pilot: Any, the_app: cli_tui.OnexTui) -> tuple[str, str]:
    """Every row of the Models page, and its Details."""
    await command(pilot, "model")
    await until(pilot, lambda: bool(the_app.screen.query("#model-text")), 10)
    await settle(pilot, 20)
    page = the_app.screen
    rows = [
        str(cell)
        for table in page.query("#mt-rows")
        for key in table.rows
        for cell in table.get_row(key)
    ]
    details = str(page.query_one("#model-text").render())
    return " ".join(rows), " ".join(details.split())


def test_ac189_the_tui_counts_it_lists_it_and_sends_it_a_task(
    monkeypatch: pytest.MonkeyPatch, server: str, state: Path
) -> None:
    """H2, H3."""
    _write(state, _entry(server))

    async def look(pilot: Any, the_app: cli_tui.OnexTui, backend: _RealModels) -> None:
        assert the_app._status.models == 1
        await _type(pilot, "explain a mutex")
        await pilot.press("enter")
        await until(
            pilot, lambda: any(c[:1] == ("delegate",) for c in backend.calls), 10
        )
        await settle(pilot)
        sent = [call for call in backend.calls if call[:1] == ("delegate",)]
        assert len(sent) == 1, backend.calls
        rows, details = await _models_page(pilot, the_app)
        assert _A in rows, rows
        assert _MARK in rows, rows
        assert _FILE in details, details

    _in_the_tui(monkeypatch, look)


def test_ac189_the_models_page_sets_a_model_left_in_the_file_apart(
    monkeypatch: pytest.MonkeyPatch, server: str, pinned: _Pinned, state: Path
) -> None:
    """H12."""
    _write(state, _entry(server))
    added = _models("add", "local", "--url", server, "--model", _B)
    assert added.exit_code == 0, added.output

    async def look(pilot: Any, the_app: cli_tui.OnexTui, backend: _RealModels) -> None:
        assert the_app._status.models == 1
        await _models_page(pilot, the_app)
        lines = screen_text(the_app).splitlines()
        at = {
            name: next(n for n, line in enumerate(lines) if name in line)
            for name in (_B, "NOT USED", _A)
        }
        assert at[_B] < at["NOT USED"] < at[_A], "\n".join(lines)
        header = next(line for line in lines if "1 provider" in line)
        assert "not tested" not in header, header
        await pilot.press("down")
        backend.calls.clear()
        await pilot.press("t")
        await settle(pilot, 12)
        assert not [c for c in backend.calls if "test" in c], backend.calls
        assert f"{_A} is in the {_MARK}" in screen_text(the_app), screen_text(the_app)

    _in_the_tui(monkeypatch, look)


@pytest.mark.parametrize("task_type", ["document", "research", "reasoning"])
@pytest.mark.parametrize("written", [_entry, _own], ids=["shipped-name", "own-name"])
def test_ac189_an_ordinary_question_is_answered_by_it(
    customers_machine: Path, server: str, tmp_path: Path, written: Any, task_type: str
) -> None:
    """H4, H5."""
    _write(customers_machine, written(server))
    answers, result = _ask(tmp_path, task_type)
    assert answers.asked[:1] == [(_A, _endpoint(server))], result
    assert result["status"] == "completed", result.get("error_message")


def test_ac189_an_entry_that_answers_no_chat_is_not_listed(
    server: str, state: Path
) -> None:
    """H6."""
    named = ModelEndpointConnection(
        connection_id="lab", provider="local", url=server, models=(_B,)
    )
    _write(
        state,
        _entry(server, "local-embedding", "embedder"),
        _own(server, "my-embedder", capabilities=["embedding"]),
        _own(server, "my-cloud", tier="cheap_cloud"),
        _own(server, "only-when-named", explicit_pin_only=True),
        _own(server, named.backend_id(_B)),
    )
    assert "not set up" in _listed(), _listed()
    row = _local_row()
    assert (row["set_up"], row["models"], row["local_models"]) == (False, [], [])


def test_ac189_a_model_written_twice_is_listed_once(server: str, state: Path) -> None:
    """H7: the setup guide writes one model for both of onex's local names."""
    _write(state, _entry(server), _entry(server, "local-heavy-reasoning"))
    assert _local_row()["models"] == [_A]
    assert _listed().count(f"models: {_A}") == 1, _listed()


def test_ac189_a_model_added_in_onex_still_answers_alone(
    customers_machine: Path, server: str, pinned: _Pinned, tmp_path: Path
) -> None:
    """H8, H11."""
    _write(customers_machine, _entry(server))
    added = _models("add", "local", "--url", server, "--model", _B)
    assert added.exit_code == 0, added.output
    assert _local_row()["models"] == [_B]
    ladder = _models("list", "--ladder", "--json").output
    assert _B in ladder, ladder
    assert _A not in ladder, ladder
    answers, _ = _ask(tmp_path, "research")
    assert {model for model, _ in answers.asked} == {_B}
    asked_about = [m for on in cli_tui.server_models(_rows()).values() for m in on]
    assert asked_about == [("local", _B)]
    pinned.failing = {"local-url"}
    _models("test", "local")
    ladder = _models("list", "--ladder", "--json").output
    assert _A not in ladder, ladder
    assert _B not in ladder, ladder
    answers, result = _ask(tmp_path, "research")
    assert answers.asked == [], result


def test_ac189_a_model_left_in_the_file_fails_no_test(
    server: str, pinned: _Pinned, state: Path
) -> None:
    """H12."""
    _write(state, _entry(server))
    pinned.failing = {"local-coder"}
    _key()
    every = _models("test")
    assert every.exit_code == 0, every.output
    assert _A not in every.output, every.output
    added = _models("add", "local", "--url", server, "--model", _B)
    assert added.exit_code == 0, added.output
    local = _models("test", "local")
    assert local.exit_code == 0, local.output
    assert _A not in local.output, local.output
    shown = _listed()
    assert f"[models: {_B}]" in shown, shown
    assert _A in shown.split(_FILE)[1], shown


@pytest.mark.parametrize(
    "asked",
    [
        ("remove", "local"),
        ("remove", "local", "--model", _A),
        ("first", "local", _A),
        ("reorder", "local", _A),
    ],
    ids=["remove-all", "remove", "first", "reorder"],
)
def test_ac189_onex_never_changes_it(
    server: str, state: Path, asked: tuple[str, ...]
) -> None:
    """H9."""
    path = _write(state, _entry(server))
    before = path.read_bytes()
    done = _models(*asked)
    assert done.exit_code != 0, done.output
    assert _MARK in done.output, done.output
    assert _FILE in done.output, done.output
    assert path.read_bytes() == before


def _in_use() -> list[bool]:
    """Whether the list calls each model of the file one that a run asks."""
    kept = [m for m in _local_row()["local_models"] if m["kept_in"]]
    return [not model["not_used"] for model in kept]


def test_ac189_when_the_only_key_failed_it_is_used_and_said_to_be(
    monkeypatch: pytest.MonkeyPatch,
    customers_machine: Path,
    server: str,
    pinned: _Pinned,
    tmp_path: Path,
) -> None:
    """H14."""
    _write(customers_machine, _entry(server))
    _key()
    pinned.failing = {"byok-openrouter"}
    failed = _models("test", "openrouter")
    assert failed.exit_code != 0, failed.output
    answers, _ = _ask(tmp_path, "research")
    assert [model for model, _ in answers.asked] == [_A]
    assert _A in _models("list", "--ladder", "--json").output
    assert _in_use() == [True]
    assert "not used" not in _listed(), _listed()

    async def look(pilot: Any, the_app: cli_tui.OnexTui, backend: _RealModels) -> None:
        await _models_page(pilot, the_app)
        assert "NOT USED" not in screen_text(the_app), screen_text(the_app)

    _in_the_tui(monkeypatch, look)


@pytest.mark.parametrize("provider", ["openrouter", "openai"])
def test_ac189_a_key_that_works_answers_alone(
    customers_machine: Path, server: str, tmp_path: Path, provider: str
) -> None:
    """H15."""
    _write(customers_machine, _entry(server))
    stored = CliRunner().invoke(
        secret_group,
        ["set", f"llm.{provider}.api_key", "--model", _KEY_MODEL],
        input="a-made-up-key-never-printed",
    )
    assert stored.exit_code == 0, stored.output
    assert _A not in _models("list", "--ladder", "--json").output
    assert _in_use() == [False]
    assert "not used" in _listed(), _listed()
    answers, result = _ask(tmp_path, "research", keyed=True)
    assert _A not in [model for model, _ in answers.asked], result


def test_ac189_beside_a_named_connection_it_is_neither_used_nor_tested(
    monkeypatch: pytest.MonkeyPatch, server: str, pinned: _Pinned, state: Path
) -> None:
    """H16."""
    _write(state, _entry(server))
    monkeypatch.setattr(
        f"{_HANDLER}.read_named_connections", lambda: ({"connection_id": "lab"},)
    )
    assert _A not in _models("list", "--ladder", "--json").output
    assert _in_use() == [False]
    every = _models("test")
    assert _A not in every.output, every.output


@pytest.mark.parametrize(
    "names",
    [
        ("my-server", "local-coder"),
        ("local-heavy-reasoning", "local-coder"),
        ("my-server", "local-coder", "local-heavy-reasoning"),
    ],
    ids=["own-and-shipped", "both-shipped", "all-three"],
)
def test_ac189_each_model_of_the_file_a_task_asks_is_said_to_be_used(
    customers_machine: Path, server: str, tmp_path: Path, names: tuple[str, ...]
) -> None:
    """H17: which one answers depends on the kind of task."""
    models = dict(zip(names, (_A, _B, "third-model"), strict=False))
    _write(
        customers_machine,
        *(
            (_own if name == "my-server" else _entry)(server, name, model_name=model)
            for name, model in models.items()
        ),
    )
    asked: set[str] = set()
    for kind in ("code_generation", "document", "research"):
        answers, result = _ask(tmp_path, kind)
        one = {model for model, _ in answers.asked}
        assert len(one) == 1, result  # and no other after it, its answer refused or not
        asked |= one
    assert len(asked) == 2, asked  # these kinds are not all given to one of them
    used = {m["model"] for m in _local_row()["local_models"] if not m["not_used"]}
    assert asked <= used, used
    assert "onex picks one for each task" in _listed(), _listed()
    ladder = _models("list", "--ladder", "--json").output.splitlines()
    order = [(rung["model"], rung["position"]) for rung in map(json.loads, ladder)]
    # None is tried after another one failed, so none is said to come second.
    assert order == [(model, 1) for model in models.values()]


def test_ac189_a_test_asks_each_model_of_the_file(
    server: str, pinned: _Pinned, state: Path
) -> None:
    """H17: a task may be given to the one that does not work, so the list says it."""
    _write(state, _own(server, model_name=_B), _entry(server))
    _test_local(pinned, "local-coder")
    tests = [model["last_test"] for model in _local_row()["local_models"]]
    assert [test and test["status"] for test in tests] == ["passed", "failed"]
    shown = _listed()
    assert "last test FAILED" in shown, shown
    assert f"on {_A}" in shown, shown


def test_ac189_the_models_page_says_onex_picks_one_of_two(
    monkeypatch: pytest.MonkeyPatch, server: str, state: Path
) -> None:
    """H17, on the page."""
    _write(state, _own(server, model_name=_B), _entry(server))

    async def look(pilot: Any, the_app: cli_tui.OnexTui, backend: _RealModels) -> None:
        assert the_app._status.models == 2
        await _models_page(pilot, the_app)
        lines = screen_text(the_app).splitlines()
        assert not [line for line in lines if "NOT USED" in line], "\n".join(lines)
        at = [
            next(n for n, line in enumerate(lines) if words in line)
            for words in (_B, _A, "onex picks one of these for each task")
        ]
        assert at == sorted(at), "\n".join(lines)

    _in_the_tui(monkeypatch, look)


def test_ac189_one_that_is_also_added_in_onex_is_that_one(
    server: str, pinned: _Pinned, state: Path
) -> None:
    """H18."""
    _write(state, _entry(server))
    added = _models("add", "local", "--url", server, "--model", _A)
    assert added.exit_code == 0, added.output
    models = _local_row()["local_models"]
    assert [(m["model"], m["kept_in"]) for m in models] == [(_A, None)]


def test_ac189_the_models_page_never_changes_it(
    monkeypatch: pytest.MonkeyPatch, server: str, pinned: _Pinned, state: Path
) -> None:
    """H9, and a failed test of the one in use does not put it under Skipped."""
    _write(state, _entry(server))
    _test_local(pinned, "local-coder")
    assert "last test FAILED" in _listed(), _listed()

    async def look(pilot: Any, the_app: cli_tui.OnexTui, backend: _RealModels) -> None:
        await _models_page(pilot, the_app)
        assert "SKIPPED" not in screen_text(the_app), screen_text(the_app)
        page = the_app.screen
        for key in ("enter", "x"):
            backend.calls.clear()
            await pilot.press(key)
            await settle(pilot, 12)
            assert the_app.screen is page, key  # x asks nothing first
            said = " ".join(screen_text(the_app).split())
            assert f"{_A} is in the {_MARK}" in said, said
            assert [c for c in backend.calls if c[1] in ("first", "remove")] == []

    _in_the_tui(monkeypatch, look)


def test_ac189_its_test_reaches_it(server: str, pinned: _Pinned, state: Path) -> None:
    """H10."""
    _write(state, _entry(server))
    assert "not tested yet" in _listed(), _listed()
    _test_local(pinned)
    assert "last test passed" in _listed(), _listed()
    _test_local(pinned, "local-coder")
    shown = _listed()
    assert "last test FAILED" in shown, shown
    (record,) = (row["last_test"] for row in _local_row()["local_models"])
    assert (record["model"], record["endpoint"]) == (_A, _endpoint(server))
    assert [row["provider"] for row in _rows() if row["set_up"]] == ["local"]


@pytest.mark.parametrize("now", ["another-model", "another-beside"])
def test_ac189_the_test_of_another_model_is_not_its_own(
    server: str, pinned: _Pinned, state: Path, now: str
) -> None:
    """H19: the one the file names first now was never tested."""
    before = _entry(server)
    _write(state, before)
    _test_local(pinned, "local-coder")
    assert "last test FAILED" in _listed(), _listed()
    if now == "another-model":
        _write(state, _entry(server, model=_B))
        assert "not tested yet" in _listed(), _listed()
        assert _local_row()["last_test"] is None
    else:
        _write(state, _own(server, model_name=_B), before)
        assert f"on {_A}" in _listed(), _listed()
    model = _local_row()["local_models"][0]
    assert (model["model"], model["last_test"]) == (_B, None)


def test_ac189_the_test_of_the_first_one_added_comes_first(
    server: str, pinned: _Pinned, state: Path
) -> None:
    """H20."""
    _two_models(server)
    second = _local_row()["local_models"][1]
    assert second["model"] == _B
    _test_local(pinned, second["backend_id"])
    shown = _listed()
    assert "last test passed" in shown, shown
    assert _local_row()["last_test"]["model"] == _A
