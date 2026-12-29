# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""onex and one cloud environment show the same providers, and a key moves only on a yes (OMN-28737).

Three real HTTP servers on this computer stand in for dev, staging and prod; the cloud key is read
from a real ~/.onex in an empty home.

Failure modes, listed before the code:
  L1  a provider is missing, is shown in the wrong place, or its cloud models lose their order.
  L2  a revoked key, or an older key of the same provider, is shown as the one in the cloud.
  L3  a list that could not be read is shown as "not in the cloud".
  K1  a key goes to another environment, or twice.
  K2  something is sent without a yes, on a yes to another key, environment or team (changed in
      another window while the question was open), signed out, without a cloud key, with one of another environment, on "only my own models", or when turned off.
  K3  the provider key is in a log, a result, a URL, a header, a command or a second request.
  K4  no answer is told as "saved" or "not saved" without looking, or the key is sent again.
  M1  a change made from a stale version overwrites the newer one.
  M2  a change without an answer is told as failed although the cloud has it.
  S1  a server of 8 December breaks the list or a change instead of showing the names.
  P1  one of the ten providers works on one side only.
"""

from __future__ import annotations

import logging
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_infra.gateway.client.store_gateway_credential import (
    StoreGatewayCredential,
)
from pydantic import SecretStr

from omnimarket.handlers.model_scope_record import write_model_scope
from omnimarket.nodes.node_cloud_provider_sync_effect.handlers.handler_cloud_provider_sync import (
    HandlerCloudProviderKeySave,
    HandlerCloudProviderList,
    HandlerCloudProviderModelsChange,
    create_cloud_provider_container,
)
from omnimarket.nodes.node_cloud_provider_sync_effect.models.enum_cloud_sync import (
    EnumCloudSyncStatus,
    EnumCloudSyncWhy,
)
from omnimarket.nodes.node_cloud_provider_sync_effect.models.model_cloud_provider_sync import (
    ModelCloudEnvironment,
    ModelCloudKeyYes,
    ModelCloudProviderKeySaveRequest,
    ModelCloudProviderListRequest,
    ModelCloudProviderListResult,
    ModelCloudProviderModelsChangeRequest,
    ModelCloudProviderSyncSettings,
    ModelCloudSyncResult,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_provider_traits import (
    setup_provider_traits,
)
from tests.nodes.node_cloud_provider_sync_effect.stand_in_cloud import (
    SAVE_PATH,
    StandInCloud,
)

pytestmark = pytest.mark.unit

Status, Why = EnumCloudSyncStatus, EnumCloudSyncWhy
_PLANTED = "planted-provider-key-7f3a91"
_NAMES = ("dev", "staging", "prod")
#: The ten providers of the onex CLI and TUI, and whether the cloud can use them by key alone.
_TEN = {
    "gemini": True,
    "openai": True,
    "openrouter": True,
    "reflection": True,
    "anthropic": True,
    "glm": True,
    "opencode": True,
    "opencode-go": True,
    "local": False,
    "openai_compatible": False,
}


def _yes(provider: str, environment: str = "dev") -> ModelCloudKeyYes:
    return ModelCloudKeyYes(provider=provider, environment=environment, team="team-a")


class Onex:
    """This computer: its three clouds, the environment in use and the node's three handlers."""

    def __init__(self, clouds: dict[str, StandInCloud], home: Path) -> None:
        self.clouds = clouds
        self.home = home
        self.signed_in = True
        self.settings = ModelCloudProviderSyncSettings.model_validate({}).model_copy(
            update={"read_back_wait_seconds": 0.0}
        )
        self.keep_cloud_key("dev")

    def keep_cloud_key(self, name: str, team: str = "team-a") -> None:
        cloud = self.clouds[name]
        StoreGatewayCredential(onex_home=self.home / ".onex").save_api_key(
            tenant_slug=team, api_key=cloud.cloud_key, base_url=cloud.url
        )

    def environment(self, name: str = "dev") -> ModelCloudEnvironment:
        return ModelCloudEnvironment(name=name, gateway=self.clouds[name].url)

    def container(self) -> ModelONEXContainer:
        return create_cloud_provider_container(
            lambda _environment: self.signed_in, self.settings
        )

    def list(
        self, *here: str, environment: str = "dev"
    ) -> ModelCloudProviderListResult:
        return HandlerCloudProviderList(self.container()).handle(
            ModelCloudProviderListRequest(
                environment=self.environment(environment), here=here
            )
        )

    def save(self, provider: str = "openai", **changes: Any) -> ModelCloudSyncResult:
        asked: dict[str, Any] = {
            "environment": self.environment(),
            "provider": provider,
            "models": ("m-one", "m-two"),
            "key": SecretStr(_PLANTED),
            "yes": _yes(provider),
        }
        return HandlerCloudProviderKeySave(self.container()).handle(
            ModelCloudProviderKeySaveRequest(**(asked | changes))
        )

    def change(
        self, row: dict[str, Any], *models: str, version: int | None = 1
    ) -> ModelCloudSyncResult:
        return HandlerCloudProviderModelsChange(self.container()).handle(
            ModelCloudProviderModelsChangeRequest(
                environment=self.environment(),
                provider=row["provider"],
                api_key_ref=row["api_key_ref"],
                models=models,
                expected_version=version,
            )
        )

    def requests(self) -> dict[str, int]:
        return {name: len(cloud.heard) for name, cloud in self.clouds.items()}


@pytest.fixture
def onex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Onex]:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    # The rule "only my own models" is kept beside this store, which tests/conftest.py
    # shares between all tests of a session.
    monkeypatch.setattr(
        "omnimarket.inference.local_byok_credential_adapter.default_evidence_db_path",
        lambda: tmp_path / "delegation.sqlite",
    )
    with (
        StandInCloud("cloud-key-dev") as dev,
        StandInCloud("cloud-key-staging") as staging,
        StandInCloud("cloud-key-prod") as prod,
    ):
        yield Onex(dict(zip(_NAMES, (dev, staging, prod), strict=True)), tmp_path)


# --- The list -------------------------------------------------------------


def test_each_provider_shows_where_it_is_with_its_cloud_models_in_order(
    onex: Onex,
) -> None:
    """AC1, L1 and L2."""
    dev = onex.clouds["dev"]
    dev.add("openai", ["old-choice"])
    dev.add("openai", ["z-first", "a-second"])
    dev.add("anthropic", ["claude-b", "claude-a"])
    dev.add("glm", ["glm-x"], revoked=True)

    result = onex.list("gemini", "openai")

    assert (result.why, result.team) == (None, "team-a")
    assert result.models_there
    assert [(r.provider, r.here, r.in_cloud, r.models) for r in result.providers] == [
        ("gemini", True, False, ()),
        ("openai", True, True, ("z-first", "a-second")),
        ("anthropic", False, True, ("claude-b", "claude-a")),
    ]


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        ((500, '{"detail": "failed"}'), Why.CLOUD_PROBLEM),
        ((200, "<html>sign in</html>"), Why.CLOUD_PROBLEM),
        ((200, '{"detail": "not a list"}'), Why.CLOUD_PROBLEM),
        ((401, '{"detail": "Unauthorized"}'), Why.CLOUD_KEY_REFUSED),
    ],
)
def test_a_list_that_was_not_read_never_says_not_in_the_cloud(
    onex: Onex, answer: tuple[int, str], why: EnumCloudSyncWhy
) -> None:
    """L3: the providers here still show; whether the cloud has them is not known."""
    onex.clouds["dev"].list_answer = answer

    result = onex.list("gemini")

    assert result.why is why
    assert [(r.provider, r.here, r.in_cloud) for r in result.providers] == [
        ("gemini", True, None)
    ]


def test_a_server_of_8_december_shows_the_names_and_refuses_no_one(onex: Onex) -> None:
    """AC9, S1: names from the list, one word for what is not there, nothing fails."""
    dev = onex.clouds["dev"]
    dev.old = True
    row = dev.add("openai", ["kept"])

    listed = onex.list()
    changed = onex.change(row, "other", version=None)

    assert listed.why is None
    assert [(r.provider, r.in_cloud, r.models) for r in listed.providers] == [
        ("openai", True, ())
    ]
    assert not listed.models_there
    assert (changed.status, changed.why) == (Status.NOT_DONE, Why.NOT_THERE_YET)
    assert row["models"] == ["kept"]


# --- A key ----------------------------------------------------------------


def test_a_key_goes_once_to_the_environment_in_use_and_to_no_other(onex: Onex) -> None:
    """AC2, K1."""
    result = onex.save()

    assert (result.status, result.why) == (Status.DONE, None)
    sent = onex.clouds["dev"].heard_of("POST")
    assert [one.path for one in sent] == [SAVE_PATH]
    assert _PLANTED in sent[0].body
    assert onex.clouds["staging"].heard == onex.clouds["prod"].heard == []
    assert [(r.provider, r.models) for r in onex.list().providers] == [
        ("openai", ("m-one", "m-two"))
    ]


def _signed_out(onex: Onex) -> None:
    onex.signed_in = False


def _no_cloud_key(onex: Onex) -> None:
    StoreGatewayCredential(onex_home=onex.home / ".onex").clear()


def _key_of_staging(onex: Onex) -> None:
    onex.keep_cloud_key("staging")


def _only_own_models(_onex: Onex) -> None:
    write_model_scope("local")


def _turned_off(onex: Onex) -> None:
    onex.settings = onex.settings.model_copy(update={"enabled": False})


@pytest.mark.parametrize(
    ("prepare", "why"),
    [
        (_signed_out, Why.SIGNED_OUT),
        (_no_cloud_key, Why.NO_CLOUD_KEY),
        (_key_of_staging, Why.OTHER_ENVIRONMENT),
        (_only_own_models, Why.KEPT_HERE),
        (_turned_off, Why.TURNED_OFF),
    ],
)
def test_nothing_is_sent_when_cloud_work_cannot_start_here(
    onex: Onex, prepare: Callable[[Onex], None], why: EnumCloudSyncWhy
) -> None:
    """AC3, K2: neither a key nor a read nor a change leaves, although the person said yes."""
    row = onex.clouds["dev"].add("openai", ["m"])
    prepare(onex)

    listed = onex.list("openai")
    saved = onex.save()
    changed = onex.change(row, "other")

    assert [listed.why, saved.why, changed.why] == [why] * 3
    assert saved.status is changed.status is Status.NOT_DONE
    assert onex.requests() == dict.fromkeys(_NAMES, 0)


@pytest.mark.parametrize(
    ("asked", "why"),
    [
        ({"yes": None}, Why.NO_YES),
        (
            {"yes": _yes("gemini")},
            Why.NO_YES,
        ),
        (
            {"yes": _yes("openai", "prod")},
            Why.NO_YES,
        ),
        ({"key": SecretStr(" \n")}, Why.NO_KEY),
    ],
    ids=["no_answer", "yes_to_another_provider", "yes_for_prod", "blank_key"],
)
def test_nothing_is_sent_without_a_yes_to_this_key_here(
    onex: Onex, asked: dict[str, Any], why: EnumCloudSyncWhy
) -> None:
    """AC3, K2."""
    result = onex.save(**asked)

    assert (result.status, result.why) == (Status.NOT_DONE, why)
    assert onex.requests() == dict.fromkeys(_NAMES, 0)


def test_a_yes_given_for_one_team_never_sends_the_key_to_another(onex: Onex) -> None:
    """K2: the question named the team of the list; then another window changed the team."""
    asked_for = onex.list().team
    assert asked_for == "team-a"
    onex.keep_cloud_key("dev", team="team-b")

    result = onex.save()

    assert (result.status, result.why) == (Status.NOT_DONE, Why.NO_YES)
    assert onex.clouds["dev"].heard_of("POST") == []


@pytest.mark.parametrize("ending", ["good", "refused", "dropped"])
def test_the_key_is_in_the_one_save_request_and_nowhere_else(
    onex: Onex,
    ending: str,
    caplog: pytest.LogCaptureFixture,
    capfd: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC4, K3: the refusal even repeats the key, as a careless provider message could."""
    dev = onex.clouds["dev"]
    if ending == "refused":
        dev.refuse_write = (422, {"detail": f"openai does not know {_PLANTED}"})
    dev.drop_after_write = ending == "dropped"
    commands: list[str] = []
    started = subprocess.Popen.__init__

    def note(self: Any, args: Any, *rest: Any, **named: Any) -> None:
        commands.append(f"{args} {named.get('env')}")
        started(self, args, *rest, **named)

    monkeypatch.setattr(subprocess.Popen, "__init__", note)
    caplog.set_level(logging.DEBUG)

    result = onex.save()

    expected = Status.NOT_DONE if ending == "refused" else Status.DONE
    assert result.status is expected
    if ending == "refused":
        assert result.why is Why.REFUSED
        assert "openai does not know [key]" in result.detail
    request = ModelCloudProviderKeySaveRequest(
        environment=onex.environment(), provider="openai", key=SecretStr(_PLANTED)
    )
    shown = capfd.readouterr()
    elsewhere = [
        caplog.text,
        shown.out,
        shown.err,
        repr(result),
        result.model_dump_json(),
        repr(request),
        request.model_dump_json(),
        *commands,
        *(one.path + one.headers for one in dev.heard),
        *(one.body for one in dev.heard if one.path != SAVE_PATH),
    ]
    assert [text for text in elsewhere if _PLANTED in text] == []
    assert sum(one.body.count(_PLANTED) for one in dev.heard) == 1


def test_a_save_without_an_answer_is_looked_up_and_not_sent_again(onex: Onex) -> None:
    """AC8, K4: the cloud stored the key, shows it only at the third look, and never answered."""
    dev = onex.clouds["dev"]
    dev.add("openai", ["before"])
    dev.drop_after_write = True
    dev.lag = 2

    result = onex.save()

    assert (result.status, result.why) == (Status.DONE, None)
    assert len(dev.heard_of("POST")) == 1
    assert len(dev.active("openai")) == 2


@pytest.mark.parametrize("failure", ["dropped", "gateway_timeout"])
def test_a_save_that_cannot_be_seen_is_never_called_saved(
    onex: Onex, failure: str
) -> None:
    """AC8, K4: the account's earlier key is there, the new one is not."""
    dev = onex.clouds["dev"]
    dev.add("openai", ["before"])
    if failure == "dropped":
        dev.drop_before_write = True
    else:
        dev.refuse_write = (504, {"message": "Endpoint request timed out"})

    result = onex.save()

    assert (result.status, result.why) == (Status.NOT_KNOWN, Why.NO_ANSWER)
    assert len(dev.heard_of("POST")) == 1
    assert len(dev.heard_of("GET")) == 1 + onex.settings.read_back_tries


# --- Models ---------------------------------------------------------------


def test_a_new_order_is_saved_with_the_version_it_was_read_at(onex: Onex) -> None:
    """AC6 for one environment: the order changes on dev and nowhere else."""
    row = onex.clouds["dev"].add("openai", ["a", "b"])
    read = onex.list().providers[0]
    assert (read.api_key_ref, read.version) == (row["api_key_ref"], 1)

    result = onex.change(row, "b", "a", version=read.version)

    assert (result.status, result.version) == (Status.DONE, 2)
    assert onex.list().providers[0].models == ("b", "a")
    assert onex.clouds["staging"].heard == onex.clouds["prod"].heard == []


def test_a_stale_version_is_refused_and_changes_nothing(onex: Onex) -> None:
    """AC7, M1: the web changed the list after onex read it."""
    dev = onex.clouds["dev"]
    row = dev.add("openai", ["web", "choice"])
    row["version"] = 5

    result = onex.change(row, "onex", "choice", version=4)

    assert (result.status, result.why) == (Status.NOT_DONE, Why.CHANGED_ELSEWHERE)
    assert (row["models"], row["version"]) == (["web", "choice"], 5)
    assert len(dev.heard_of("PATCH")) == 1


def test_a_change_without_an_answer_is_looked_up_and_not_sent_again(onex: Onex) -> None:
    """M2: the cloud has the new order and never answered."""
    dev = onex.clouds["dev"]
    row = dev.add("openai", ["a", "b"])
    dev.drop_after_write = True

    result = onex.change(row, "b", "a")

    assert (result.status, result.version) == (Status.DONE, 2)
    assert len(dev.heard_of("PATCH")) == 1


def test_a_change_to_a_key_that_is_gone_says_so(onex: Onex) -> None:
    """M1: disconnected on the web meanwhile; not the words for an old server."""
    row = onex.clouds["dev"].add("openai", ["a"], revoked=True)

    result = onex.change(row, "b")

    assert (result.status, result.why) == (Status.NOT_DONE, Why.GONE)


# --- The ten providers ----------------------------------------------------


def test_the_ten_providers_here_are_the_ten_that_onex_offers() -> None:
    """P1: a provider added to onex has to get its case below."""
    assert [p.provider for p in setup_provider_traits().offered()] == list(_TEN)


@pytest.mark.parametrize("provider", _TEN)
def test_each_provider_reaches_the_cloud_and_comes_back_in_the_list(
    onex: Onex, provider: str
) -> None:
    """AC12, P1. The cloud cannot use an address on this computer: that key stays here."""
    dev = onex.clouds["dev"]

    result = onex.save(provider)
    row = onex.list(provider).providers[0]

    if _TEN[provider]:
        assert (result.status, result.why) == (Status.DONE, None), result.detail
        assert (row.here, row.in_cloud) == (True, True)
        assert row.models == ("m-one", "m-two")
    else:
        assert (result.status, result.why) == (Status.NOT_DONE, Why.NEEDS_ADDRESS)
        assert dev.heard_of("POST") == []
        assert (row.here, row.in_cloud) == (True, False)
