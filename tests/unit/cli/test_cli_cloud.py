# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex cloud`` command surface (OMN-16967).

The client is injected through ``ctx.obj["transport_factory"]`` — the command's
REAL wiring runs (option parsing, credential resolution, file writing, exit
codes); only the HTTP client is substituted. The client's own transport
behaviour is covered separately against ``httpx.MockTransport`` in
``tests/unit/cloud/test_transport_cloud_delegation.py``; duplicating it here would
prove nothing about the command.

The saved files are asserted as first-class output, not as a side effect: the
operator's stated reason for preferring a terminal client over a browser demo is
that a browser cannot keep what it generates.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any, NamedTuple

import httpx
import pytest
from click.testing import CliRunner
from omnibase_core.enums.enum_core_error_code import EnumCoreErrorCode
from omnibase_core.errors.model_onex_error import ModelOnexError

from omnimarket.cli.cli_cloud import cloud_group
from omnimarket.cloud.completion_bound import read_declared_completion_bound
from omnimarket.cloud.model_cloud_delegation import (
    ModelCloudDelegationAck,
    ModelCloudDelegationReceipt,
    ModelCloudDelegationStatus,
)
from omnimarket.cloud.transport_cloud_delegation import TransportCloudDelegation
from omnimarket.handlers import task_context
from omnimarket.handlers.gateway_prompt import TOO_LONG
from omnimarket.handlers.task_context import (
    ChosenFile,
    Exchange,
    Passage,
    TaskContext,
)

pytestmark = pytest.mark.unit

_WORKFLOW_ID = "88ceab3f-37b3-4125-bc67-4c46a19eee5b"
_BASE_URL = "https://dev.api.omninode.ai"
_KEY = "onxk_testkey"

# Options this command reads from the environment. ``CliRunner`` inherits the
# real ``os.environ``, so a developer with ``ONEX_API_BASE_URL`` exported —
# pointing at a local gateway, say — would otherwise silently satisfy the very
# "no configured origin" state several of these tests exist to prove is a
# refusal. Cleared for every test so the environment is an input the tests set,
# never one they inherit.
_CLI_ENV_VARS = ("ONEX_API_BASE_URL", "ONEX_API_KEY_FILE")


@pytest.fixture(autouse=True)
def _isolate_cli_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _CLI_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    # OMN-27629: these runs use the dev gateway, so they run as `onex --dev`.
    monkeypatch.setenv("ONEX_ENV", "dev")


def _ack(*, correlation_id: uuid.UUID) -> ModelCloudDelegationAck:
    return ModelCloudDelegationAck.model_validate(
        {
            "workflow_id": _WORKFLOW_ID,
            "envelope_id": str(uuid.uuid4()),
            "correlation_id": str(correlation_id),
            "workflow_type": "delegation-inference",
            "status": "published",
        }
    )


def _status(status: str) -> ModelCloudDelegationStatus:
    """Identity is a placeholder here; the fake gateway stamps it on the way out."""
    return ModelCloudDelegationStatus.model_validate(
        {
            "workflow_id": _WORKFLOW_ID,
            "workflow_type": "delegation-inference",
            "status": status,
            "envelope_id": str(uuid.uuid4()),
            "correlation_id": str(uuid.uuid4()),
            "command_topic": "onex.cmd.delegation.inference.v1",
            "submitted_at": "2026-08-29T15:00:00Z",
            "updated_at": "2026-08-29T15:00:08Z",
        }
    )


def _receipt(
    *,
    result_content: str | None = "A delegation receipt proves what ran.",
    status: str = "completed",
    terminal_model_used: str = "gemini-2.5-flash-lite",
    route: str | None = None,
    provider: str | None = None,
    terminal_failure_class: str | None = None,
    terminal_failure_code: str | None = None,
    terminal_failure_reason: str | None = None,
    terminal_remediation: str | None = None,
) -> ModelCloudDelegationReceipt:
    """Receipt CONTENT. Its identity is a placeholder — see ``_FakeTransport``.

    ``workflow_id``/``correlation_id`` are stamped by the fake gateway on the
    way out, exactly as the real one does (``routers/workflows.py`` mints one
    correlation id per submission, writes it on the ``gateway_workflows`` row,
    and the receipt renderer copies it back off that row). A test that wants a
    receipt which does NOT bind to its submission asks for that explicitly.
    """
    return ModelCloudDelegationReceipt.model_validate(
        {
            "workflow_id": _WORKFLOW_ID,
            "tenant_id": str(uuid.uuid4()),
            "correlation_id": str(uuid.uuid4()),
            "workflow_type": "delegation-inference",
            "status": status,
            "submitted_at": "2026-08-29T15:00:00Z",
            "completed_at": "2026-08-29T15:00:08Z",
            "terminal_model_used": terminal_model_used,
            "terminal_total_tokens": 99,
            "terminal_latency_ms": 1083,
            "route": route,
            "provider": provider,
            "result_content": result_content,
            "terminal_failure_class": terminal_failure_class,
            "terminal_failure_code": terminal_failure_code,
            "terminal_failure_reason": terminal_failure_reason,
            "terminal_remediation": terminal_remediation,
            "event_count": 4,
            "projection_row_hash": "31266a6d",
            "terminal_event_hash": "9fe84da7",
            "verifier": "my-laptop",
        }
    )


class _FakeTransport:
    """Stands in for ``TransportCloudDelegation`` at the constructor seam.

    It behaves like a CORRECT gateway by default: the ack, the terminal status
    and the receipt all carry the one ``correlation_id`` this submission was
    given, because that is what the real gateway does. The four
    ``*_workflow_id`` / ``*_correlation_id`` knobs are how a test asks it to
    behave like a broken or confused one — answering with another run's
    envelope — which is the case the command must refuse rather than file.
    """

    def __init__(
        self,
        *,
        base_url: str,
        api_key: Any,
        timeout_seconds: float = 30.0,
        submit_error: Exception | None = None,
        terminal_status: str = "completed",
        receipt: ModelCloudDelegationReceipt | None = None,
        receipt_workflow_id: uuid.UUID | None = None,
        receipt_correlation_id: uuid.UUID | None = None,
        status_workflow_id: uuid.UUID | None = None,
        status_correlation_id: uuid.UUID | None = None,
    ) -> None:
        self.base_url = base_url
        self.api_key = api_key
        self.timeout_seconds = timeout_seconds
        self._submit_error = submit_error
        self._terminal_status = terminal_status
        self._receipt = receipt if receipt is not None else _receipt()
        self._correlation_id = uuid.uuid4()
        self._receipt_workflow_id_override = receipt_workflow_id
        self._receipt_correlation_id = receipt_correlation_id
        self._status_workflow_id = status_workflow_id
        self._status_correlation_id = status_correlation_id
        self.submitted: dict[str, Any] | None = None

    def __enter__(self) -> _FakeTransport:
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None

    def submit(
        self, *, prompt: str, task_type: str, max_tokens: int | None
    ) -> ModelCloudDelegationAck:
        if self._submit_error is not None:
            raise self._submit_error
        self.submitted = {
            "prompt": prompt,
            "task_type": task_type,
            "max_tokens": max_tokens,
        }
        return _ack(correlation_id=self._correlation_id)

    def poll_until_terminal(
        self,
        workflow_id: str,
        *,
        deadline_seconds: float,
        interval_seconds: float,
        max_interval_seconds: float,
        # OMN-18296: names where the deadline came from, so the timeout error can
        # distinguish a caller-chosen budget from the platform's declared bound.
        deadline_source: str | None = None,
    ) -> ModelCloudDelegationStatus:
        self.poll_schedule = (deadline_seconds, interval_seconds, max_interval_seconds)
        self.poll_deadline_source = deadline_source
        return _status(self._terminal_status).model_copy(
            update={
                "workflow_id": self._status_workflow_id or uuid.UUID(workflow_id),
                "correlation_id": self._status_correlation_id or self._correlation_id,
            }
        )

    def receipt(
        self, workflow_id: str, *, runner_identity: str
    ) -> ModelCloudDelegationReceipt:
        self.runner_identity = runner_identity
        # Recorded because the workflow id is interpolated into the gateway URL
        # path by the real transport; the value that arrives here IS the path
        # segment, so normalisation has to be asserted on it, not inferred.
        self.receipt_workflow_id = workflow_id
        return self._receipt.model_copy(
            update={
                "workflow_id": self._receipt_workflow_id_override
                or uuid.UUID(workflow_id),
                "correlation_id": self._receipt_correlation_id or self._correlation_id,
            }
        )


def _factory(**overrides: Any) -> tuple[Any, list[_FakeTransport]]:
    made: list[_FakeTransport] = []

    def factory(**kwargs: Any) -> _FakeTransport:
        client = _FakeTransport(**{**kwargs, **overrides})
        made.append(client)
        return client

    return factory, made


def _logged_in(tmp_path: Path) -> Path:
    """Write a real credential store, so credential resolution is exercised."""
    home = tmp_path / "onex-home"
    from omnibase_infra.gateway.client.store_gateway_credential import (
        StoreGatewayCredential,
    )

    StoreGatewayCredential(onex_home=home).save_api_key(
        tenant_slug="default", api_key=_KEY, base_url=_BASE_URL
    )
    _signed_in_on_dev(home)
    return home


def _signed_in_on_dev(home: Path) -> None:
    """The DEV sign-in a saved key needs (OMN-27629 E17)."""
    from datetime import UTC, datetime, timedelta

    from pydantic import SecretStr

    from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
        load_sign_in_environments,
    )
    from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
        StoreSignInSession,
    )
    from omnimarket.nodes.node_onex_sign_in_effect.models.model_sign_in_session import (
        ModelSignInSession,
    )

    dev = load_sign_in_environments()[1]["dev"]
    StoreSignInSession(onex_home=home).save(
        ModelSignInSession(
            environment="dev",
            issuer=dev.issuer,
            client_id=dev.client_id,
            email="you@example.com",
            subject="s",
            token_endpoint=f"{dev.issuer}/token",
            revocation_endpoint=f"{dev.issuer}/revoke",
            access_token=SecretStr("a"),
            refresh_token=SecretStr("r"),
            access_expires_at=datetime.now(UTC) + timedelta(minutes=5),
        )
    )


# ---------------------------------------------------------------------------
# delegate — the customer's one command
# ---------------------------------------------------------------------------


def test_an_unset_timeout_waits_for_the_contract_declared_bound(
    tmp_path: Path,
) -> None:
    """OMN-18296: the client's patience comes from the platform, not from itself.

    Before this, ``--timeout`` defaulted to a hardcoded 300 seconds with no
    relationship to the 900 second bound the runtime was working to, so a caller
    could abandon a delegation the platform was still willing to finish — and
    could not tell that from one the platform had silently stopped working on.
    """
    home = _logged_in(tmp_path)
    factory, made = _factory()

    result = CliRunner().invoke(
        cloud_group,
        [
            "delegate",
            "Summarize what a delegation receipt proves.",
            "--task-type",
            "summarization",
            "--output-dir",
            str(tmp_path / "runs"),
            "--onex-home",
            str(home),
        ],
        obj={"transport_factory": factory},
    )

    assert result.exit_code == 0, result.output
    declared = read_declared_completion_bound().max_wall_seconds
    assert made[0].poll_schedule is not None
    assert made[0].poll_schedule[0] == float(declared)
    assert made[0].poll_deadline_source is not None, (
        "a budget taken from the platform's declared bound must say so, so the "
        "timeout error can name whose bound was spent"
    )


def test_delegate_prints_the_result_and_saves_it_to_disk(tmp_path: Path) -> None:
    """AC1 + AC3 + AC4 in one path: output printed, files written, receipt saved."""
    home = _logged_in(tmp_path)
    factory, made = _factory()
    out = tmp_path / "runs"

    result = CliRunner().invoke(
        cloud_group,
        [
            "delegate",
            "Summarize what a delegation receipt proves.",
            "--task-type",
            "summarization",
            "--max-tokens",
            "512",
            "--output-dir",
            str(out),
            "--onex-home",
            str(home),
            "--poll-interval",
            "0.5",
        ],
        obj={"transport_factory": factory},
    )

    assert result.exit_code == 0, result.output
    assert "A delegation receipt proves what ran." in result.stdout

    run_dir = out / _WORKFLOW_ID
    assert (run_dir / "result.txt").read_text() == (
        "A delegation receipt proves what ran."
    )

    receipt_doc = json.loads((run_dir / "receipt.json").read_text())
    assert receipt_doc["terminal_model_used"] == "gemini-2.5-flash-lite"
    assert receipt_doc["projection_row_hash"] == "31266a6d"
    # ...and it is THIS run's receipt: the model name above is only the route
    # that answered if the receipt binds to the submission that was made.
    assert receipt_doc["workflow_id"] == _WORKFLOW_ID
    assert receipt_doc["correlation_id"] == str(made[0]._correlation_id)

    run_doc = json.loads((run_dir / "run.json").read_text())
    assert run_doc["workflow_id"] == _WORKFLOW_ID
    assert run_doc["task_type"] == "summarization"
    assert run_doc["max_tokens"] == 512
    assert run_doc["base_url"] == _BASE_URL

    # the paths are reported, so a customer knows where their work landed
    assert str(run_dir / "result.txt") in result.stderr
    assert made[0].submitted == {
        "prompt": "Summarize what a delegation receipt proves.",
        "task_type": "summarization",
        "max_tokens": 512,
    }


def test_delegate_uses_the_stored_credential_without_it_appearing_in_argv(
    tmp_path: Path,
) -> None:
    home = _logged_in(tmp_path)
    factory, made = _factory()

    result = CliRunner().invoke(
        cloud_group,
        [
            "delegate",
            "p",
            "--task-type",
            "summarization",
            "--output-dir",
            str(tmp_path / "runs"),
            "--onex-home",
            str(home),
            "--poll-interval",
            "0.5",
        ],
        obj={"transport_factory": factory},
    )

    assert result.exit_code == 0, result.output
    assert made[0].base_url == _BASE_URL
    assert made[0].api_key.get_secret_value() == _KEY


def test_delegate_refuses_when_no_credential_is_configured(tmp_path: Path) -> None:
    """No stored key and no key file is a refusal naming the fix — never a guess."""
    factory, _made = _factory()

    result = CliRunner().invoke(
        cloud_group,
        [
            "delegate",
            "p",
            "--task-type",
            "summarization",
            "--output-dir",
            str(tmp_path / "runs"),
            "--onex-home",
            str(tmp_path / "empty"),
        ],
        obj={"transport_factory": factory},
    )

    assert result.exit_code != 0
    # OMN-27629: the fix names the environment the run uses (here `onex --dev`).
    assert "onex --dev cloud login" in result.stderr


def test_delegate_refuses_a_key_file_with_no_base_url(tmp_path: Path) -> None:
    """The L7 defect class: no hardcoded origin, so an unset one must fail fast."""
    key_file = tmp_path / "key"
    key_file.write_text(_KEY)
    key_file.chmod(0o600)
    factory, _made = _factory()

    result = CliRunner().invoke(
        cloud_group,
        [
            "delegate",
            "p",
            "--task-type",
            "summarization",
            "--api-key-file",
            str(key_file),
            "--output-dir",
            str(tmp_path / "runs"),
            "--onex-home",
            str(tmp_path / "empty"),
        ],
        obj={"transport_factory": factory},
    )

    assert result.exit_code != 0
    assert "no default gateway" in result.stderr


def test_delegate_refuses_a_world_readable_key_file(tmp_path: Path) -> None:
    key_file = tmp_path / "key"
    key_file.write_text(_KEY)
    key_file.chmod(0o644)
    factory, _made = _factory()

    result = CliRunner().invoke(
        cloud_group,
        [
            "delegate",
            "p",
            "--task-type",
            "summarization",
            "--api-key-file",
            str(key_file),
            "--base-url",
            _BASE_URL,
            "--output-dir",
            str(tmp_path / "runs"),
        ],
        obj={"transport_factory": factory},
    )

    assert result.exit_code != 0
    assert "0600" in result.stderr


def test_delegate_surfaces_a_fenced_type_refusal_verbatim(tmp_path: Path) -> None:
    home = _logged_in(tmp_path)
    factory, _made = _factory(
        submit_error=ModelOnexError(
            "the gateway declares workflow type 'delegation-inference' but has "
            "it FENCED",
            error_code=EnumCoreErrorCode.UNSUPPORTED_OPERATION,
        )
    )

    result = CliRunner().invoke(
        cloud_group,
        [
            "delegate",
            "p",
            "--task-type",
            "summarization",
            "--output-dir",
            str(tmp_path / "runs"),
            "--onex-home",
            str(home),
        ],
        obj={"transport_factory": factory},
    )

    assert result.exit_code != 0
    assert "FENCED" in result.stderr


def test_delegate_surfaces_a_401_without_retrying(tmp_path: Path) -> None:
    home = _logged_in(tmp_path)
    factory, made = _factory(
        submit_error=ModelOnexError(
            "the gateway rejected the API key (401)",
            error_code=EnumCoreErrorCode.AUTHENTICATION_ERROR,
        )
    )

    result = CliRunner().invoke(
        cloud_group,
        [
            "delegate",
            "p",
            "--task-type",
            "summarization",
            "--output-dir",
            str(tmp_path / "runs"),
            "--onex-home",
            str(home),
        ],
        obj={"transport_factory": factory},
    )

    assert result.exit_code != 0
    # OMN-27629: a refused key is one plain line, never the gateway's code or status.
    assert "did not accept your cloud key" in result.stderr
    assert "ONEX_CORE" not in result.stderr
    assert len(made) == 1


def test_a_quota_failed_run_exits_nonzero_and_still_saves_the_receipt(
    tmp_path: Path,
) -> None:
    """The quota-dead shape: accepted, terminal ``failed``, no content.

    This must NOT read as an empty success, and the receipt must survive —
    a failed run's receipt is precisely the evidence for why it failed.
    """
    home = _logged_in(tmp_path)
    out = tmp_path / "runs"
    factory, _made = _factory(
        terminal_status="failed",
        receipt=_receipt(result_content=None, status="failed"),
    )

    result = CliRunner().invoke(
        cloud_group,
        [
            "delegate",
            "p",
            "--task-type",
            "summarization",
            "--output-dir",
            str(out),
            "--onex-home",
            str(home),
            "--poll-interval",
            "0.5",
        ],
        obj={"transport_factory": factory},
    )

    assert result.exit_code != 0
    assert "onex does not know why" in result.stderr

    run_dir = out / _WORKFLOW_ID
    assert (run_dir / "receipt.json").exists()
    # an empty result.txt would misrepresent "no content" as "an empty answer"
    assert not (run_dir / "result.txt").exists()


# ---------------------------------------------------------------------------
# a failed run says WHY, and the customer can act on it (OMN-17372 AC2)
#
# The quota test above is the case where the gateway named no cause. These are
# the cases where it did: the CLI must print the code and the remediation, exit
# non-zero, and write both into the run's own files -- otherwise the typed
# refusal the platform already produced stops at the terminal window.
# ---------------------------------------------------------------------------

_REFUSAL_CODE = "ONEX_MARKET_CUSTOMER_PROVIDER_KEY_ABSENT"
_REFUSAL_REMEDIATION = "Register a provider key for this tenant and retry."
# The remediation variant that names an endpoint is redacted by the producer's
# own sanitizer by design; it must never reach a customer surface, here least
# of all -- the CLI writes what it prints to disk.
_REDACTED_REMEDIATION_FRAGMENT = "/v1/tenants/me/inference-credentials"


def _refused_receipt() -> ModelCloudDelegationReceipt:
    return _receipt(
        result_content=None,
        status="failed",
        terminal_model_used="none",
        terminal_failure_class="CustomerKeyRefusedError",
        terminal_failure_code=_REFUSAL_CODE,
        terminal_failure_reason=(
            f"[{_REFUSAL_CODE}] delegation.customer_provider_key.absent: "
            "delegation refused for tenant 'operator-ledger-probe' "
            "(task_type='summarization', surface=cloud): no provider key is "
            f"registered for this tenant. {_REFUSAL_REMEDIATION}"
        ),
        terminal_remediation=_REFUSAL_REMEDIATION,
    )


def _run_refused(tmp_path: Path, out: Path) -> Any:
    home = _logged_in(tmp_path)
    factory, _made = _factory(terminal_status="failed", receipt=_refused_receipt())
    return CliRunner().invoke(
        cloud_group,
        [
            "delegate",
            "p",
            "--task-type",
            "summarization",
            "--output-dir",
            str(out),
            "--onex-home",
            str(home),
            "--poll-interval",
            "0.5",
        ],
        obj={"transport_factory": factory},
    )


def test_a_refused_run_prints_the_code_and_the_remediation_and_exits_nonzero(
    tmp_path: Path,
) -> None:
    out = tmp_path / "runs"
    result = _run_refused(tmp_path, out)

    assert result.exit_code != 0
    assert _REFUSAL_CODE in result.stderr
    assert "CustomerKeyRefusedError" in result.stderr
    assert _REFUSAL_REMEDIATION in result.stderr
    assert "Your team has no model provider key on DEV yet" in result.stderr


def test_a_refused_run_does_not_report_it_as_an_empty_answer(
    tmp_path: Path,
) -> None:
    """ "the runtime returned no content" is true of us, false of the customer."""
    out = tmp_path / "runs"
    result = _run_refused(tmp_path, out)

    assert "the runtime returned no content" not in result.stderr


def test_a_refused_run_writes_the_attribution_into_receipt_and_run_json(
    tmp_path: Path,
) -> None:
    out = tmp_path / "runs"
    result = _run_refused(tmp_path, out)
    assert result.exit_code != 0

    run_dir = out / _WORKFLOW_ID
    receipt_doc = json.loads((run_dir / "receipt.json").read_text())
    assert receipt_doc["terminal_failure_code"] == _REFUSAL_CODE
    assert receipt_doc["terminal_failure_class"] == "CustomerKeyRefusedError"
    assert receipt_doc["terminal_remediation"] == _REFUSAL_REMEDIATION

    run_doc = json.loads((run_dir / "run.json").read_text())
    assert run_doc["failure_code"] == _REFUSAL_CODE
    assert run_doc["failure_class"] == "CustomerKeyRefusedError"
    assert run_doc["remediation"] == _REFUSAL_REMEDIATION
    assert _REFUSAL_CODE in run_doc["failure_reason"]


def test_a_failed_run_hands_its_reason_to_the_onex_tui(tmp_path: Path) -> None:
    """The onex TUI reads `--json`; a run with no code is named only by its reason
    (run 40bb81de, 2026-12-15), so the reason must be in that document."""
    home = _logged_in(tmp_path)
    factory, _made = _factory(terminal_status="failed", receipt=_refused_receipt())
    result = CliRunner().invoke(
        cloud_group,
        [
            "delegate",
            "p",
            "--task-type",
            "summarization",
            "--output-dir",
            str(tmp_path / "runs"),
            "--onex-home",
            str(home),
            "--poll-interval",
            "0.5",
            "--json",
        ],
        obj={"transport_factory": factory},
    )
    assert result.exit_code != 0
    document = json.loads(result.stdout.strip().splitlines()[-1])
    assert _REFUSAL_CODE in document["failure_reason"]


def test_the_redacted_remediation_variant_never_reaches_the_customer(
    tmp_path: Path,
) -> None:
    out = tmp_path / "runs"
    result = _run_refused(tmp_path, out)

    written = (out / _WORKFLOW_ID / "receipt.json").read_text() + (
        out / _WORKFLOW_ID / "run.json"
    ).read_text()
    assert _REDACTED_REMEDIATION_FRAGMENT not in result.stderr
    assert _REDACTED_REMEDIATION_FRAGMENT not in written


def test_a_successful_run_prints_no_failure_attribution(tmp_path: Path) -> None:
    """Nothing to explain, and nothing invented to explain it with."""
    home = _logged_in(tmp_path)
    out = tmp_path / "runs"
    factory, _made = _factory()

    result = CliRunner().invoke(
        cloud_group,
        [
            "delegate",
            "p",
            "--task-type",
            "summarization",
            "--output-dir",
            str(out),
            "--onex-home",
            str(home),
            "--poll-interval",
            "0.5",
        ],
        obj={"transport_factory": factory},
    )

    assert result.exit_code == 0, result.output
    assert "code:" not in result.stderr
    run_doc = json.loads((out / _WORKFLOW_ID / "run.json").read_text())
    assert run_doc["failure_code"] is None
    assert run_doc["remediation"] is None


def test_a_known_backend_pair_is_preserved_in_the_saved_receipt(tmp_path: Path) -> None:
    """The CLI saves the factual receipt pair; it does not reconstruct either side."""
    home = _logged_in(tmp_path)
    out = tmp_path / "runs"
    factory, _made = _factory(
        receipt=_receipt(route="byok-openrouter", provider="openrouter")
    )

    result = CliRunner().invoke(
        cloud_group,
        [
            "delegate",
            "p",
            "--task-type",
            "summarization",
            "--output-dir",
            str(out),
            "--onex-home",
            str(home),
            "--poll-interval",
            "0.5",
        ],
        obj={"transport_factory": factory},
    )

    assert result.exit_code == 0, result.output
    receipt_doc = json.loads((out / _WORKFLOW_ID / "receipt.json").read_text())
    assert (receipt_doc["route"], receipt_doc["provider"]) == (
        "byok-openrouter",
        "openrouter",
    )


def test_an_older_gateway_answer_without_the_attribution_still_parses(
    tmp_path: Path,
) -> None:
    """A client that refuses an older server's receipt files no receipt at all."""
    legacy = {
        "workflow_id": _WORKFLOW_ID,
        "tenant_id": str(uuid.uuid4()),
        "correlation_id": str(uuid.uuid4()),
        "workflow_type": "delegation-inference",
        "status": "failed",
        "submitted_at": "2026-08-29T15:00:00Z",
        "completed_at": "2026-08-29T15:00:08Z",
        "terminal_model_used": "none",
        "terminal_total_tokens": 0,
        "terminal_latency_ms": 694,
        "result_content": None,
        "event_count": 1,
        "projection_row_hash": "31266a6d",
        "terminal_event_hash": "9fe84da7",
        "verifier": "my-laptop",
    }
    parsed = ModelCloudDelegationReceipt.model_validate(legacy)
    assert (parsed.route, parsed.provider) == (None, None)
    assert parsed.terminal_failure_code is None
    assert parsed.terminal_remediation is None
    # OMN-18196: the provenance fields obey the same rule, for the same reason.
    # A gateway that predates them must not cost the customer their receipt.
    assert parsed.credential_source is None
    assert parsed.route is None
    assert parsed.provider is None


def test_a_receipt_naming_the_customers_own_key_parses_it(tmp_path: Path) -> None:
    """OMN-18196: the fact that distinguishes a BYOK run from a house one.

    Axiom 9 forbids a customer route binding a house credential. The model name
    cannot witness that -- the same model is reachable on both -- so the
    gateway stamps the credential class from the resolution the effect boundary
    performed, and the client copies it verbatim onto the receipt it writes to
    disk.
    """
    payload = _receipt().model_dump(mode="json")
    payload.update(
        {
            "credential_source": "customer_key",
            "route": "byok-openrouter",
            "provider": "openrouter",
        }
    )
    parsed = ModelCloudDelegationReceipt.model_validate(payload)
    assert parsed.credential_source == "customer_key"
    assert parsed.provider == "openrouter"


def test_a_receipt_naming_a_house_credential_parses_it(tmp_path: Path) -> None:
    """The same field observed NOT in its passing state.

    A field only ever seen reading ``customer_key`` is indistinguishable from a
    field hardcoded to ``customer_key``. This is the case that tells them
    apart on the client side.
    """
    payload = _receipt().model_dump(mode="json")
    payload["credential_source"] = "house"
    assert (
        ModelCloudDelegationReceipt.model_validate(payload).credential_source == "house"
    )


def test_a_credential_class_this_client_has_never_heard_of_still_parses(
    tmp_path: Path,
) -> None:
    """Why this field is typed ``str`` on the client and an enum on the server.

    This read model ships to customer laptops and is upgraded on the customer's
    schedule. A closed enum here would turn the next value the server learns to
    emit into a parse failure on every installed copy at once -- a server-side
    improvement becoming a client-side outage, which is the same failure this
    module's ``extra="ignore"`` exists to prevent. Callers compare against the
    three known strings and treat anything else as unrecognised.
    """
    payload = _receipt().model_dump(mode="json")
    payload["credential_source"] = "a_class_invented_after_this_cli_shipped"
    parsed = ModelCloudDelegationReceipt.model_validate(payload)
    assert parsed.credential_source == "a_class_invented_after_this_cli_shipped"


# ---------------------------------------------------------------------------
# the receipt has to be about the submission that was made (OMN-17938)
#
# Everything above proves the command COPIES the gateway's answer faithfully.
# None of it can fail when the answer is about a different run: the run
# directory is named from the ack, the fields inside come from the response,
# and nothing in between compares the two. These are the tests that can.
# ---------------------------------------------------------------------------

_OTHER_WORKFLOW_ID = uuid.UUID("11111111-2222-3333-4444-555555555555")


def _delegate(tmp_path: Path, home: Path, factory: Any, out: Path) -> Any:
    return CliRunner().invoke(
        cloud_group,
        [
            "delegate",
            "Summarize what a delegation receipt proves.",
            "--task-type",
            "summarization",
            "--output-dir",
            str(out),
            "--onex-home",
            str(home),
            "--poll-interval",
            "0.5",
        ],
        obj={"transport_factory": factory},
    )


def test_delegate_refuses_a_receipt_for_a_different_workflow(tmp_path: Path) -> None:
    """A receipt filed under another run's id is not evidence about this one."""
    home = _logged_in(tmp_path)
    out = tmp_path / "runs"
    factory, _made = _factory(receipt_workflow_id=_OTHER_WORKFLOW_ID)

    result = _delegate(tmp_path, home, factory, out)

    assert result.exit_code != 0
    assert str(_OTHER_WORKFLOW_ID) in result.stderr
    assert _WORKFLOW_ID in result.stderr
    # nothing is written: a mislabelled receipt on disk outlives the session
    # that could have explained it.
    assert not (out / _WORKFLOW_ID).exists()
    assert not (out / str(_OTHER_WORKFLOW_ID)).exists()


def test_delegate_refuses_a_receipt_carrying_another_runs_correlation_id(
    tmp_path: Path,
) -> None:
    """The relabelled-stale-answer shape, and the one the workflow id misses.

    Same workflow id, a correlation id from some earlier submission, and a
    different model on the receipt. Copied faithfully, this reports the route
    that answered SOMETHING ELSE as the route that answered this prompt.
    """
    home = _logged_in(tmp_path)
    out = tmp_path / "runs"
    stale_correlation_id = uuid.uuid4()
    factory, _made = _factory(
        receipt_correlation_id=stale_correlation_id,
        receipt=_receipt(terminal_model_used="a-route-that-answered-something-else"),
    )

    result = _delegate(tmp_path, home, factory, out)

    assert result.exit_code != 0
    assert str(stale_correlation_id) in result.stderr
    assert "a-route-that-answered-something-else" not in result.stdout
    assert not (out / _WORKFLOW_ID).exists()


def test_delegate_refuses_a_terminal_status_for_a_different_submission(
    tmp_path: Path,
) -> None:
    """``run.json``'s terminal_status comes from this envelope — same rule."""
    home = _logged_in(tmp_path)
    out = tmp_path / "runs"
    other_correlation_id = uuid.uuid4()
    factory, _made = _factory(status_correlation_id=other_correlation_id)

    result = _delegate(tmp_path, home, factory, out)

    assert result.exit_code != 0
    assert str(other_correlation_id) in result.stderr
    assert not (out / _WORKFLOW_ID).exists()


def test_delegate_still_saves_a_bound_receipt_that_reports_failure(
    tmp_path: Path,
) -> None:
    """Positive control for the three refusals above.

    A terminal ``failed`` run binds to its submission perfectly well; the
    refusal is about identity, never about the disposition. Without this, a
    check that rejected everything would look identical to a correct one.
    """
    home = _logged_in(tmp_path)
    out = tmp_path / "runs"
    factory, _made = _factory(
        terminal_status="failed",
        receipt=_receipt(result_content=None, status="failed"),
    )

    result = _delegate(tmp_path, home, factory, out)

    assert result.exit_code != 0
    assert "onex does not know why" in result.stderr
    assert (out / _WORKFLOW_ID / "receipt.json").exists()


# ---------------------------------------------------------------------------
# receipt — retrieve a run that outlived its poll window (AC4)
# ---------------------------------------------------------------------------


def test_receipt_fetches_and_saves_an_existing_run(tmp_path: Path) -> None:
    home = _logged_in(tmp_path)
    out = tmp_path / "runs"
    factory, _made = _factory()

    result = CliRunner().invoke(
        cloud_group,
        [
            "receipt",
            _WORKFLOW_ID,
            "--output-dir",
            str(out),
            "--onex-home",
            str(home),
        ],
        obj={"transport_factory": factory},
    )

    assert result.exit_code == 0, result.output
    assert (out / _WORKFLOW_ID / "receipt.json").exists()
    assert "A delegation receipt proves what ran." in result.stdout


def test_receipt_refuses_a_body_for_a_workflow_other_than_the_one_asked_for(
    tmp_path: Path,
) -> None:
    """The fetch path needs the same binding the delegate path already has.

    ``delegate`` compares the gateway's answer against the ack it just got
    (:606-607). ``receipt`` has no ack — its whole input is the id on the
    command line — so the id IS the submission here, and comparing the body's
    ``workflow_id`` against it is the same assertion with the only field a
    bare fetch can compare.

    Without it the run directory is named from the ARGUMENT while every field
    inside ``receipt.json`` comes from the RESPONSE, so a gateway answering
    about another workflow is saved under the id that was asked for, and its
    ``terminal_model_used`` is printed as the route that ran this workflow.
    That file is indistinguishable on disk from a real one and outlives the
    session that could have explained it.

    Correlation id is deliberately NOT compared: there is no ack to compare it
    to, and the id the body carries is the correct one for the workflow it
    names. Asserting it here would reject every legitimate fetch.
    """
    home = _logged_in(tmp_path)
    out = tmp_path / "runs"
    factory, _made = _factory(receipt_workflow_id=_OTHER_WORKFLOW_ID)

    result = CliRunner().invoke(
        cloud_group,
        [
            "receipt",
            _WORKFLOW_ID,
            "--output-dir",
            str(out),
            "--onex-home",
            str(home),
        ],
        obj={"transport_factory": factory},
    )

    assert result.exit_code != 0
    # both ids are named: which was asked for, and which came back.
    assert _WORKFLOW_ID in result.stderr, result.stderr
    assert str(_OTHER_WORKFLOW_ID) in result.stderr, result.stderr
    # nothing is written under EITHER id.
    assert not (out / _WORKFLOW_ID).exists()
    assert not (out / str(_OTHER_WORKFLOW_ID)).exists()
    # and the run's content never reaches stdout as though it were this run's.
    assert "A delegation receipt proves what ran." not in result.stdout


def test_receipt_refusal_does_not_fire_on_a_non_canonically_spelled_argument(
    tmp_path: Path,
) -> None:
    """Positive control for the refusal above, on its sharpest false-positive.

    ``uuid.UUID`` accepts a braced upper-case spelling of the SAME workflow.
    A comparison written against the raw argument string rather than the parsed
    id would refuse this correct fetch, which is a worse defect than the one
    being fixed: it breaks a legitimate command. Without this control, a check
    that rejected everything would look identical to a correct one.
    """
    home = _logged_in(tmp_path)
    out = tmp_path / "runs"
    factory, _made = _factory()

    result = CliRunner().invoke(
        cloud_group,
        [
            "receipt",
            "{" + _WORKFLOW_ID.upper() + "}",
            "--output-dir",
            str(out),
            "--onex-home",
            str(home),
        ],
        obj={"transport_factory": factory},
    )

    assert result.exit_code == 0, result.output
    assert (out / _WORKFLOW_ID / "receipt.json").is_file()


# ---------------------------------------------------------------------------
# login / status / logout
# ---------------------------------------------------------------------------


def test_login_reads_the_key_from_stdin_and_never_prints_it(tmp_path: Path) -> None:
    home = tmp_path / "onex-home"

    result = CliRunner().invoke(
        cloud_group,
        [
            "login",
            "--base-url",
            _BASE_URL,
            "--tenant-slug",
            "default",
            "--api-key-stdin",
            "--onex-home",
            str(home),
        ],
        input=_KEY,
    )

    assert result.exit_code == 0, result.output
    assert _KEY not in result.stdout
    assert json.loads((home / "credentials.json").read_text()) == {
        "default-api-key": _KEY
    }


def test_login_has_no_option_that_takes_the_key_as_a_value() -> None:
    """A flag value lands in the process table, the shell history and exec logs."""
    login = cloud_group.commands["login"]
    option_names = {name for param in login.params for name in param.opts}

    assert "--api-key" not in option_names
    assert "--api-key-stdin" in option_names


def test_status_reports_the_endpoint_and_never_the_key(tmp_path: Path) -> None:
    home = _logged_in(tmp_path)

    result = CliRunner().invoke(cloud_group, ["status", "--onex-home", str(home)])

    assert result.exit_code == 0, result.output
    assert _BASE_URL in result.stdout
    assert _KEY not in result.stdout


def test_logout_removes_the_stored_key(tmp_path: Path) -> None:
    home = _logged_in(tmp_path)

    result = CliRunner().invoke(cloud_group, ["logout", "--onex-home", str(home)])

    assert result.exit_code == 0, result.output
    left = json.loads((home / "credentials.json").read_text())
    assert not [name for name in left if not name.startswith("sign-in-")], left


def test_delegate_offers_only_the_gateway_declared_task_types() -> None:
    """A closed choice turns a server-side 400 into a shell completion."""
    delegate = cloud_group.commands["delegate"]
    task_type = next(p for p in delegate.params if "--task-type" in p.opts)

    choices = set(task_type.type.choices)  # type: ignore[attr-defined]
    assert "summarization" in choices
    assert "code_generation" in choices
    assert "chat" not in choices


# ---------------------------------------------------------------------------
# malformed invocation (OMN-17937) — every wrong invocation names its own fault
#
# Two separate properties live here, and they fail for different reasons.
#
# The workflow id is the sharp one. All three models in
# ``omnimarket.cloud.model_cloud_delegation`` type it ``uuid.UUID``; the CLI was
# the only surface that widened it back to ``str``, and that string reached two
# sinks unvalidated — the gateway URL path (f-string interpolated in
# ``TransportCloudDelegation.receipt``) and the local output path
# (``output_dir / workflow_id``, then ``mkdir(parents=True)`` and a write). So
# these assert ORDER and CONTAINMENT, not just an exit code: the refusal has to
# land before credential resolution, before the network, and before any
# directory is created.
#
# The rest are a ratchet over behaviour click already gets right. That is the
# point: nothing asserted it, so a later catch-all subcommand, a widened
# ``Choice`` or a dropped ``IntRange`` would degrade a customer-facing error
# message silently. Gate row 12 / R-DELEG-25.
# ---------------------------------------------------------------------------


def _assert_named_failure(result: Any) -> str:
    """Every operator error exits non-zero, is named, and shows no traceback."""
    assert result.exit_code != 0
    text = result.stderr or result.output
    assert "Error:" in text, text
    assert "Traceback" not in text, text
    # click raises SystemExit for a usage error and ClickException is caught by
    # the runner; any OTHER exception type reaching here is an unhandled crash.
    assert result.exception is None or isinstance(result.exception, SystemExit), (
        result.exception
    )
    return text


def test_receipt_refuses_a_non_uuid_workflow_id_before_resolving_a_credential(
    tmp_path: Path,
) -> None:
    """The id is a URL path segment, so it is validated first — not after auth.

    Proven by the message: an empty ``--onex-home`` would otherwise produce the
    'no credential configured' refusal, and that refusal arriving instead of a
    named argument error is exactly the ordering defect.
    """
    factory, made = _factory()
    output_dir = tmp_path / "runs"

    result = CliRunner().invoke(
        cloud_group,
        [
            "receipt",
            "not-a-uuid",
            "--output-dir",
            str(output_dir),
            "--onex-home",
            str(tmp_path / "empty"),
        ],
        obj={"transport_factory": factory},
    )

    text = _assert_named_failure(result)
    assert "WORKFLOW_ID" in text, text
    assert "UUID" in text, text
    assert "onex cloud login" not in text, text
    assert made == []
    assert not output_dir.exists()


def test_receipt_refuses_a_traversing_workflow_id_and_writes_nothing_outside(
    tmp_path: Path,
) -> None:
    """``output_dir / workflow_id`` is a real traversal sink, so prove containment.

    A credential IS configured and the transport IS faked here, deliberately:
    with the id unvalidated the command runs to completion and writes its
    receipt outside the directory the operator named.
    """
    home = _logged_in(tmp_path)
    factory, _made = _factory()
    output_dir = tmp_path / "sandbox" / "runs"
    escaped = tmp_path / "sandbox" / "escaped"

    result = CliRunner().invoke(
        cloud_group,
        [
            "receipt",
            "../escaped",
            "--output-dir",
            str(output_dir),
            "--onex-home",
            str(home),
        ],
        obj={"transport_factory": factory},
    )

    _assert_named_failure(result)
    assert not escaped.exists(), f"wrote outside --output-dir: {escaped}"


def test_receipt_normalises_a_non_canonical_workflow_id_on_both_sinks(
    tmp_path: Path,
) -> None:
    """A legal but non-canonical spelling must not vary the URL or the path.

    ``uuid.UUID`` accepts braced and upper-case forms; both denote the same
    workflow, so both have to reach the gateway and the disk in the one
    canonical hyphenated lower-case spelling.
    """
    home = _logged_in(tmp_path)
    factory, made = _factory()
    output_dir = tmp_path / "runs"

    result = CliRunner().invoke(
        cloud_group,
        [
            "receipt",
            "{" + _WORKFLOW_ID.upper() + "}",
            "--output-dir",
            str(output_dir),
            "--onex-home",
            str(home),
        ],
        obj={"transport_factory": factory},
    )

    assert result.exit_code == 0, result.output
    assert made[0].receipt_workflow_id == _WORKFLOW_ID
    assert (output_dir / _WORKFLOW_ID / "receipt.json").is_file()


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        pytest.param(
            ["frobnicate"],
            "No such command",
            id="unknown_subcommand",
        ),
        pytest.param(
            ["delegate", "p", "--task-type", "chat"],
            "is not one of",
            id="task_type_outside_the_gateway_taxonomy",
        ),
        pytest.param(
            ["delegate", "p", "--task-type", "summarization", "--max-tokens", "0"],
            "is not in the range",
            id="max_tokens_below_the_declared_floor",
        ),
        pytest.param(
            ["delegate", "p", "--task-type", "summarization", "--max-tokens", "abc"],
            "is not a valid integer range",
            id="max_tokens_not_an_integer",
        ),
        pytest.param(
            ["delegate", "p", "--task-type", "summarization", "--bogus", "1"],
            "No such option",
            id="unknown_option",
        ),
        pytest.param(
            ["delegate"],
            "Missing argument",
            id="required_prompt_omitted",
        ),
    ],
)
def test_a_malformed_invocation_fails_with_a_named_error(
    argv: list[str], expected: str
) -> None:
    """Never a traceback and never a silent success — each fault names itself."""
    result = CliRunner().invoke(cloud_group, argv, obj={})

    text = _assert_named_failure(result)
    assert expected in text, text


_CODE_PROMPT = "Write a Python function to reverse a string"


@pytest.mark.parametrize(
    ("prompt", "choice", "expected", "resolution"),
    [
        pytest.param(_CODE_PROMPT, None, "code_generation", "picked", id="ac39-code"),
        pytest.param(
            "Summarise this changelog for the whole engineering team",
            None,
            "summarization",
            "picked",
            id="ac39-summary",
        ),
        pytest.param(_CODE_PROMPT, "review", "review", "chosen", id="ac40-choice"),
        pytest.param("Hello", None, "document", "fallback", id="ac41-short"),
        pytest.param(
            "Review this diff for security bugs",
            None,
            "document",
            "fallback",
            id="ac41-withheld",
        ),
        pytest.param(_CODE_PROMPT, None, "document", "fallback", id="ac41-nonpublic"),
    ],
)
def test_cloud_autotype_submission(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    prompt: str,
    choice: str | None,
    expected: str,
    resolution: str,
) -> None:
    from omnimarket.cli import cli_cloud

    if prompt == _CODE_PROMPT and resolution == "fallback":
        # The authority picks code_generation, but this cloud does not take it.
        public = cli_cloud._public_task_classes() - {"code_generation"}
        monkeypatch.setattr(cli_cloud, "_public_task_classes", lambda: public)
    factory, made = _factory()
    args = [
        "delegate",
        prompt,
        "--onex-home",
        str(_logged_in(tmp_path)),
        "--output-dir",
        str(tmp_path),
    ]
    if choice:
        args.extend(["--task-type", choice])
    for flags in ([], ["--json"]):
        result = CliRunner().invoke(
            cloud_group, [*args, *flags], obj={"transport_factory": factory}
        )
        assert result.exit_code == 0, result.output
        assert made[-1].submitted == {
            "prompt": prompt,
            "task_type": expected,
            "max_tokens": None,
        }
        if flags:
            receipt = json.loads(result.stdout)
            assert receipt["task_type"] == expected
            assert receipt["task_type_resolution"] == resolution
            saved = json.loads((Path(receipt["run_dir"]) / "run.json").read_text())
            assert saved["task_type_resolution"] == resolution
        elif not choice:
            lines = [
                line
                for line in result.stderr.splitlines()
                if line.startswith("Task type:")
            ]
            if resolution == "picked":
                assert lines == [f"Task type: {expected}, picked from your prompt"]
            else:
                assert lines == ["Task type: document, used as a fallback"]


@pytest.mark.parametrize("resolution", ["chosen", "picked", "fallback"])
def test_cloud_autotype_ac43_local_record(tmp_path: Path, resolution: str) -> None:
    from omnimarket.nodes.node_onex_setup_effect.handlers.cloud_receipt import (
        _write_run_files,
    )

    _write_run_files(
        output_dir=tmp_path,
        workflow_id=_WORKFLOW_ID,
        prompt="Hello",
        task_type="document",
        task_type_resolution=resolution,
        max_tokens=None,
        base_url=_BASE_URL,
        terminal_status="completed",
        receipt=_receipt(),
    )
    run = json.loads((tmp_path / _WORKFLOW_ID / "run.json").read_text())
    assert (run["task_type"], run["task_type_resolution"]) == ("document", resolution)


# ---------------------------------------------------------------------------
# OMN-26620 AC201: what the onex TUI gives with a task, inside the gateway's limit
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("limit", "goes", "said"),
    [
        (None, ("first", "second"), False),  # the gateway does not say
        (100_000, ("first", "second"), False),
        (2_500, ("second",), False),  # the oldest is left out first
        (1_000, (), True),
    ],
)
def test_ac201_the_earlier_tasks_go_along_as_far_as_the_gateway_takes_them(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    limit: int | None,
    goes: tuple[str, ...],
    said: bool,
) -> None:
    """The gateway takes less than onex: such a task was refused, and every later one."""
    earlier = tuple(Exchange(name, f"{name} " * 300) for name in ("first", "second"))
    monkeypatch.setattr(task_context, "given", lambda: TaskContext(earlier=earlier))
    sent = _sent_with_a_limit(tmp_path, limit)
    assert sent.exit_code == 0, sent.output
    prompt = sent.prompt
    assert prompt.endswith("Make it shorter")
    assert tuple(name for name in ("first", "second") if name in prompt) == goes
    assert limit is None or len(prompt) <= limit
    assert (task_context.LEFT_OUT in sent.output) == said
    # The onex TUI has said before how many go along.
    assert (task_context.FEWER in sent.output) == (len(goes) == 1)


@pytest.mark.parametrize(("limit", "stays"), [(2_000, True), (3_000, False)])
def test_ac202_a_file_that_fits_goes_and_the_earlier_tasks_stay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: int, stays: bool
) -> None:
    """The gateway counts letters, and one of these takes three bytes: the file seemed
    too long, went with every earlier task, and the whole was refused. With room for
    both, both go."""
    file = ChosenFile("kahani.txt", "\u0939" * 1_500)
    along = TaskContext((Exchange("first", "word " * 200),), (file,))
    monkeypatch.setattr(task_context, "given", lambda: along)
    sent = _sent_with_a_limit(tmp_path, limit)
    assert sent.exit_code == 0, sent.output
    assert file.text in sent.prompt
    assert ("word" not in sent.prompt) is stays
    assert (task_context.LEFT_OUT in sent.output) is stays


def test_ac201_an_earlier_answer_is_measured_as_the_gateway_measures_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In letters: two answers in Hindi were left out, although both had room."""
    earlier = tuple(Exchange(name, "\u0939" * 600) for name in ("first", "second"))
    monkeypatch.setattr(task_context, "given", lambda: TaskContext(earlier=earlier))
    sent = _sent_with_a_limit(tmp_path, 1_500)
    assert sent.exit_code == 0, sent.output
    assert "first" in sent.prompt
    assert "second" in sent.prompt
    assert task_context.LEFT_OUT not in sent.output


@pytest.mark.parametrize("limit", [None, 2_000])
@pytest.mark.parametrize("mark", ["", "[pasted 40 lines]"], ids=["ac208", "ac207"])
def test_a_text_that_came_with_the_task_goes_to_the_cloud(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mark: str, limit: int | None
) -> None:
    """Piped in or pasted, whole, and before the earlier tasks when room is short."""
    text = "".join(f"line {number} of the log\n" for number in range(40))
    along = TaskContext(
        (Exchange("first", "word " * 300),), texts=(Passage(text, mark),)
    )
    monkeypatch.setattr(task_context, "given", lambda: along)
    sent = _sent_with_a_limit(tmp_path, limit)
    assert sent.exit_code == 0, sent.output
    assert text.strip() in sent.prompt
    assert ("word word" in sent.prompt) is (limit is None)


def test_ac202_a_chosen_file_is_never_left_out_in_silence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It is refused with both sizes, as a task that is too long by itself."""
    along = TaskContext(files=(ChosenFile("long.txt", "x" * 5_000),))
    monkeypatch.setattr(task_context, "given", lambda: along)
    sent = _sent_with_a_limit(tmp_path, 1_000)
    assert sent.exit_code != 0
    assert sent.prompt == ""
    assert f"{TOO_LONG} 1000" in sent.output


class _Sent(NamedTuple):
    exit_code: int
    output: str
    prompt: str


def _sent_with_a_limit(tmp_path: Path, limit: int | None) -> _Sent:
    """`onex cloud delegate`, with a gateway that takes ``limit`` letters."""
    prompts: list[str] = []

    def gateway(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/workflows/contracts":
            text = {"type": "string"} | ({} if limit is None else {"maxLength": limit})
            entry = {
                "workflow_type": "delegation-inference",
                "payload_schema": {"properties": {"prompt": text}},
            }
            return httpx.Response(200, json={"contracts": [entry]})
        prompts.append(json.loads(request.content)["payload"]["prompt"])
        ack = _ack(correlation_id=uuid.uuid4())
        return httpx.Response(202, json=json.loads(ack.model_dump_json()))

    class _Real(TransportCloudDelegation):
        """The real client; only what follows the submission is made up."""

        def __init__(self, **more: Any) -> None:
            web = httpx.Client(transport=httpx.MockTransport(gateway))
            super().__init__(**more, http_client=web)
            self._after = _FakeTransport(**more)

        def poll_until_terminal(self, workflow_id: str, **more: Any) -> Any:
            return self._after.poll_until_terminal(workflow_id, **more)

        def receipt(self, workflow_id: str, **more: Any) -> Any:
            return self._after.receipt(workflow_id, **more)

        def submit(self, **more: Any) -> ModelCloudDelegationAck:
            super().submit(**more)
            return self._after.submit(**more)

    done = CliRunner().invoke(
        cloud_group,
        [
            "delegate",
            "Make it shorter",
            "--task-type",
            "summarization",
            "--output-dir",
            str(tmp_path / "runs"),
            "--onex-home",
            str(_logged_in(tmp_path)),
        ],
        obj={"transport_factory": _Real},
    )
    return _Sent(done.exit_code, done.output, prompts[0] if prompts else "")
