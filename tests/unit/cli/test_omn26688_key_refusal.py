# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""No command reads a key for a provider onex knows and does not offer (OMN-26688 AC7).

``onex models add`` and ``onex setup`` are tested beside the ten providers. This is the
rest: ``onex secret set``, ``onex secret register-tenant-key``, ``onex models
default-model`` and what happens to a key that is already saved.

Failure modes, listed before the tests:
  R1  ``secret set`` reads, sends or stores a key for DeepSeek (the list that is
      switched off), Hopscotch (retired), ClinePass or DevPass (removed), with or
      without ``--force``, from a pipe or at a terminal
  R2  capitals, spaces, a name without a field, or the ``cred_...`` name of a route's
      copy of the key, also one of another tenant, get past the refusal
  R3  ``default-model`` reads the key of a provider outside the ten
  R5  the refusal goes too far: one of the ten, a name the platform keeps keys under, a
      name of a person's own server, or a secret that is no model key is refused
  R7  ``default-model`` answers differently for ``local`` or for a name that is no provider
  R8  ``register-tenant-key`` reads the key of a provider outside the ten
  S1  a refused command changes or deletes a saved key, or its route
  S2  a saved DeepSeek key can no longer be listed, tested, used or removed
  S3  after ``secret delete`` a copy of a ClinePass or DevPass key is left, or a record
      still says that it is registered
  S4  deleting one provider's key touches another's

The standard input fails the test when anything reads it. The commands, the store, the
routes and the records are real; the model lists and the test delegation are answered here.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from pydantic import SecretStr

from omnimarket.cli import cli_secret
from omnimarket.cli.cli_secret import models_group, secret_group
from omnimarket.handlers import handler_model_keys as model_keys
from omnimarket.handlers.routing.local_byok_route import resolve_pinned_byok_route
from omnimarket.inference.local_byok_credential_adapter import (
    LocalByokCredentialStore,
    registered_local_byok_providers,
)
from omnimarket.nodes.node_local_secret_store_effect.handlers import (
    handler_local_secret_store as store_handler,
)
from omnimarket.nodes.node_local_secret_store_effect.models.model_local_secret_request import (
    ModelLocalSecretRequest,
)
from tests.unit.routing.test_omn26688_ten_providers import (
    _MODEL,
    KEYED,
    _add_all_ten,
    _delegate,
    _key,
    _KeyInput,
    _Lists,
    _stored,
    lists,
    local_server,
    state,
)

__all__ = ["lists", "local_server", "state"]  # fixtures, used by name below

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_TYPED_KEY = _key("", "outside")
_HEX = "0123456789abcdef0123456789abcdef"
_OUTSIDE = pytest.mark.parametrize(
    "name",
    ["deepseek", "hopscotch", "cline-pass", "llmgateway"],
    ids=["catalog", "retired", "clinepass", "devpass"],
)
_REMOVED = pytest.mark.parametrize(
    "name", ["cline-pass", "llmgateway"], ids=["clinepass", "devpass"]
)


def _asked(group: Any, stdin: _KeyInput, *args: str) -> Any:
    return CliRunner().invoke(group, list(args), input=stdin)


def _said(done: Any) -> str:
    return " ".join(done.output.split())


def _refused(done: Any, name: str) -> None:
    """The sentence that ``onex setup`` says, naming the provider and the ten."""
    assert done.exit_code != 0, done.output
    said = _said(done)
    assert (
        f"{name} is not a provider onex can set up. Nothing was saved. Use one of "
        in said
    )
    assert "openai_compatible" in said.split("Use one of ", 1)[1]


def _everything() -> dict[str, str | None]:
    """Each name in the store with its value."""
    names = asyncio.run(LocalByokCredentialStore().list_keys())
    return {name: _stored(name) for name in names}


def _saved_before(name: str, key: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The key as a version that still offered the provider saved it: the named copy,
    the route's copy and the record of its registration."""
    with monkeypatch.context() as old:
        old.setattr(store_handler, "offered_provider", lambda _ref: name)
        result = store_handler.HandlerLocalSecretStore().handle(
            ModelLocalSecretRequest(
                operation="set",
                secret_ref=f"llm.{name}.api_key",
                value=SecretStr(key),
                model=_MODEL,
                model_chosen_by="customer",
            )
        )
        model_keys.fold_credential_events(result, LocalByokCredentialStore().db_path)
    assert list(_everything().values()).count(key) == 2
    assert _records(name) == ["active"]


def _records(provider: str) -> list[str]:
    """What the registration records of ``provider`` say about its keys."""
    db_path = LocalByokCredentialStore().db_path
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        return [
            "withdrawn" if revoked else "active"
            for (revoked,) in conn.execute(
                "SELECT revoked_at FROM tenant_inference_credentials WHERE provider = ?",
                (provider,),
            )
        ]


# ------------------------------------------------------------- onex secret set


@pytest.mark.parametrize("force", [(), ("--force",)], ids=["plain", "force"])
@_OUTSIDE
def test_ac7_secret_set_refuses_a_provider_outside_the_ten_before_its_key_is_read(
    name: str, force: tuple[str, ...], lists: _Lists
) -> None:
    """R1, from a pipe."""
    stdin = _KeyInput(f"{_TYPED_KEY}\n")
    ref = f"llm.{name}.api_key"
    done = _asked(secret_group, stdin, "set", ref, "--model", _MODEL, *force)

    _refused(done, name)
    assert stdin.asked == 0, "the key was read before the refusal"
    assert lists.calls == []
    assert _everything() == {}


@_OUTSIDE
def test_ac7_secret_set_opens_no_hidden_prompt_for_one_at_a_terminal(
    name: str, lists: _Lists, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R1, at a terminal; and the control: OpenAI does open the prompt."""
    prompts: list[str] = []

    def getpass(prompt: str = "") -> str:
        prompts.append(prompt)
        return KEYED[1].key

    monkeypatch.setattr("omnimarket.cli.cli_secret.getpass", getpass)
    monkeypatch.setattr(cli_secret, "_stdin_is_tty", lambda: True)
    _refused(_asked(secret_group, _KeyInput(""), "set", f"llm.{name}.api_key"), name)
    assert prompts == []

    _asked(secret_group, _KeyInput(""), "set", "llm.openai.api_key", "--model", _MODEL)
    assert prompts


@pytest.mark.parametrize(
    ("ref", "name"),
    [
        ("llm.DeepSeek.api_key", "deepseek"),
        ("LLM.deepseek.API_KEY", "deepseek"),
        ("llm.Cline-Pass.api_key", "cline-pass"),
        ("llm.deepseek.key.of.mine", "deepseek"),
        ("llm.deepseek", "deepseek"),
        ("llm.deepseek .api_key", "deepseek"),
        ("llm. cline-pass.api_key", "cline-pass"),
        (f"cred_localinstall_deepseek_{_HEX}", "deepseek"),
        (f"cred_acme_team_hopscotch_{_HEX}", "hopscotch"),
        (f"cred_acme-corp_cline-pass_{_HEX}", "cline-pass"),
        (f"cred_localinstall_DeepSeek_{_HEX}", "deepseek"),
    ],
)
def test_ac7_secret_set_refuses_every_spelling_of_such_a_provider(
    ref: str, name: str, lists: _Lists
) -> None:
    """R2."""
    stdin = _KeyInput(f"{_TYPED_KEY}\n")
    _refused(_asked(secret_group, stdin, "set", ref, "--force"), name)
    assert stdin.asked == 0, "the key was read before the refusal"
    assert (_everything(), lists.calls) == ({}, [])


@pytest.mark.parametrize(
    "ref",
    [
        *(f"llm.{one.stored}.api_key" for one in KEYED),
        "llm.zai.api_key",
        "llm.typesafe.api_key",
        "llm.vertex.api_key",
        "llm.local_small.api_key",
        "llm.my-deepseek.api_key",
        "slack.bot_token",
        f"cred_localinstall_openai_compatible_{_HEX}",
        f"cred_deepseek_openai_{_HEX}",
    ],
)
def test_ac7_secret_set_still_takes_every_other_name(ref: str, lists: _Lists) -> None:
    """R5. The last one is OpenAI's key of a tenant that is called deepseek."""
    (key, *_) = [
        *(one.key for one in KEYED if ref == f"llm.{one.stored}.api_key"),
        _TYPED_KEY,
    ]
    model = ("--model", _MODEL) if key != _TYPED_KEY else ()
    stdin = _KeyInput(f"{key}\n")
    done = _asked(secret_group, stdin, "set", ref, *model)

    assert stdin.asked > 0, done.output
    assert "is not a provider onex can" not in _said(done)
    if ref == "llm.openai_compatible.api_key":
        # As before: it is stored only with its address, by onex models add.
        assert "--url" in done.output
    else:
        assert done.exit_code == 0, done.output
        assert _stored(ref) == key


# --------------------------------------------------- onex models default-model


@pytest.mark.parametrize("name", ["deepseek", "DeepSeek", "hopscotch", "cline-pass"])
def test_ac7_default_model_refuses_a_provider_outside_the_ten(
    name: str, lists: _Lists
) -> None:
    """R3."""
    stdin = _KeyInput(f"{_TYPED_KEY}\n")
    _refused(_asked(models_group, stdin, "default-model", name), name.lower())
    assert stdin.asked == 0, "the key was read before the refusal"
    assert lists.calls == []


@pytest.mark.parametrize("name", ["openai", "zai", "ZAI"])
def test_ac7_default_model_still_reads_the_list_of_one_of_the_ten(
    name: str, lists: _Lists
) -> None:
    """R5, and the control for R3."""
    stdin = _KeyInput(f"{_TYPED_KEY}\n")
    _asked(models_group, stdin, "default-model", name)
    assert stdin.asked > 0
    assert len(lists.calls) == 1


@pytest.mark.parametrize(
    ("name", "code", "answer"),
    [
        ("local", 1, "Local Provider has no model list to read a default from"),
        ("ollama", 2, "'ollama' is not a provider onex offers. Use one of "),
        (" ", 2, "' ' is not a provider onex offers. Use one of "),
    ],
    ids=["local", "ollama", "blank"],
)
def test_ac7_default_model_answers_as_before_for_a_name_that_is_no_provider(
    name: str, code: int, answer: str, lists: _Lists
) -> None:
    """R7: the answers of the version before this change."""
    stdin = _KeyInput(f"{_TYPED_KEY}\n")
    done = _asked(models_group, stdin, "default-model", name)
    assert done.exit_code == code
    assert answer in _said(done)
    assert (stdin.asked, lists.calls) == (0, [])


# --------------------------------------------- onex secret register-tenant-key


@pytest.mark.parametrize("where", ["signed-in", "local", "central"])
@pytest.mark.parametrize(
    ("typed", "name"),
    [
        ("deepseek", "deepseek"),
        ("DeepSeek", "deepseek"),
        ("deepseek ", "deepseek"),
        ("\tdeepseek", "deepseek"),
        ("hopscotch", "hopscotch"),
        ("cline-pass", "cline-pass"),
        ("llmgateway", "llmgateway"),
    ],
)
def test_ac7_register_tenant_key_refuses_a_provider_outside_the_ten(
    typed: str,
    name: str,
    where: str,
    lists: _Lists,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R8, on each of its three ways to keep a key."""

    def nothing_goes_out(*_: Any, **__: Any) -> Any:
        raise AssertionError("the key was on its way out")

    if where == "signed-in":
        monkeypatch.setattr(cli_secret, "_signed_in_gateway", object)
    monkeypatch.setattr(cli_secret, "register_signed_in", nothing_goes_out)
    monkeypatch.setattr(cli_secret, "register_inference_credential", nothing_goes_out)
    stdin = _KeyInput(f"{_TYPED_KEY}\n")
    store = ("--store", "central") if where == "central" else ()
    done = _asked(
        secret_group,
        stdin,
        *("register-tenant-key", typed, "--tenant", "acme", "--model", _MODEL),
        *store,
    )

    _refused(done, name)
    assert stdin.asked == 0, "the key was read before the refusal"
    assert (_everything(), lists.calls) == ({}, [])


@pytest.mark.parametrize("name", ["openai", "my-own-gateway"])
def test_ac7_register_tenant_key_still_takes_every_other_provider(
    name: str, lists: _Lists, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R5, and the control for R8."""
    seen: list[str] = []

    async def registered(request: Any, **_: Any) -> Any:
        seen.append(request.provider)
        raise RuntimeError("stopped by the test before anything is stored")

    monkeypatch.setattr(cli_secret, "register_inference_credential", registered)
    monkeypatch.setattr(cli_secret, "_tenant_key_event_bus", object)
    stdin = _KeyInput(f"{_TYPED_KEY}\n")
    done = _asked(
        secret_group,
        stdin,
        *("register-tenant-key", name, "--tenant", "acme", "--model", _MODEL),
    )
    assert stdin.asked > 0, done.output
    assert "is not a provider onex can" not in _said(done)


# ------------------------------------------------------- a key already saved


def test_ac7_a_refused_command_leaves_every_saved_key_as_it_was(
    lists: _Lists, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S1."""
    for number, name in enumerate(("deepseek", "hopscotch", "cline-pass", "openai")):
        _saved_before(name, f"saved-key-{number}-of-the-test", monkeypatch)
    before = _everything()
    route = resolve_pinned_byok_route("byok-deepseek")
    assert route is not None
    (copy,) = [ref for ref in before if ref.startswith("cred_localinstall_deepseek_")]

    for name in ("deepseek", "hopscotch", "cline-pass"):
        for args in (
            (secret_group, "set", f"llm.{name}.api_key"),  # not: pass --force
            (secret_group, "set", f"llm.{name}.api_key", "--force"),
            (secret_group, "register-tenant-key", name, "--tenant", "acme"),
            (models_group, "default-model", name),
        ):
            stdin = _KeyInput(f"{_TYPED_KEY}\n")
            _refused(_asked(args[0], stdin, *args[1:]), name)
    _refused(_asked(secret_group, _KeyInput("x\n"), "set", copy, "--force"), "deepseek")

    assert _everything() == before
    assert resolve_pinned_byok_route("byok-deepseek") == route


def test_ac7_a_saved_deepseek_key_can_be_listed_tested_used_and_removed(
    lists: _Lists, state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S2."""
    key = "saved-deepseek-key-of-the-test"
    _saved_before("deepseek", key, monkeypatch)

    listed = _asked(models_group, _KeyInput(""), "list")
    assert [line for line in listed.output.splitlines() if line.startswith("DeepSeek ")]
    tested = _asked(models_group, _KeyInput(""), "test", "deepseek")
    assert tested.exit_code == 0, tested.output
    sent = _delegate("byok-deepseek", state, monkeypatch)
    assert sent.url.startswith("https://api.deepseek.com/")
    assert sent.headers["Authorization"] == f"Bearer {key}"

    removed = _asked(models_group, _KeyInput(""), "remove", "deepseek", "--allow-last")
    assert removed.exit_code == 0, removed.output
    assert _everything() == {}


@_REMOVED
def test_ac7_deleting_a_clinepass_or_devpass_key_leaves_nothing_of_it(
    name: str, lists: _Lists, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S3: one command by the name that ``onex secret list`` shows."""
    _saved_before(name, "saved-pass-key-of-the-test", monkeypatch)

    done = _asked(secret_group, _KeyInput(""), "delete", f"llm.{name}.api_key")

    assert done.exit_code == 0, done.output
    assert _everything() == {}
    assert name not in registered_local_byok_providers()
    assert _records(name) == ["withdrawn"]


def test_ac7_deleting_one_key_leaves_the_others(
    lists: _Lists, local_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S4: both ways round."""
    _add_all_ten(local_server)
    for name in ("cline-pass", "llmgateway", "deepseek"):
        _saved_before(name, f"saved-{name}-key-of-the-test", monkeypatch)
    before = _everything()

    def of(name: str) -> set[str]:
        return {
            ref
            for ref in before
            if ref == f"llm.{name}.api_key"
            or re.fullmatch(f"cred_localinstall_{name}_[0-9a-f]{{32}}", ref)
        }

    gone: set[str] = set()
    for name in ("cline-pass", "openai"):
        done = _asked(secret_group, _KeyInput(""), "delete", f"llm.{name}.api_key")
        assert done.exit_code == 0, done.output
        assert len(of(name)) == 2
        gone |= of(name)
        assert _everything() == {r: v for r, v in before.items() if r not in gone}
    assert _records("llmgateway") == ["active"]
