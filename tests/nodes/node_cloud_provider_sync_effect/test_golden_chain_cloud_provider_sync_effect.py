# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""onex and one cloud environment show the same providers, and a key moves only on a yes (OMN-28737).

Three real HTTP servers on this computer stand in for dev, staging and prod; the cloud key is read
from a real ~/.onex in an empty home.

Failure modes, listed before the code:
  L1  a provider is missing, is shown in the wrong place, or its cloud models lose their order.
  L2  a revoked key, or an older key of the same provider, is shown as the one in the cloud.
  L3  a list that could not be read is shown as "not in the cloud".
  L4  an old server without a key passes for a new one, and the line about its models is missing.
  L5  one row with models passes for a server that lists the models of every key.
  K1  a key goes to another environment, or twice.
  K2  something is sent without a yes, on a yes to another key, environment or team (changed in
      another window while the question was open), signed out, without a cloud key, with one of another environment, on "only my own models", or when turned off.
  K3  the provider key is in a log, a result, a URL, a header, a command or a second request.
  K4  no answer is told as "saved" or "not saved" without looking, or the key is sent again.
  K5  the save goes to an address the server does not have, or with a field it refuses.
  K6  the server's refusal reaches the person as a status number, as code or as "None".
  K7  someone else's key is told as this one: saved at that moment, shown late, with the same
      models, on a server that lists no models, or of another provider.
  K8  a key that cannot be written into a request is told as "no answer".
  K9  a redirect takes the key to another address.
  K10 a colleague connected the provider while the question was open: their key is replaced
      although the question did not say so.
  K11 one yes stores the key twice, after a double press or a second try.
  K12 the list failed before the save, and the key is sent although nobody knows what it replaces.
  K13 a pasted key keeps its line break, or an empty list of models is sent: the cloud refuses both.
  K14 a new yes counts as one that was used: nothing is sent, and it is told as saved.
  K15 two keys stay active after two saves close together, and the next save compares its yes
      with the older one.
  T1  the node is stopped at its time limit while it still looks for a save.
  M1  a change made from a stale version overwrites the newer one.
  M2  a change without an answer is told as failed although the cloud has it, or as done by a list
      that was the same before or belongs to another key.
  C1  a ~/.onex/config.yaml that cannot be read stops onex with a raw error.
  S1  a server of 8 December breaks the list or a change instead of showing the names.
  P1  one of the ten providers works on one side only.
  D1  a handler that the node offers is missing in its contract, or the contract names one that is gone.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
import yaml
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_infra.gateway.client.store_gateway_credential import (
    StoreGatewayCredential,
)
from pydantic import BaseModel, SecretStr, ValidationError

from omnimarket.handlers.model_scope_record import write_model_scope
from omnimarket.models.cloud_provider_sync.enum_cloud_sync import (
    EnumCloudSyncStatus,
    EnumCloudSyncWhy,
)
from omnimarket.models.cloud_provider_sync.model_cloud_provider_sync import (
    ModelCloudKeyYes,
    ModelCloudProviderKeySaveRequest,
    ModelCloudProviderListRequest,
    ModelCloudProviderListResult,
    ModelCloudProviderModelsChangeRequest,
    ModelCloudProviderSyncSettings,
    ModelCloudSyncResult,
)
from omnimarket.nodes.node_cloud_provider_sync_effect.handlers import (
    handler_cloud_provider_sync,
)
from omnimarket.nodes.node_cloud_provider_sync_effect.handlers.handler_cloud_provider_sync import (
    HandlerCloudProviderKeySave,
    HandlerCloudProviderList,
    HandlerCloudProviderModelsChange,
    create_cloud_provider_container,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_provider_traits import (
    setup_provider_traits,
)
from tests.nodes.node_cloud_provider_sync_effect.stand_in_cloud import (
    KEYS_PATH,
    TEAM_A,
    TEAM_B,
    StandInCloud,
)

pytestmark = pytest.mark.unit

Status, Why = EnumCloudSyncStatus, EnumCloudSyncWhy
_PLANTED = "planted-provider-key-7f3a91"
_NAMES = ("dev", "staging", "prod")
#: Not in the order of the alphabet, so a sorted list shows.
_MODELS = ("z-first", "a-second")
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


def _yes(
    provider: str, environment: str = "dev", replaces: str | None = None
) -> ModelCloudKeyYes:
    return ModelCloudKeyYes(
        provider=provider,
        environment=environment,
        team_id=UUID(TEAM_A[0]),
        replaces=replaces,
        key=SecretStr(_PLANTED),
    )


class Onex:
    """This computer: its three clouds, the environment in use and the node's three handlers."""

    def __init__(self, clouds: dict[str, StandInCloud], home: Path) -> None:
        self.clouds = clouds
        self.home = home
        self.signed_in = set(_NAMES)
        self.settings = ModelCloudProviderSyncSettings.model_validate({}).model_copy(
            update={"read_back_wait_seconds": 0.0}
        )
        self.keep_cloud_key("dev")

    def keep_cloud_key(
        self, name: str, team: str = "team-a", key: str | None = None
    ) -> None:
        """``team`` is only the name that the cloud login wrote down beside the key."""
        cloud = self.clouds[name]
        StoreGatewayCredential(onex_home=self.home / ".onex").save_api_key(
            tenant_slug=team, api_key=key or cloud.cloud_key, base_url=cloud.url
        )

    def container(self) -> ModelONEXContainer:
        return create_cloud_provider_container(
            lambda environment: environment in self.signed_in, self.settings
        )

    def list(
        self, *here: str, environment: str = "dev"
    ) -> ModelCloudProviderListResult:
        return HandlerCloudProviderList(self.container()).handle(
            ModelCloudProviderListRequest(environment=environment, here=here)
        )

    def save(self, provider: str = "openai", **changes: Any) -> ModelCloudSyncResult:
        """With a yes that named the key the account has now, unless another is given."""
        now = self.clouds["dev"].active(provider)
        replaces = now[-1]["api_key_ref"] if now else None
        asked: dict[str, Any] = {
            "environment": "dev",
            "provider": provider,
            "models": _MODELS,
            "key": SecretStr(_PLANTED),
            "yes": _yes(provider, replaces=replaces),
        }
        return HandlerCloudProviderKeySave(self.container()).handle(
            ModelCloudProviderKeySaveRequest(**(asked | changes))
        )

    def change(
        self, row: dict[str, Any], *models: str, version: int | None = 1
    ) -> ModelCloudSyncResult:
        return HandlerCloudProviderModelsChange(self.container()).handle(
            ModelCloudProviderModelsChangeRequest(
                environment="dev",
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
        clouds = dict(zip(_NAMES, (dev, staging, prod), strict=True))
        environments = {
            name: {
                "issuer": "http://127.0.0.1/realms/none",
                "client_id": "onex-cli",
                "dashboard": "http://127.0.0.1",
                "gateway": cloud.url,
            }
            for name, cloud in clouds.items()
        }
        table = tmp_path / "onex_environments.yaml"
        table.write_text(
            yaml.safe_dump(
                {"default_environment": "prod", "environments": environments}
            ),
            encoding="utf-8",
        )
        monkeypatch.setenv("ONEX_ENVIRONMENTS_FILE", str(table))
        yield Onex(clouds, tmp_path)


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

    assert (result.why, str(result.team_id), result.team) == (None, *TEAM_A)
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
        ((403, '{"detail": "Forbidden"}'), Why.CLOUD_KEY_REFUSED),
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
    assert listed.models_there is False
    assert (changed.status, changed.why) == (Status.NOT_DONE, Why.NOT_THERE_YET)
    assert row["models"] == ["kept"]
    assert onex.save("gemini").status is Status.DONE


@pytest.mark.parametrize("old", [True, False])
def test_a_cloud_without_a_key_does_not_say_whether_it_lists_models(
    onex: Onex, old: bool
) -> None:
    """AC9, L4: an empty list has no row to tell an old server from a new one."""
    onex.clouds["dev"].old = old

    listed = onex.list("gemini")

    assert (listed.why, listed.models_there) == (None, None)


def test_one_key_without_models_is_enough_to_say_so(onex: Onex) -> None:
    """AC9, L5."""
    dev = onex.clouds["dev"]
    dev.add("openai", ["m"])
    del dev.add("gemini", ["m"])["models"]

    assert onex.list().models_there is False


# --- A key ----------------------------------------------------------------


def test_a_key_goes_once_to_the_environment_in_use_and_to_no_other(onex: Onex) -> None:
    """AC2, K1."""
    result = onex.save()

    assert (result.status, result.why) == (Status.DONE, None)
    sent = onex.clouds["dev"].heard_of("POST")
    assert [one.path for one in sent] == [KEYS_PATH]
    body = json.loads(sent[0].body)
    name = body.pop("name")
    assert re.fullmatch(r"openai [0-9a-f]{8}", name)
    assert body == {
        "provider": "openai",
        "key_value": _PLANTED,
        "models": list(_MODELS),
    }
    assert onex.clouds["staging"].heard == onex.clouds["prod"].heard == []
    assert [(r.provider, r.models) for r in onex.list().providers] == [
        ("openai", _MODELS)
    ]


def test_a_redirect_never_takes_the_key_to_another_address(onex: Onex) -> None:
    """AC2, K9."""
    onex.clouds["dev"].redirect_writes_to = onex.clouds["prod"].url

    result = onex.save()

    assert result.status is not Status.DONE
    assert len(onex.clouds["dev"].heard_of("POST")) == 1
    assert onex.clouds["prod"].heard == []


#: What onex-api answers to a write it refuses, and the words a person can read in it.
_REFUSALS = {
    "typed": (
        422,
        {
            "detail": {
                "code": "BYOK_KEY_REFUSED",
                "outcome": "rejected",
                "message": "openai refused this key",
            }
        },
        Why.REFUSED,
        "openai refused this key",
    ),
    "own_check": (
        422,
        {
            "detail": [
                {
                    "type": "value_error",
                    "loc": ["body", "models"],
                    "msg": "Value error, a model may be chosen once",
                }
            ]
        },
        Why.REFUSED,
        "Value error, a model may be chosen once",
    ),
    "text": (
        429,
        {"detail": "rate limit exceeded"},
        Why.REFUSED,
        "rate limit exceeded",
    ),
    "no_reason": (403, {}, Why.REFUSED, ""),
    "empty_check": (422, {"detail": []}, Why.REFUSED, ""),
    "cloud_key": (401, {"detail": "Unauthorized"}, Why.CLOUD_KEY_REFUSED, ""),
}


@pytest.mark.parametrize("write", ["save", "change"])
@pytest.mark.parametrize("refusal", _REFUSALS)
def test_a_refused_write_gives_the_servers_own_words_or_none(
    onex: Onex, write: str, refusal: str
) -> None:
    """K6: a typed refusal, the check of the body, a text, or no reason at all."""
    dev = onex.clouds["dev"]
    row = dev.add("openai", ["a", "b"])
    status, answer, why, words = _REFUSALS[refusal]
    dev.refuse_write = (status, answer)

    result = onex.save() if write == "save" else onex.change(row, "b", "a")

    assert (result.status, result.why, result.detail) == (Status.NOT_DONE, why, words)


def _signed_out(onex: Onex) -> None:
    """Of dev only: signed in to staging and prod."""
    onex.signed_in = {"staging", "prod"}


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
    """K2: then another window saved a cloud key of another team, under the same name."""
    dev = onex.clouds["dev"]
    dev.other_keys["cloud-key-of-b"] = TEAM_B
    onex.keep_cloud_key("dev", key="cloud-key-of-b")

    result = onex.save()

    assert (result.status, result.why) == (Status.NOT_DONE, Why.NO_YES)
    assert dev.heard_of("POST") == []


def test_the_account_is_checked_last_and_with_the_cloud_key_of_the_save(
    onex: Onex,
) -> None:
    """K2: nothing comes between the check and the save, so no other account can."""
    assert onex.save().status is Status.DONE

    heard = onex.clouds["dev"].heard
    assert [(one.method, one.path) for one in heard] == [
        ("GET", KEYS_PATH),
        ("GET", "/v1/whoami"),
        ("POST", KEYS_PATH),
    ]
    assert all("cloud-key-dev" in one.headers for one in heard)


def test_a_yes_to_one_key_never_sends_another(onex: Onex) -> None:
    """K2, rule 5: a replaced key is a new key, and is asked about again."""
    result = onex.save(key=SecretStr("planted-replaced-key"), yes=_yes("openai"))

    assert (result.status, result.why) == (Status.NOT_DONE, Why.NO_YES)
    assert onex.requests() == dict.fromkeys(_NAMES, 0)


@pytest.mark.parametrize(
    ("named", "now"),
    [(False, True), (True, True), (True, False)],
    ids=["first_key", "another_key", "key_gone"],
)
def test_a_key_that_the_question_did_not_name_is_not_replaced(
    onex: Onex, named: bool, now: bool
) -> None:
    """AC5, K10: the web page changed the account's key while the question was open."""
    dev = onex.clouds["dev"]
    before = dev.add("openai", ["before"]) if named else None
    yes = _yes("openai", replaces=before["api_key_ref"] if before else None)
    if before:
        before["revoked_at"] = before["created_at"]
    if now:
        dev.add("openai", ["theirs"])

    result = onex.save(yes=yes)

    assert (result.status, result.why) == (Status.NOT_DONE, Why.NO_YES)
    assert dev.heard_of("POST") == []
    assert len(dev.active("openai")) == now


def test_a_question_has_to_say_what_the_key_replaces() -> None:
    """AC5, K10: a caller that forgets it cannot build a yes."""
    with pytest.raises(ValidationError, match="replaces"):
        ModelCloudKeyYes.model_validate(
            {
                "provider": "p",
                "environment": "dev",
                "team_id": TEAM_A[0],
                "key": _PLANTED,
            }
        )


@pytest.mark.parametrize("old", [False, True], ids=["dev", "8_december"])
def test_a_yes_that_was_used_sends_nothing_more(onex: Onex, old: bool) -> None:
    """K11: a double press, after the list shows the key. This holds on both servers."""
    dev = onex.clouds["dev"]
    dev.old = old
    yes = _yes("openai")

    results = [onex.save(yes=yes), onex.save(yes=yes)]

    assert [r.status for r in results] == [Status.DONE, Status.DONE]
    assert len(dev.heard_of("POST")) == 1


def test_a_new_yes_sends_the_new_key(onex: Onex) -> None:
    """K14: each yes has an id of its own."""
    dev = onex.clouds["dev"]

    results = [onex.save(), onex.save()]

    assert [r.status for r in results] == [Status.DONE, Status.DONE]
    assert len(dev.heard_of("POST")) == 2


def test_a_yes_whose_key_was_removed_does_not_bring_it_back(onex: Onex) -> None:
    """K11: saved, then disconnected on the web: that needs a new question."""
    dev = onex.clouds["dev"]
    yes = _yes("openai")
    onex.save(yes=yes)
    dev.active("openai")[0]["revoked_at"] = "2026-12-29T00:00:00+00:00"

    result = onex.save(yes=yes)

    assert (result.status, result.why) == (Status.NOT_DONE, Why.NO_YES)
    assert len(dev.heard_of("POST")) == 1


@pytest.mark.parametrize(
    ("old", "active"), [(False, 1), (True, 2)], ids=["dev", "8_december"]
)
def test_a_second_try_before_the_list_shows_the_first(
    onex: Onex, old: bool, active: int
) -> None:
    """K11: the list lags, so the node cannot know. The save id makes the server of dev keep
    one key. The server of 8 December keeps the same key twice, both active, and a disconnect
    of one leaves the other in use."""
    dev = onex.clouds["dev"]
    dev.old = old
    dev.lag = 9
    yes = _yes("openai")

    results = [onex.save(yes=yes), onex.save(yes=yes)]
    dev.lag = 0
    while dev.pending:
        dev.listed()

    assert [r.status for r in results] == [Status.DONE, Status.DONE]
    assert len({one.body for one in dev.heard_of("POST")}) == 1
    assert len(dev.active("openai")) == active
    dev.active("openai")[-1]["revoked_at"] = "2026-12-29T00:00:00+00:00"
    assert onex.list("openai").providers[0].in_cloud is old


@pytest.mark.parametrize(
    ("old", "active"), [(False, 1), (True, 2)], ids=["dev", "8_december"]
)
def test_two_saves_close_together(onex: Onex, old: bool, active: int) -> None:
    """K15: the list does not show the first key when the second is saved. The server of dev
    retires it from its own record. On the server of 8 December both stay in use, a known
    limit, until the next save, which names the newer one."""
    dev = onex.clouds["dev"]
    dev.old = old
    dev.lag = 9

    results = [onex.save(yes=_yes("openai")), onex.save(yes=_yes("openai"))]
    dev.lag = 0
    while dev.pending:
        dev.listed()

    assert [r.status for r in results] == [Status.DONE, Status.DONE]
    assert len({row["name"] for row in dev.active("openai")}) == active
    assert onex.save().status is Status.DONE
    assert len(dev.active("openai")) == 1


def test_a_request_cannot_bring_an_address(onex: Onex) -> None:
    """AC2, K1: a caller's mistake, the name dev with the address of prod."""
    onex.keep_cloud_key("prod")
    pair = {"name": "dev", "gateway": onex.clouds["prod"].url}

    with pytest.raises(ValidationError):
        onex.save(environment=pair)

    assert onex.requests() == dict.fromkeys(_NAMES, 0)


@pytest.mark.parametrize("damage", ["no_such_name", "no_file"])
def test_an_environment_without_an_address_gets_nothing(
    onex: Onex, damage: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC3, K1: no address is guessed, not even that of the saved cloud key."""
    name = "dev" if damage == "no_file" else "test"
    if damage == "no_file":
        monkeypatch.setenv("ONEX_ENVIRONMENTS_FILE", str(onex.home / "gone.yaml"))

    listed = onex.list("openai", environment=name)
    saved = onex.save(environment=name, yes=_yes("openai", name))

    assert listed.why is saved.why is Why.UNKNOWN_ENVIRONMENT
    assert onex.requests() == dict.fromkeys(_NAMES, 0)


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
        said = {"code": "x", "message": f"openai does not know {_PLANTED}"}
        dev.refuse_write = (422, {"detail": said})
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
        environment="dev",
        provider="openai",
        key=SecretStr(_PLANTED),
        yes=_yes("openai"),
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
        repr(request.yes),
        str(request.yes),
        str(request.model_dump()),
        *commands,
        *(one.path + one.headers for one in dev.heard),
        *(one.body for one in dev.heard if one.method != "POST"),
    ]
    assert [text for text in elsewhere if _PLANTED in text] == []
    # The cloud key is in the x-api-key header and in no output.
    outputs = [caplog.text, shown.out, shown.err, repr(result), *commands]
    assert [text for text in outputs if dev.cloud_key in text] == []
    assert sum(one.body.count(_PLANTED) for one in dev.heard) == 1


@pytest.mark.parametrize("model", [ModelCloudProviderKeySaveRequest, ModelCloudKeyYes])
def test_a_wrong_request_does_not_show_the_key_in_its_error(
    model: type[BaseModel],
) -> None:
    """AC4, K3: the key given as plain text, and a field missing."""
    with pytest.raises(ValidationError) as refused:
        model.model_validate({"key": _PLANTED})

    assert "provider" in str(refused.value)
    assert _PLANTED not in f"{refused.value} {refused.value!r}"


def test_a_list_that_failed_before_the_save_stops_it(onex: Onex) -> None:
    """K12: without the list nobody knows what the key would replace."""
    dev = onex.clouds["dev"]
    dev.list_answer = (500, '{"detail": "failed to list inference credentials"}')

    result = onex.save()

    assert (result.status, result.why) == (Status.NOT_DONE, Why.CLOUD_PROBLEM)
    assert dev.heard_of("POST") == []


def test_a_pasted_key_is_sent_without_its_line_break(onex: Onex) -> None:
    """K13."""
    key = SecretStr(f" {_PLANTED}\n")
    yes = _yes("openai").model_copy(update={"key": key})

    result = onex.save(key=key, yes=yes)

    assert result.status is Status.DONE
    sent = json.loads(onex.clouds["dev"].heard_of("POST")[0].body)
    assert sent["key_value"] == _PLANTED


def test_a_save_without_models_is_accepted(onex: Onex) -> None:
    """K13: the server takes no empty list; it then picks a model of its own."""
    result = onex.save(models=())

    assert (result.status, result.detail) == (Status.DONE, "")


@pytest.mark.parametrize("damage", ["not_yaml", "a_folder", "not_text"])
def test_a_config_that_cannot_be_read_is_no_cloud_key(onex: Onex, damage: str) -> None:
    """AC3, C1: a plain result for the list, a save and a change, and nothing sent."""
    config = onex.home / ".onex" / "config.yaml"
    row = onex.clouds["dev"].add("openai", ["m"])
    config.unlink()
    if damage == "a_folder":
        config.mkdir()
    else:
        config.write_bytes(b"gateway: [" if damage == "not_yaml" else b"\xff\xfe\x00")

    whys = [onex.list("openai").why, onex.save().why, onex.change(row, "other").why]

    assert whys == [Why.NO_CLOUD_KEY] * 3
    assert onex.requests() == dict.fromkeys(_NAMES, 0)


def test_a_key_that_cannot_be_sent_is_refused_here(
    onex: Onex, caplog: pytest.LogCaptureFixture
) -> None:
    """K3, K8: a broken character, from a paste that was cut."""
    caplog.set_level(logging.DEBUG)
    key = SecretStr(f"{_PLANTED}\ud800")
    yes = _yes("openai").model_copy(update={"key": key})

    result = onex.save(key=key, yes=yes)

    assert (result.status, result.why) == (Status.NOT_DONE, Why.REFUSED)
    heard = [one.path for one in onex.clouds["dev"].heard]
    assert heard == [KEYS_PATH, "/v1/whoami"], "both before the save, and no look"
    assert _PLANTED not in caplog.text


@pytest.mark.parametrize("old", [False, True], ids=["dev", "8_december"])
def test_a_save_without_an_answer_is_looked_up_and_not_sent_again(
    onex: Onex, old: bool
) -> None:
    """AC8, K4: the cloud stored the key, shows it only at the third look, and never answered."""
    dev = onex.clouds["dev"]
    dev.old = old
    dev.add("openai", ["before"])
    dev.drop_after_write = True
    dev.lag = 2

    result = onex.save()

    assert (result.status, result.why) == (Status.DONE, None)
    assert len(dev.heard_of("POST")) == 1
    assert [row["models"] for row in dev.active("openai")] == [list(_MODELS)]


def test_a_save_that_the_server_took_back_is_not_told_as_done(onex: Onex) -> None:
    """K4, K6: onex-api stored the key, could not record it, revoked it and answered 503. The
    list shows the name of this save, and the key is not in use."""
    dev = onex.clouds["dev"]
    dev.takes_back = True

    result = onex.save()

    assert (result.status, result.why) == (Status.NOT_KNOWN, Why.CLOUD_PROBLEM)
    assert result.detail == "", "the server's words are for a refusal only"
    assert len(dev.rows) == 1
    assert dev.active("openai") == []


def test_an_earlier_key_with_the_same_models_is_not_told_as_the_new_one(
    onex: Onex,
) -> None:
    """AC8, K4: the save was lost; the account's key looks the same but was there before."""
    dev = onex.clouds["dev"]
    dev.add("openai", list(_MODELS))
    dev.drop_before_write = True

    result = onex.save()

    assert (result.status, result.why) == (Status.NOT_KNOWN, Why.NO_ANSWER)


@pytest.mark.parametrize("old", [False, True], ids=["dev", "8_december"])
@pytest.mark.parametrize(
    ("provider", "models"),
    [
        ("openai", ["their-choice"]),
        ("openai", list(_MODELS)),
        ("gemini", list(_MODELS)),
    ],
    ids=["other_models", "same_models", "another_provider"],
)
def test_the_key_of_someone_else_is_not_told_as_this_one(
    onex: Onex, provider: str, models: list[str], old: bool
) -> None:
    """AC8, K7: the save was lost; a colleague's key came at that moment, or before it and
    the list showed it late."""
    dev = onex.clouds["dev"]
    dev.old = old
    dev.drop_before_write = True
    dev.meanwhile = lambda: dev.add(provider, models)

    result = onex.save()

    assert (result.status, result.why) == (Status.NOT_KNOWN, Why.NO_ANSWER)
    assert len(dev.heard_of("POST")) == 1


@pytest.mark.parametrize("failure", ["dropped", "gateway_timeout", "empty_201"])
def test_a_save_that_cannot_be_seen_is_never_called_saved(
    onex: Onex, failure: str
) -> None:
    """AC8, K4: the account's earlier key is there, the new one is not."""
    dev = onex.clouds["dev"]
    dev.add("openai", ["before"])
    dev.drop_before_write = failure == "dropped"
    if failure == "gateway_timeout":
        dev.refuse_write = (504, {"message": "Endpoint request timed out"})
    if failure == "empty_201":
        dev.refuse_write = (201, {})

    result = onex.save()

    why = Why.NO_ANSWER if failure == "dropped" else Why.CLOUD_PROBLEM
    assert (result.status, result.why) == (Status.NOT_KNOWN, why)
    assert len(dev.heard_of("POST")) == 1
    reads = [one for one in dev.heard_of("GET") if one.path == KEYS_PATH]
    assert len(reads) == 1 + onex.settings.read_back_tries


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


@pytest.mark.parametrize(
    ("there", "read", "ended"),
    [
        (["onex", "choice"], None, (Status.DONE, None, 5)),
        (["choice", "onex"], None, (Status.NOT_DONE, Why.CHANGED_ELSEWHERE, None)),
        (["onex", "choice"], 500, (Status.NOT_KNOWN, Why.CLOUD_PROBLEM, None)),
    ],
    ids=["the_same_list", "another_order", "the_list_cannot_be_read"],
)
def test_after_a_stale_version_the_list_says_what_the_cloud_has(
    onex: Onex,
    there: list[str],
    read: int | None,
    ended: tuple[EnumCloudSyncStatus, EnumCloudSyncWhy | None, int | None],
) -> None:
    """M1: someone else was first, perhaps with the very same list. An undo has to know
    when nobody can say it."""
    dev = onex.clouds["dev"]
    row = dev.add("openai", there)
    row["version"] = 5
    if read is not None:
        dev.list_answer = (read, "{}")

    result = onex.change(row, "onex", "choice", version=4)

    assert (result.status, result.why, result.version) == ended
    assert (row["models"], row["version"]) == (there, 5)
    assert len(dev.heard_of("PATCH")) == 1


def test_a_change_without_an_answer_is_looked_up_and_not_sent_again(onex: Onex) -> None:
    """M2: the cloud has the new order and never answered."""
    dev = onex.clouds["dev"]
    row = dev.add("openai", ["a", "b"])
    dev.drop_after_write = True

    result = onex.change(row, "b", "a")

    assert (result.status, result.version) == (Status.DONE, 2)
    assert len(dev.heard_of("PATCH")) == 1


@pytest.mark.parametrize("looks_like_it", ["nothing", "the_list_before", "another_key"])
def test_a_change_that_never_arrived_is_not_told_as_done(
    onex: Onex, looks_like_it: str
) -> None:
    """M2: the line dropped before the cloud wrote anything. A list that was the same before,
    or the same list on another key, does not prove the change."""
    dev = onex.clouds["dev"]
    before = ["b", "a"] if looks_like_it == "the_list_before" else ["a", "b"]
    row = dev.add("openai", before)
    if looks_like_it == "another_key":
        dev.add("gemini", ["b", "a"])["version"] = 3
    dev.drop_before_write = True

    result = onex.change(row, "b", "a")

    assert (result.status, result.why) == (Status.NOT_KNOWN, Why.NO_ANSWER)
    assert row["models"] == before
    assert len(dev.heard_of("PATCH")) == 1


def test_a_change_that_is_not_confirmed_yet_is_looked_up(onex: Onex) -> None:
    """M2: onex-api answers 503 when it sent the change and did not see it in time."""
    dev = onex.clouds["dev"]
    row = dev.add("openai", ["a", "b"])
    said = {"code": "CREDENTIAL_MODELS_NOT_CONFIRMED", "message": "Reload the page."}
    dev.answer_after_write = (503, {"detail": said})

    result = onex.change(row, "b", "a")

    assert (result.status, result.version) == (Status.DONE, 2)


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
        assert row.models == _MODELS
    else:
        assert (result.status, result.why) == (Status.NOT_DONE, Why.NEEDS_ADDRESS)
        assert dev.heard_of("POST") == []
        assert (row.here, row.in_cloud) == (True, False)


@pytest.mark.parametrize("stored", [False, True])
def test_a_change_that_timed_out_on_the_server_is_looked_up(
    onex: Onex, stored: bool
) -> None:
    """M2: a 408 does not say that nothing was changed."""
    dev = onex.clouds["dev"]
    row = dev.add("openai", ["a", "b"])
    if stored:
        dev.answer_after_write = (408, {})
    else:
        dev.refuse_write = (408, {})

    result = onex.change(row, "b", "a")

    expected = (Status.DONE, None) if stored else (Status.NOT_KNOWN, Why.CLOUD_PROBLEM)
    assert (result.status, result.why) == expected
    assert len(dev.heard_of("PATCH")) == 1


# --- The time limit -------------------------------------------------------


def test_the_time_limit_is_longer_than_the_longest_save() -> None:
    """T1: a list, the account, a save and every look, each slow to connect and to answer."""
    settings = ModelCloudProviderSyncSettings.model_validate({})
    contract = yaml.safe_load(
        Path(handler_cloud_provider_sync.__file__)
        .parents[1]
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    requests = 3 + settings.read_back_tries
    longest = (
        requests * 2 * settings.timeout_seconds
        + settings.read_back_tries * settings.read_back_wait_seconds
    )

    assert contract["descriptor"]["timeout_ms"] > longest * 1000


def test_the_contract_names_every_handler_of_the_node() -> None:
    """D1."""
    module = handler_cloud_provider_sync
    contract = yaml.safe_load(
        Path(module.__file__).parents[1].joinpath("contract.yaml").read_text("utf-8")
    )
    routed = [row["handler"]["name"] for row in contract["handler_routing"]["handlers"]]

    offered = [name for name in module.__all__ if name.startswith("Handler")]
    assert sorted(routed) == sorted(offered)
