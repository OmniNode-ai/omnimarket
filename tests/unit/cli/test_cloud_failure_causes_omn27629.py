# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A cloud task that ran and failed says its cause and what to do (OMN-27629 AC7).

The onex CLI is tested here, the onex TUI in test_tui_cloud_omn27629.py and the Claude Code
hook in test_claude_hook_cloud_omn27629.py, with the tables of this file. Every receipt is
built by the gateway's own writer from a terminal event, and every reason by the runtime's
own functions, so no test uses a value that is never sent. What can go wrong:

1. a cause shows another sentence, or the general one, in one of the three places;
2. a cause that stays says "send the task again";
3. a line names an option that its command does not have, also in the text of the runtime;
4. a cause onex does not know, or none, stops onex or shows a raw word;
5. an older onex document without a cause loses the two sentences about the provider key;
6. the runtime gets a new cause and nobody writes its sentence;
7. a provider's text, a key or the task's text appears in a line;
8. --json loses a field, prints two objects, or the exit code changes;
9. the run's id is missing;
10. a sentence blames the team's key or account when the key was not the team's;
11. the CLI says that an answer is not shown right after printing it;
12. a document without the CLI's answer does not say whose key it was, and a line made
    from its code or reason alone blames the team;
13. the CLI leaves out a sentence with an option that its command does have;
14. a line names an empty run, "(run )";
15. a team that has a key is told to add one, because OmniNode refused the task for its
    own routing; or a team without a key is no longer told so;
16. onex says "did not answer" right after a text, or "text above" where none was printed;
17. a used-up daily limit is told only to wait, or "your limits" stands where the key was
    not the team's;
18. a person with a gateway of their own is sent to the OmniNode app;
19. a cause that only a newer onex knows stops the TUI or the hook, or is guessed from the
    code beside it, so that the hook runs the task on this computer;
20. a team whose own server has no public address is told to add a provider key, or a
    team without a key is told about a server; or the hook does not run the task here;
21. a task for the person's own connected computer (OMN-28703) loses its one sentence, or
    onex says beside it that it does not know why, or shows the runtime's code;
22. that computer was away, the model that took over failed too, and the CLI leaves out
    the code, the reason or the advice of that failure.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import uuid
from pathlib import Path
from typing import Any, Final

import click
import pytest
import yaml
from click.testing import CliRunner, Result
from omnibase_core.enums.enum_delegation_terminal_failure_cause import (
    EnumDelegationTerminalFailureCause as Ended,
)

from omnimarket.cli.cli_cloud import cloud_group
from omnimarket.cloud.model_cloud_delegation import ModelCloudDelegationReceipt
from omnimarket.enums.enum_delegation_failure_class import (
    EnumDelegationFailureClass as Refused,
)
from omnimarket.handlers import provider_refusal_classification as refusals
from omnimarket.handlers.routing.customer_key_terminus import (
    CUSTOMER_PROVIDER_KEY_REJECTED_MESSAGE,
    CustomerKeyRefusedError,
    EnumCustomerKeyRefusalReason,
    EnumDelegationSurface,
    ModelCustomerKeyRefusal,
)
from omnimarket.models import model_own_machine as own_machine
from omnimarket.nodes.node_delegation_orchestrator.container.container_customer_model_list import (
    CUSTOMER_MODEL_LIST,
)
from omnimarket.nodes.node_gateway_workflow_terminal_effect.handlers.handler_gateway_workflow_terminal import (
    HandlerGatewayWorkflowTerminalFailed,
)
from omnimarket.nodes.node_gateway_workflow_terminal_effect.models.model_delegation_terminal_envelope import (
    ModelDelegationTerminalEnvelope,
)
from omnimarket.nodes.node_gateway_workflow_terminal_effect.models.model_gateway_terminal_applied import (
    EnumGatewayTerminalStoreOutcome,
)
from tests.unit.cli.test_cli_cloud import _KEY, _WORKFLOW_ID, _factory, _receipt
from tests.unit.nodes.node_onex_setup_effect.test_tui_cloud_sign_in_omn27629 import (
    _sign_in,
)

pytestmark = pytest.mark.unit

RUN: Final = _WORKFLOW_ID[:8]
_TASK: Final = "SYNTHETIC_TASK_TEXT"
_MODEL: Final = "SYNTHETIC_MODEL"
#: Text that no line may show in the TUI or the hook, with an option of another command.
RAW_TEXT: Final = "SYNTHETIC_RAW_TEXT Name one it does with --model <model id>."

#: The approved sentences (Amendments 14, 16, 22 and 23); {where} is DEV, STAGING or OmniNode.
SENTENCES: Final = {
    "provider_model_not_found": (
        "The provider does not offer this model to your team's key on {where}. Ask for "
        "another model, then send the task again."
    ),
    "provider_billing": (
        "The provider says your team's account has no credit. Add credit with the "
        "provider, then send the task again."
    ),
    "provider_account_refused": (
        "The provider refused this request for your team's account. The key is not bad: "
        "check the account with the provider."
    ),
    "rate_limited": (
        "The provider is getting too many requests, or a limit there is used up. Wait a "
        "minute, then send the task again. If it fails again, check your limits with the "
        "provider."
    ),
    # the same on a key that is not the team's own: "your limits" would be wrong
    "rate_limited_other_key": (
        "The provider is getting too many requests. Wait a minute, then send the task "
        "again."
    ),
    "timeout": "The cloud model did not answer. Send the task again in a moment.",
    "quality_gate_failed": (
        "The answer did not pass its quality check, so it is not shown. Send the task "
        "again, or word it differently."
    ),
    "server_address_not_public": (
        "The cloud cannot use your team's own server, because its address is not public. "
        "Use this server from onex."
    ),
}
#: The cause after which the hook runs the task here, although its key is not missing.
OWN_SERVER: Final = "server_address_not_public"
QUALITY_AFTER_AN_ANSWER: Final = (
    "The answer above did not pass its quality check. Send the task again, or word it "
    "differently."
)
NO_ANSWER_AFTER_A_TEXT: Final = (
    "The text above is not a finished answer: the cloud model did not answer in the end. "
    "Send the task again in a moment."
)
#: The two about the provider key on a gateway of the person's own.
ON_YOUR_GATEWAY: Final = {
    "no provider key": (
        "Your gateway has no model provider key for your team. Ask the person who runs it "
        "to add one."
    ),
    "refused provider key": (
        "The model provider refused the provider key on your gateway. Ask the person who "
        "runs it for a new one."
    ),
}
#: The two sentences about the provider key stay; the part that all three places share.
KEY_SENTENCES: Final = {
    "provider_credential_missing": "team has no model provider key on {where} yet",
    "provider_auth_failed": "refused your team's provider key on {where}",
}
UNKNOWN_CAUSE: Final = (
    "The cloud task did not finish, and onex does not know why (run {run}). Look at the "
    "run on your dashboard before you send it again."
)

#: Failure mode 6: what onex says for every typed end of a run, and for every refusal the
#: runtime words. A new one belongs here, with a sentence or on purpose without one.
BY_CODE: Final = {
    Ended.PROVIDER_QUOTA_EXHAUSTED: "rate_limited",
    Ended.TIMEOUT: "timeout",
    Ended.RUNTIME_SHUTDOWN: "timeout",
    Ended.QUALITY_GATE_REFUSED: "quality_gate_failed",
    Ended.AUTH_FAILED: "unknown",
    Ended.PROVIDER_ERROR: "unknown",
    Ended.NO_TERMINAL: "unknown",
    Ended.REFUSED_BEFORE_DISPATCH: "unknown",
    Ended.RETURNED_TO_CALLER: "unknown",
    Ended.SETTINGS_STORE_UNAVAILABLE: "unknown",
}
BY_REFUSAL: Final = {
    Refused.PROVIDER_MODEL_NOT_FOUND: "provider_model_not_found",
    Refused.PROVIDER_BILLING: "provider_billing",
    Refused.PROVIDER_ACCOUNT_REFUSED: "provider_account_refused",
    # the runtime writes provider_key_rejected instead when the key was the team's own
    Refused.PROVIDER_AUTH_FAILED: "unknown",
}
#: 15: every reason the runtime has for refusing a team's task. All share one code.
BY_KEY_REFUSAL: Final = {
    EnumCustomerKeyRefusalReason.NO_PROVIDER_KEY_REGISTERED: (
        "provider_credential_missing"
    ),
    EnumCustomerKeyRefusalReason.HOUSE_CREDENTIAL_ON_CUSTOMER_PATH: "unknown",
    EnumCustomerKeyRefusalReason.LAB_BACKEND_ON_CUSTOMER_PATH: "unknown",
    EnumCustomerKeyRefusalReason.ADDRESS_NOT_PUBLIC: "server_address_not_public",
    # never sent with this code: a refused key has a reason of its own
    EnumCustomerKeyRefusalReason.PROVIDER_KEY_REJECTED: "provider_credential_missing",
}
_STATUS: Final = {
    Refused.PROVIDER_MODEL_NOT_FOUND: 404,
    Refused.PROVIDER_BILLING: 402,
    Refused.PROVIDER_ACCOUNT_REFUSED: 403,
    Refused.PROVIDER_AUTH_FAILED: 401,
}


def expected(cause: str, where: str, run: str) -> str:
    """The whole sentence with the run's short id."""
    if cause == "unknown":
        return UNKNOWN_CAUSE.format(run=run)
    return f"{SENTENCES[cause].format(where=where)} (run {run})"


def _worded(refusal: Refused) -> str:
    """The reason as the runtime words it for a provider's refusal."""
    return refusals.describe_provider_refusal(
        refusal,
        status_code=_STATUS[refusal],
        provider_text="SYNTHETIC_PROVIDER_TEXT",
        model_id=_MODEL,
    )


def _refusal(refusal: Refused, **more: object) -> dict[str, object]:
    return {
        "terminal_failure_cause": Ended.PROVIDER_ERROR.value,
        "failure_reason": _worded(refusal),
        "credential_source": "customer_key",
    } | more


def key_refusal(reason: EnumCustomerKeyRefusalReason) -> dict[str, object]:
    """How the runtime ends a task that it refused for the team's provider key."""
    refused = CustomerKeyRefusedError(
        ModelCustomerKeyRefusal(
            reason=reason,
            tenant_id="tenant",
            task_type="summarization",
            surface=EnumDelegationSurface.CLOUD,
            correlation_id=uuid.UUID(int=1),
        )
    )
    return {
        "terminal_failure_reason": f"CustomerKeyRefusedError: {refused.error_code}",
        "failure_reason": str(refused),
        "credential_source": "none",
    }


def _models_tried(reason: str) -> str:
    why = CUSTOMER_MODEL_LIST.why(Refused.PROVIDER_MODEL_NOT_FOUND, reason)
    return CUSTOMER_MODEL_LIST.name_the_models_tried(
        reason, {_MODEL: why, "SYNTHETIC_MODEL_2": why}
    )


#: What the runtime sends for a failed run, and the cause onex finds in the receipt.
ENDINGS: Final[dict[str, tuple[dict[str, object], str]]] = {
    **{
        f"code {c.value}": ({"terminal_failure_cause": c.value}, BY_CODE[c])
        for c in BY_CODE
    },
    **{f"refusal {r.value}": (_refusal(r), BY_REFUSAL[r]) for r in BY_REFUSAL},
    **{
        f"key refusal {r.value}": (key_refusal(r), BY_KEY_REFUSAL[r])
        for r in BY_KEY_REFUSAL
    },
    "no provider key, no reason": (
        {
            "terminal_failure_reason": (
                "CustomerKeyRefusedError: ONEX_MARKET_CUSTOMER_PROVIDER_KEY_ABSENT"
            ),
            "credential_source": "none",
        },
        "provider_credential_missing",
    ),
    "no provider key": (
        {
            "terminal_failure_reason": (
                "CustomerKeyRefusedError: ONEX_MARKET_CUSTOMER_PROVIDER_KEY_ABSENT"
            ),
            "failure_reason": "no provider key is registered for this tenant",
            "credential_source": "none",
        },
        "provider_credential_missing",
    ),
    "refused provider key": (
        {
            "terminal_failure_cause": Ended.AUTH_FAILED.value,
            "failure_reason": CUSTOMER_PROVIDER_KEY_REJECTED_MESSAGE,
            "credential_source": "customer_key",
        },
        "provider_auth_failed",
    ),
    "error class before the word": (
        _refusal(
            Refused.PROVIDER_BILLING,
            failure_reason=f"InferenceError: {_worded(Refused.PROVIDER_BILLING)}",
        ),
        "provider_billing",
    ),
    "every model tried": (
        _refusal(
            Refused.PROVIDER_MODEL_NOT_FOUND,
            failure_reason=_models_tried(_worded(Refused.PROVIDER_MODEL_NOT_FOUND)),
        ),
        "provider_model_not_found",
    ),
    "the refusal before the code": (
        _refusal(
            Refused.PROVIDER_BILLING,
            terminal_failure_cause=Ended.PROVIDER_QUOTA_EXHAUSTED.value,
        ),
        "provider_billing",
    ),
    "a refusal, owner of the key not said": (
        _refusal(Refused.PROVIDER_BILLING, credential_source=None),
        "provider_billing",
    ),
    **{
        f"a limit on a key that is not the team's ({owner})": (
            {
                "terminal_failure_cause": Ended.PROVIDER_QUOTA_EXHAUSTED.value,
                "credential_source": owner,
            },
            "rate_limited_other_key",
        )
        for owner in ("house", "none")
    },
    # 10: the sentence would speak of the team's key or account
    **{
        f"{r.value} on a key that is not the team's ({owner})": (
            _refusal(
                r,
                credential_source=owner,
                terminal_failure_cause=Ended.PROVIDER_QUOTA_EXHAUSTED.value,
            ),
            "unknown",
        )
        for r in BY_REFUSAL
        if BY_REFUSAL[r] != "unknown"
        for owner in ("house", "none")
    },
    # only the fixed first word counts, never a word further on
    "the word in the middle": (
        {
            "failure_reason": "the provider wrote PROVIDER_BILLING and provider_key_rejected"
        },
        "unknown",
    ),
    "a longer word": ({"failure_reason": "PROVIDER_BILLING_NOTE: text"}, "unknown"),
    "nothing": ({}, "unknown"),
}


class _Rows:
    """The gateway's table and dead letters: keeps the row that the writer closes."""

    def __init__(self) -> None:
        self.row: Any = None

    async def apply_terminal(self, update: Any) -> tuple[Any, uuid.UUID]:
        self.row = update
        return EnumGatewayTerminalStoreOutcome.APPLIED, uuid.UUID(_WORKFLOW_ID)

    async def publish(self, **letter: object) -> None:
        raise AssertionError(f"the gateway refuses this event: {letter}")


def failed_receipt(
    ending: dict[str, object], content: str = ""
) -> ModelCloudDelegationReceipt:
    """The receipt of a failed run, its fields written by the gateway's own writer."""
    rows = _Rows()
    event = {
        "correlation_id": str(uuid.uuid4()),
        "tenant_id": str(uuid.uuid4()),
        "model_used": _MODEL,
        "total_tokens": 0,
        "latency_ms": 1,
        "content": content,
    } | ending
    writer = HandlerGatewayWorkflowTerminalFailed(store=rows, dead_letter=rows)
    asyncio.run(writer.handle(ModelDelegationTerminalEnvelope(payload=event)))
    row = rows.row
    assert row.status == "failed"
    return _receipt(status="failed").model_copy(
        update={
            "result_content": row.content or None,
            "terminal_model_used": row.model_used,
            "credential_source": row.credential_source,
            "terminal_failure_class": row.failure_class,
            "terminal_failure_code": row.failure_code,
            "terminal_failure_reason": row.failure_reason,
        }
    )


@pytest.fixture(autouse=True)
def _environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ONEX_ENV", "dev")
    for name in ("ONEX_API_BASE_URL", "ONEX_API_KEY_FILE", "ONEX_ENVIRONMENTS_FILE"):
        monkeypatch.delenv(name, raising=False)


def _ready(tmp_path: Path) -> Path:
    """Signed in, with a cloud key, for the environment in use."""
    from omnibase_infra.gateway.client.store_gateway_credential import (
        StoreGatewayCredential,
    )

    from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
        SHIPPED_ENVIRONMENTS_FILE,
    )

    env = os.environ["ONEX_ENV"]
    shipped = yaml.safe_load(SHIPPED_ENVIRONMENTS_FILE.read_text())
    StoreGatewayCredential(onex_home=tmp_path / ".onex").save_api_key(
        tenant_slug="team",
        api_key=_KEY,
        base_url=shipped["environments"][env]["gateway"],
    )
    _sign_in(tmp_path, env)
    return tmp_path / ".onex"


def _failed(
    tmp_path: Path, receipt: ModelCloudDelegationReceipt, *extra: str
) -> Result:
    home = _ready(tmp_path)
    factory, _made = _factory(terminal_status="failed", receipt=receipt)
    command = ["delegate", _TASK, "--task-type", "summarization", "--poll-interval"]
    where = ["0.5", "--output-dir", str(tmp_path / "runs"), "--onex-home", str(home)]
    return CliRunner().invoke(
        cloud_group, [*command, *where, *extra], obj={"transport_factory": factory}
    )


def _last(result: Result) -> str:
    assert result.exit_code == 1, result.output
    assert "Traceback" not in result.output
    return " ".join(result.stderr.strip().splitlines()[-1].split())


def _assert_says(said: str, cause: str, where: str) -> None:
    if cause in KEY_SENTENCES:
        assert KEY_SENTENCES[cause].format(where=where) in said
        assert said.endswith(f"(run {RUN})")
    else:
        assert said == f"Error: {expected(cause, where, RUN)}"


def test_cloud_failure_cause_every_end_of_a_run_has_a_decision() -> None:
    """6: a new typed end, or a new refusal that the runtime words, turns this red."""
    assert set(BY_CODE) == set(Ended)
    assert set(BY_REFUSAL) == set(refusals._REFUSAL_REMEDIATION)
    assert set(BY_KEY_REFUSAL) == set(EnumCustomerKeyRefusalReason)
    said = {cause for _, cause in ENDINGS.values()}
    assert said == {*SENTENCES, *KEY_SENTENCES, "unknown"}  # no sentence is untested


@pytest.mark.parametrize("ending", ENDINGS)
def test_cloud_failure_cause_in_the_cli(ending: str, tmp_path: Path) -> None:
    sent, cause = ENDINGS[ending]
    _assert_says(_last(_failed(tmp_path, failed_receipt(sent))), cause, "DEV")


@pytest.mark.parametrize(
    ("env", "where"), [("staging", "STAGING"), ("prod", "OmniNode")]
)
@pytest.mark.parametrize(
    "ending", ["refusal provider_model_not_found", "no provider key"]
)
def test_cloud_failure_cause_in_the_cli_names_the_environment(
    ending: str, env: str, where: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ONEX_ENV", env)
    sent, cause = ENDINGS[ending]
    _assert_says(_last(_failed(tmp_path, failed_receipt(sent))), cause, where)


def test_cloud_failure_cause_in_the_cli_names_no_typed_address(tmp_path: Path) -> None:
    """The gateway of a person's own is not one of ours, and its address is not shown."""
    key_file = tmp_path / "key"
    key_file.write_text(_KEY)
    key_file.chmod(0o600)
    typed = ["--base-url", "https://own.example.test", "--api-key-file", str(key_file)]
    sent, cause = ENDINGS["refusal provider_model_not_found"]
    said = _last(_failed(tmp_path, failed_receipt(sent), *typed))
    _assert_says(said, cause, "your gateway")


@pytest.mark.parametrize(
    "receipt",
    [
        {"terminal_failure_code": "A_CODE_OF_TOMORROW"},
        {"terminal_failure_class": "timeout"},  # a class that no gateway writes
        {"terminal_failure_reason": ""},
        {"terminal_failure_reason": ": PROVIDER_BILLING"},
    ],
)
def test_cloud_failure_cause_that_the_cli_does_not_know(
    receipt: dict[str, str], tmp_path: Path
) -> None:
    fields: dict[str, Any] = {"status": "failed", "result_content": None} | receipt
    said = _last(_failed(tmp_path, _receipt(**fields)))
    assert said == f"Error: {UNKNOWN_CAUSE.format(run=RUN)}"


def test_cloud_failure_cause_after_an_answer_that_is_shown(tmp_path: Path) -> None:
    """11: the CLI prints the runtime's best draft, so it cannot say it is not shown."""
    sent = ENDINGS["code quality_gate_refused"][0]
    result = _failed(tmp_path, failed_receipt(sent, content="SYNTHETIC_DRAFT"))
    assert "SYNTHETIC_DRAFT" in result.stdout
    assert _last(result) == f"Error: {QUALITY_AFTER_AN_ANSWER} (run {RUN})"


@pytest.mark.parametrize("ending", ENDINGS)
def test_cloud_failure_cause_lines_name_only_options_the_command_has(
    ending: str, tmp_path: Path
) -> None:
    """3 and 7: every line of the CLI, the ones with the runtime's own words included."""
    receipt = failed_receipt(ENDINGS[ending][0])
    receipt = receipt.model_copy(update={"terminal_remediation": RAW_TEXT})
    result = _failed(tmp_path, receipt)
    command = cloud_group.commands["delegate"]
    has = {o for p in command.params if isinstance(p, click.Option) for o in p.opts}
    assert "--task-type" in has  # the comparison has something to compare with
    assert set(re.findall(r"(?<![\w-])--[a-z][a-z-]+", result.stderr)) <= has
    for raw in (_TASK, _KEY, "SYNTHETIC_PROVIDER_TEXT"):
        assert raw not in result.output
    for raw in ("SYNTHETIC", "ONEX_", "PROVIDER_", "tenant"):
        assert raw not in _last(result)


def test_cloud_failure_cause_the_cli_keeps_its_other_lines(tmp_path: Path) -> None:
    """The code, the class and what the runtime found stay above the last sentence, and
    the saved receipt keeps the whole reason, the option in it included."""
    receipt = failed_receipt(ENDINGS["every model tried"][0])
    result = _failed(tmp_path, receipt)
    assert "code: ONEX_DELEGATION_PROVIDER_ERROR" in result.stderr
    assert "class: DelegationTerminalFailure" in result.stderr
    assert "reason: PROVIDER_MODEL_NOT_FOUND (HTTP 404" in result.stderr
    assert "SYNTHETIC_MODEL_2" in result.stderr
    saved = json.loads((tmp_path / "runs" / _WORKFLOW_ID / "receipt.json").read_text())
    assert saved["terminal_failure_reason"] == receipt.terminal_failure_reason
    assert "--model" in saved["terminal_failure_reason"]  # what the screen leaves out


@pytest.mark.parametrize("ending", ENDINGS)
def test_cloud_failure_cause_json_gets_one_field_and_loses_none(
    ending: str, tmp_path: Path
) -> None:
    sent, cause = ENDINGS[ending]
    receipt = failed_receipt(sent)
    result = _failed(tmp_path, receipt, "--json")
    assert result.exit_code == 1
    document = json.loads(result.stdout)  # one object and nothing else
    named_cause = document.pop("failure_cause")
    assert named_cause == cause
    assert set(document) == {
        "workflow_id",
        "status",
        "task_type",
        "task_type_resolution",
        "response",
        "model",
        "total_tokens",
        "latency_ms",
        "run_dir",
        "environment",
        "dashboard",
        "remediation",
        "failure_code",
        "failure_reason",
        "own_computer_away",
    }
    assert document["own_computer_away"] is None
    assert document["failure_code"] == receipt.terminal_failure_code
    assert document["failure_reason"] == receipt.terminal_failure_reason


def test_cloud_failure_cause_json_of_a_finished_run_names_none(tmp_path: Path) -> None:
    home = _ready(tmp_path)
    factory, _made = _factory()
    command = ["delegate", _TASK, "--task-type", "summarization", "--json"]
    where = ["--output-dir", str(tmp_path / "runs"), "--onex-home", str(home)]
    result = CliRunner().invoke(
        cloud_group, [*command, *where], obj={"transport_factory": factory}
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["failure_cause"] is None


def test_cloud_failure_cause_keeps_a_sentence_with_an_option_the_command_has(
    tmp_path: Path,
) -> None:
    """13: only advice that cannot be followed goes; the rest of the line stays."""
    told = "Send it with --task-type code. Or name one with --model <model id>. Done."
    receipt = failed_receipt(ENDINGS["code timeout"][0])
    result = _failed(
        tmp_path, receipt.model_copy(update={"terminal_remediation": told})
    )
    assert "do: Send it with --task-type code. Done." in result.stderr
    assert "--model" not in result.output


@pytest.mark.parametrize("ending", ["timeout", "runtime_shutdown"])
@pytest.mark.parametrize("text", ["SYNTHETIC_DRAFT", " \n", ""])
def test_cloud_failure_cause_no_answer_after_a_text(
    ending: str, text: str, tmp_path: Path
) -> None:
    """16: the runtime sends an earlier draft along when a later model does not answer."""
    sent = ENDINGS[f"code {ending}"][0]
    result = _failed(tmp_path, failed_receipt(sent, content=text))
    shown = "SYNTHETIC_DRAFT" in result.stdout
    assert shown == bool(text.strip())
    line = NO_ANSWER_AFTER_A_TEXT if shown else SENTENCES["timeout"]
    assert _last(result) == f"Error: {line} (run {RUN})"


@pytest.mark.parametrize(
    ("code", "kind"),
    [("quota_exceeded", "daily_quota"), ("rate_limit_exceeded", "rate_limit")],
)
def test_cloud_failure_cause_a_used_up_limit_is_a_rate_limit(
    code: str, kind: str
) -> None:
    """17: what the one sentence rests on, not what onex says: the runtime tells a used-up
    daily limit from too many requests, and puts both under one class."""
    said = refusals.provider_refusal_kind(429, json.dumps({"error": {"code": code}}))
    assert said == kind
    assert refusals.CLASS_OF_REFUSAL[said] is Refused.RATE_LIMITED


@pytest.mark.parametrize(
    ("owner", "line"),
    [
        ("customer_key", SENTENCES["rate_limited"]),
        (None, SENTENCES["rate_limited"]),
        ("house", SENTENCES["rate_limited_other_key"]),
        ("none", SENTENCES["rate_limited_other_key"]),
    ],
)
def test_cloud_failure_cause_a_limit_on_whose_key(
    owner: str | None, line: str, tmp_path: Path
) -> None:
    sent = ENDINGS["code provider_quota_exhausted"][0] | {"credential_source": owner}
    said = _last(_failed(tmp_path, failed_receipt(sent)))
    assert said == f"Error: {line} (run {RUN})"


def test_cloud_failure_cause_your_own_server_on_a_gateway_of_your_own(
    tmp_path: Path,
) -> None:
    """20: the same sentence there, also after a text, and no address is shown."""
    key_file = tmp_path / "key"
    key_file.write_text(_KEY)
    key_file.chmod(0o600)
    typed = ["--base-url", "https://own.example.test", "--api-key-file", str(key_file)]
    sent = key_refusal(EnumCustomerKeyRefusalReason.ADDRESS_NOT_PUBLIC)
    result = _failed(tmp_path, failed_receipt(sent, "SYNTHETIC_DRAFT"), *typed)
    assert _last(result) == f"Error: {expected(OWN_SERVER, '', RUN)}"
    assert "own.example.test" not in result.output


@pytest.mark.parametrize(
    ("code", "sentence"),
    [
        (
            own_machine.ERROR_OFFLINE,
            "Your connected computer was away, so its model did not answer this task.",
        ),
        (
            own_machine.ERROR_SILENT_PAST_LIMIT,
            "Your connected computer did not answer this task in time.",
        ),
        (
            own_machine.ERROR_FAILED,
            "Your connected computer gave no usable answer to this task.",
        ),
        (
            own_machine.ERROR_TENANT,
            "The cloud did not accept your connected computer for this task. "
            "Connect it again.",
        ),
    ],
)
def test_cloud_failure_cause_your_own_computer_keeps_its_one_sentence(
    code: str, sentence: str, tmp_path: Path
) -> None:
    """21: that sentence and the run, once, and neither a second cause nor the code."""
    result = _failed(tmp_path, failed_receipt({"failure_reason": code}))
    assert _last(result) == f"Error: {sentence} (run {RUN})"
    assert " ".join(result.output.split()).count(sentence) == 1
    assert "does not know why" not in result.output
    assert "own-machine" not in result.output


def test_cloud_failure_cause_after_your_own_computer_was_away(tmp_path: Path) -> None:
    """22: the failure of the model that took over keeps its code, reason and advice."""
    receipt = failed_receipt(ENDINGS["refusal provider_billing"][0]).model_copy(
        update={
            "own_machine_away": "The connected machine 'onex-1' was away.",
            "terminal_remediation": "Add credit with the provider.",
        }
    )
    result = _failed(tmp_path, receipt)
    said = " ".join(result.output.split())
    assert "Your connected computer was away, so another model answered" in said
    assert _last(result) == f"Error: {expected('provider_billing', '', RUN)}"
    assert str(receipt.terminal_failure_code) in said
    assert " ".join(str(receipt.terminal_failure_reason).split()) in said
    assert "Add credit with the provider." in said
    assert "onex-1" not in said


@pytest.mark.parametrize("ending", ON_YOUR_GATEWAY)
def test_cloud_failure_cause_the_provider_key_on_a_gateway_of_your_own(
    ending: str, tmp_path: Path
) -> None:
    """18: nobody can add a key for that gateway in the OmniNode app."""
    key_file = tmp_path / "key"
    key_file.write_text(_KEY)
    key_file.chmod(0o600)
    typed = ["--base-url", "https://own.example.test", "--api-key-file", str(key_file)]
    result = _failed(tmp_path, failed_receipt(ENDINGS[ending][0]), *typed)
    assert _last(result) == f"Error: {ON_YOUR_GATEWAY[ending]} (run {RUN})"
    assert "own.example.test" not in result.output


@pytest.mark.parametrize(
    ("env", "where"), [("dev", "DEV"), ("staging", "STAGING"), ("prod", "OmniNode")]
)
@pytest.mark.parametrize("ending", ON_YOUR_GATEWAY)
def test_cloud_failure_cause_the_provider_key_on_our_gateways(
    ending: str, env: str, where: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ONEX_ENV", env)
    sent, cause = ENDINGS[ending]
    said = _last(_failed(tmp_path, failed_receipt(sent)))
    _assert_says(said, cause, where)
    assert "in the OmniNode app under Provider keys" in said
