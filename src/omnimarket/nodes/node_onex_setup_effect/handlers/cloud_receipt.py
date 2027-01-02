# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Cloud receipt checks, run files and gateway messages."""

from __future__ import annotations

import contextlib
import json
import uuid
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

import click
from omnibase_core.enums.enum_core_error_code import EnumCoreErrorCode
from omnibase_core.errors.model_onex_error import ModelOnexError

from omnimarket.cloud.model_cloud_delegation import (
    ModelCloudDelegationAck,
    ModelCloudDelegationReceipt,
    ModelCloudDelegationStatus,
)
from omnimarket.cloud.transport_cloud_delegation import (
    CLOUD_DELEGATION_WORKFLOW_TYPE,
)
from omnimarket.nodes.node_delegation_orchestrator.container.container_customer_model_list import (
    CUSTOMER_MODEL_LIST,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.environment_choice import (
    FLAG_OFF_PROD,
    badge_for,
)
from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_environments import (
    load_sign_in_environments,
)


def _fail(message: str) -> click.ClickException:
    """Build the one exception shape this module raises for operator errors."""
    return click.ClickException(message)


def _assert_binds_to_submission(
    document: ModelCloudDelegationReceipt | ModelCloudDelegationStatus,
    *,
    kind: str,
    ack: ModelCloudDelegationAck,
) -> None:
    """Refuse a gateway answer that is not about the submission just made.

    The run directory is named from the ack; every field written into it comes
    from the response. Nothing else compares the two, so without this an answer
    about another workflow is saved under this run's id and its
    ``terminal_model_used`` is printed as the route that answered this prompt —
    a relabelled stale answer, indistinguishable on disk from a real one.

    Equality is the correct assertion against a correct server, not a guess:
    the gateway mints one ``correlation_id`` per submission
    (``routers/workflows.py`` — ``submission.correlation_id or uuid.uuid4()``),
    writes it on the ``gateway_workflows`` row, returns it on the 202, and the
    receipt renderer reads both ids back off that same row. An inequality is
    therefore always a defect somewhere, never a legitimate shape.

    Raised BEFORE anything is written. A mislabelled receipt on disk outlives
    the session that could have explained it, and reads later as evidence.
    """
    if (
        document.workflow_id == ack.workflow_id
        and document.correlation_id == ack.correlation_id
    ):
        return
    raise _fail(
        f"the gateway answered with a {kind} for a different submission. "
        f"Submitted workflow {ack.workflow_id} (correlation "
        f"{ack.correlation_id}); the {kind} names workflow "
        f"{document.workflow_id} (correlation {document.correlation_id}). "
        "Nothing was written — a receipt filed under another run's id is not "
        "evidence about this one. Re-run the delegation, or fetch that other "
        f"workflow deliberately with 'onex cloud receipt {document.workflow_id}'."
    )


def _assert_receipt_is_for(
    receipt: ModelCloudDelegationReceipt, *, requested: uuid.UUID
) -> None:
    """Refuse a fetched receipt that is not about the workflow that was asked for.

    The same rule as ``_assert_binds_to_submission``, for the path that has no
    ack to bind to. ``cloud receipt`` is handed one id on the command line and
    nothing else, so that id IS the submission here: the run directory is named
    from it while every field written inside comes from the response. Without
    this comparison a gateway answering about another workflow is filed under
    the requested id, and its ``terminal_model_used`` is printed as the route
    that ran this workflow — a relabelled answer, indistinguishable on disk
    from a real one once the session that could explain it is gone.

    Only ``workflow_id`` is compared, and that is not an omission. A bare fetch
    carries no correlation id of its own to compare against; the one on the
    body is the correct one for the workflow it names, so asserting it would
    refuse every legitimate fetch. ``requested`` is the PARSED ``uuid.UUID``,
    not the argument string, so a braced or upper-case spelling of the same
    workflow compares equal rather than being refused.

    Raised BEFORE the run directory is created and before anything is written.
    """
    if receipt.workflow_id == requested:
        return
    raise _fail(
        f"the gateway returned a receipt for a different workflow. Asked for "
        f"{requested}; the receipt names {receipt.workflow_id}. Nothing was "
        "written — a receipt filed under another run's id is not evidence "
        "about this one. Fetch that workflow deliberately with 'onex cloud "
        f"receipt {receipt.workflow_id}'."
    )


def _failure_attribution_lines(
    receipt: ModelCloudDelegationReceipt,
) -> tuple[str, ...]:
    """The gateway's typed explanation of a failed run, as printable lines.

    OMN-17372. A keyless customer's delegation is refused by name, with a
    stable code, before any provider is contacted; a provider outage is a
    different situation with a different correct response. Until the gateway
    carried the attribution both rendered here as the same two words, so this
    prints whichever of the four fields the gateway actually supplied and
    invents nothing for the ones it did not. ``code`` leads because it is the
    field a script routes on.
    """
    labelled = (
        ("code", receipt.terminal_failure_code),
        ("class", receipt.terminal_failure_class),
        ("reason", receipt.terminal_failure_reason),
        ("do", receipt.terminal_remediation),
    )
    return tuple(
        f"{label:>8}: {value}" for label, value in labelled if value is not None
    )


def _rule_evaluation_lines(
    receipt: ModelCloudDelegationReceipt,
) -> tuple[str, ...]:
    """The per-rule quality record, as printable lines (OMN-18295).

    Printed on EVERY terminal run, not only a failed one. That is the point of
    the record: ``deciding_rules=`` inside the failure reason names the
    blocking rules that rejected a run and is absent on a run that completed,
    so before this a customer whose delegation passed could not see which
    rules had been applied to it at all, and one whose delegation failed could
    not see which rules had passed.

    Each line names the rule, its own verdict, the authority it held, and the
    threshold it applied where it declares one -- the 250-word limit that
    rejected delegation ca144d1a-ea03-475f-bc81-650ccfa0495e was a literal
    inside the gate and appeared on no receipt. A failed rule prints its
    detail; a passed one has none to print and says nothing extra, rather than
    being padded to look symmetrical.
    """
    lines: tuple[str, ...] = ()
    for evaluation in receipt.rule_evaluations:
        bound = (
            f" (>{evaluation.threshold} {evaluation.threshold_unit or 'units'})"
            if evaluation.threshold is not None
            else ""
        )
        lines += CUSTOMER_MODEL_LIST.in_plain_words(
            evaluation, receipt.terminal_model_used
        ) or (
            f"{evaluation.rule:>24}: {'pass' if evaluation.passed else 'FAIL'} "
            f"[{evaluation.enforcement}]{bound}"
            f"{f' -- {evaluation.detail}' if evaluation.detail else ''}",
        )
    return lines


def _same_gateway(url: str) -> str:
    """The host a gateway address reaches, for comparing gateways (never for sending).

    OMN-27629 (re-review of 77c566ef): a saved key belongs to a host, so every
    address that reaches that host is the same gateway, whatever its scheme, port,
    path, user part, case, trailing dot or dot character (``http://API.omninode.ai.:8443/x`` is
    ``api.omninode.ai``). Comparing anything less would let the key travel to
    another environment, or in plain text over ``http``.
    """
    text = url.strip()
    if "://" not in text:  # already a bare host, as this function returns
        text = f"//{text}"
    host = urlsplit(text).hostname or ""
    # The HTTP client turns an international host name into its ASCII form, and
    # reads the ideographic and full-width dots (U+3002, U+FF0E, U+FF61) as dots,
    # so ``api\u3002omninode\u3002ai`` reaches api.omninode.ai: compare that form.
    with contextlib.suppress(UnicodeError):  # not a name the client can reach
        host = host.encode("idna").decode("ascii")
    return host.rstrip(".").lower()


class _Environment(Protocol):
    """What these lines read from a sign-in environment: its name, its gateway,
    where its cloud keys are made and its dashboard.

    Typed structurally so this node does not import the sign-in node's model.
    """

    @property
    def name(self) -> str: ...

    @property
    def gateway(self) -> str: ...

    @property
    def key_page(self) -> str: ...

    @property
    def dashboard(self) -> str: ...


def _where(environment: _Environment) -> str:
    """How a line names the environment: DEV or STAGING, or OmniNode on prod."""
    return badge_for(environment.name) or "OmniNode"


def _onex(environment: _Environment) -> str:
    """How a command for this environment starts: ``onex``, or ``onex --dev`` off prod."""
    return f"onex{FLAG_OFF_PROD.get(environment.name, '')}"


def _sign_in_command(environment: _Environment) -> str:
    return f"{_onex(environment)} login"


def _sign_in_first(environment: _Environment, onex_home: Path) -> str:
    """The refusal for a saved key with no account sign-in; names what a key sign-in does not cover (OMN-27813)."""
    from omnimarket.nodes.node_onex_sign_in_effect.handlers.api_key_sign_in import (
        KEY_NOT_CLOUD,
        api_key_sign_in_present,
    )

    line = f"Cloud work needs you to sign in to {_where(environment)} first: run {_sign_in_command(environment)}."
    return f"{line} {KEY_NOT_CLOUD}" if api_key_sign_in_present(onex_home) else line


def _account_still_needed(environment: _Environment) -> str:
    """Said at `onex cloud login`, when the saved key alone cannot run cloud work (OMN-27813)."""
    return (
        f"Not ready for cloud work yet: {_onex(environment)} cloud delegate also needs your "
        f"{_where(environment)} account sign-in. Run: {_sign_in_command(environment)}"
    )


def _login_command(environment: _Environment) -> str:
    return f"{_onex(environment)} cloud login --api-key-stdin"


def _refusal_line(exc: ModelOnexError, environment: _Environment | None) -> str:
    """The line for a failed cloud call. A key the gateway refuses is one plain
    sentence naming the environment and the fix, never the gateway's error code or
    its own text; anything else keeps its message."""
    if exc.error_code != EnumCoreErrorCode.AUTHENTICATION_ERROR or environment is None:
        return str(exc)
    return (
        f"{_where(environment)} did not accept your cloud key: run "
        f"{_login_command(environment)} and paste a new one from {environment.key_page}."
    )


def _needs_a_key(environment: _Environment) -> str:
    """The one sentence for a computer with no cloud key: the command (the key is
    read with no echo, never typed on the command line) and where the key comes from."""
    return (
        f"{_where(environment)} needs a cloud key: run {_login_command(environment)} "
        f"and paste one from {environment.key_page}."
    )


def _named_by_gateway(gateway: str) -> _Environment | None:
    """The environment whose gateway this is, or None for a self-hosted one."""
    try:
        _, environments = load_sign_in_environments()
    except Exception:  # an unreadable file names no environment
        return None
    for environment in environments.values():
        if _same_gateway(environment.gateway) == _same_gateway(gateway):
            return environment
    return None


def _another_environments_key(stored: str, target: _Environment) -> str:
    """The one sentence for a saved key that belongs to another gateway than ``target``'s."""
    owner = _named_by_gateway(stored)
    belongs = _where(owner) if owner is not None else "another gateway"
    return (
        f"Your saved cloud key is for {belongs}, not {_where(target)}: run "
        f"{_login_command(target)} and paste a key for {_where(target)} from {target.key_page}."
    )


def _write_receipt_files(
    run_dir: Path, receipt: ModelCloudDelegationReceipt
) -> dict[str, Path]:
    """Write ``result.txt`` (only when there is content) and ``receipt.json``.

    Shared by ``onex cloud delegate`` and ``onex cloud receipt`` (OMN-26622), so the
    two commands write one run the same way.
    """
    run_dir.mkdir(parents=True, exist_ok=True)
    written: dict[str, Path] = {}
    if receipt.result_content is not None:
        result_path = run_dir / "result.txt"
        result_path.write_text(receipt.result_content, encoding="utf-8")
        written["result"] = result_path
    receipt_path = run_dir / "receipt.json"
    receipt_path.write_text(
        json.dumps(receipt.model_dump(mode="json"), indent=2, sort_keys=True),
        encoding="utf-8",
    )
    written["receipt"] = receipt_path
    return written


def _write_run_files(
    *,
    output_dir: Path,
    workflow_id: str,
    prompt: str,
    task_type: str,
    task_type_resolution: str,
    max_tokens: int | None,
    base_url: str,
    terminal_status: str,
    receipt: ModelCloudDelegationReceipt,
) -> dict[str, Path]:
    """Persist the run to disk and return what was written.

    Three files, split by what each is for:

    * ``result.txt`` — the generated output, verbatim, so it can be piped,
      diffed and edited like any other file. Written ONLY when there is
      content; an empty file would misrepresent a contentless run as an empty
      answer.
    * ``receipt.json`` — the server's receipt, unmodified, hashes included.
    * ``run.json`` — what was asked and where, so the receipt can be tied back
      to its request months later without the shell history.
    """
    run_dir = output_dir / workflow_id
    written = _write_receipt_files(run_dir, receipt)

    run_path = run_dir / "run.json"
    run_path.write_text(
        json.dumps(
            {
                "workflow_id": workflow_id,
                "workflow_type": CLOUD_DELEGATION_WORKFLOW_TYPE,
                "base_url": base_url,
                "prompt": prompt,
                "task_type": task_type,
                "task_type_resolution": task_type_resolution,
                "max_tokens": max_tokens,
                "terminal_status": terminal_status,
                "model_used": receipt.terminal_model_used,
                "total_tokens": receipt.terminal_total_tokens,
                "latency_ms": receipt.terminal_latency_ms,
                "projection_row_hash": receipt.projection_row_hash,
                "terminal_event_hash": receipt.terminal_event_hash,
                # OMN-17372: why a failed run failed, in the file that ties a
                # receipt back to its request. None on a success, and None on a
                # failure whose gateway carried no attribution.
                "failure_code": receipt.terminal_failure_code,
                "failure_class": receipt.terminal_failure_class,
                "failure_reason": receipt.terminal_failure_reason,
                "remediation": receipt.terminal_remediation,
                # OMN-18295: the per-rule quality record, in the file that
                # ties a receipt back to its request. An empty list means the
                # gateway carried none -- no quality gate ran, or it predates
                # the field -- which is a different fact from a rule failing.
                "rule_evaluations": [
                    evaluation.model_dump(mode="json")
                    for evaluation in receipt.rule_evaluations
                ],
            },
            indent=2,
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    written["run"] = run_path

    return written
