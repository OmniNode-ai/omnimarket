# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which run one ``onex delegate --json`` call was, and whether its receipt is its own.

The delegated test loop calls the CLI as a process. The only record a program
can trust of that call is the receipt envelope ``--json`` prints on stdout (or,
when the arguments were refused, the CLI's own artifacts line on stderr), and the
``receipt.json`` the run wrote under its own id (OMN-27608, the same defect as
OMN-27596 in the code-edit loop).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from pydantic import ValidationError

from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillResponse,
    delegate_skill_succeeded,
)

#: The text of a run or correlation id as the CLI writes it: a lowercase, hyphenated
#: UUID. Anything else is never joined into a path.
_UUID_TEXT = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

#: The path of a run's receipt as the CLI's "delegate artifacts" line prints it.
_ARTIFACTS_RECEIPT = re.compile(r"(?P<root>\S+)/runs/(?P<id>[^/\s]+)/receipt\.json")

_NO_RUN_ID = "the delegate printed no verifiable run id"

#: The ``skill_name`` values of the one envelope ``onex delegate --json`` prints.
#: ``run_receipt_mode`` (omnibase_infra ``cli/receipt_mode.py``) builds the envelope
#: of every run that reached the runtime, success or failure, with
#: ``skill_name=node_name``, and ``node_name`` is ``DELEGATE_NODE_NAME``
#: (``cli_delegate.py``), so a normal run says ``node_delegate_skill_orchestrator``.
#: Only the hard-timeout envelope (``_timeout_receipt`` in ``cli_delegate.py``) says
#: ``delegate``. Matching one of these two is what makes a last stdout line the
#: envelope; a JSON line of any other ``skill_name`` is never one.
_ENVELOPE_SKILL_NAMES = frozenset({"node_delegate_skill_orchestrator", "delegate"})


def _uuid_text(value: object) -> str:
    """``value`` when it is the canonical text of a UUID, else an empty string."""
    return value if isinstance(value, str) and _UUID_TEXT.fullmatch(value) else ""


@dataclass(frozen=True)
class DelegateRun:
    """The run one delegate call was, and why it cannot be trusted when it cannot.

    ``run_id`` is a canonical UUID or empty. ``problem`` is empty only when the id
    was verified and ``receipt`` is the receipt on disk that names that same run.
    ``outcome`` is empty only when the envelope said the run succeeded (status
    ``success`` and exit code 0); otherwise it says what the envelope reported, and
    the run's ``result.txt`` is not an answer: a failed run can leave one.
    """

    run_id: str = ""
    problem: str = ""
    receipt: dict[str, object] = field(default_factory=dict)
    outcome: str = ""


@dataclass(frozen=True)
class _RunIdentity:
    run_id: str = ""
    correlation_id: str = ""
    problem: str = ""
    outcome: str = ""


def delegate_run(stdout: str, stderr: str, state_root: Path) -> DelegateRun:
    """The run a delegate call named, verified against its receipt under ``state_root``.

    The id is read from the outer receipt envelope ``--json`` prints, or from the
    CLI's own artifacts line for this state root, and must be a canonical UUID
    before any path is built from it. The receipt in ``runs/<id>/`` must then name
    the same ``run_id`` (and the same ``correlation_id`` when the envelope gave
    one). Nothing else is read: not a JSON object the model wrote into its answer,
    and never the newest directory under ``runs/``.
    """
    identity = _run_identity(stdout, stderr, state_root)
    if not identity.run_id:
        return DelegateRun(problem=identity.problem)
    path = state_root / "runs" / identity.run_id / "receipt.json"
    receipt, problem = _receipt_identity(path, identity)
    return DelegateRun(
        run_id=identity.run_id,
        problem=problem,
        receipt=receipt,
        outcome=identity.outcome or _saved_outcome(receipt),
    )


def _receipt_envelope(stdout: str) -> dict[str, object] | None:
    """The one typed receipt line ``--json`` prints on stdout, or ``None``.

    Only the last non-blank line is read, and only a JSON object whose
    ``skill_name`` is one of :data:`_ENVELOPE_SKILL_NAMES` counts: a line of another
    shape, or a run id the model wrote into its own answer, is not the envelope.
    """
    for line in reversed(stdout.splitlines()):
        if not line.strip():
            continue
        try:
            payload = json.loads(line)
        except (ValueError, RecursionError):
            return None
        if isinstance(payload, dict):
            name = payload.get("skill_name")
            if isinstance(name, str) and name in _ENVELOPE_SKILL_NAMES:
                return cast("dict[str, object]", payload)
        return None
    return None


def _envelope_outcome(envelope: dict[str, object]) -> str:
    """What the envelope says about how the run ended, or empty when it succeeded.

    The CLI writes ``result.txt`` for a run that failed too (cli_delegate.py
    ``_write_local_run_files`` and ``_write_unattributed_run_files`` write the
    terminal's ``response`` whatever its status), so only a ``success`` status with
    exit code 0 makes that file an answer. A status or exit code the envelope does
    not carry counts as not a success.
    """
    status = envelope.get("status")
    code = envelope.get("exit_code")
    if status == "success" and _zero_exit(code):
        if not _uuid_text(envelope.get("correlation_id")):
            return "success envelope lacks a valid correlation id"
        if envelope.get("skill_name") != "node_delegate_skill_orchestrator":
            return "timeout envelope cannot report success"
        return ""
    return (
        f"its receipt envelope reports status {repr(status)[:40]} "
        f"and exit code {repr(code)[:20]}"
    )


def _run_identity(stdout: str, stderr: str, state_root: Path) -> _RunIdentity:
    envelope = _receipt_envelope(stdout)
    if envelope is not None:
        run_id = _uuid_text(envelope.get("run_id"))
        if not run_id:
            return _RunIdentity(
                problem=f"{_NO_RUN_ID}: its receipt envelope carries a malformed run id"
            )
        given = envelope.get("correlation_id")
        correlation_id = _uuid_text(given)
        if given is not None and not correlation_id:
            return _RunIdentity(
                problem=(
                    f"{_NO_RUN_ID}: its receipt envelope carries a malformed "
                    "correlation id"
                )
            )
        return _RunIdentity(
            run_id=run_id,
            correlation_id=correlation_id,
            outcome=_envelope_outcome(envelope),
        )
    # No envelope (a refusal raised while the arguments were parsed prints only
    # the artifacts line on stderr): take the id only from a line naming this root.
    root = state_root.resolve()
    named = {
        match.group("id")
        for line in stderr.splitlines()
        if line.startswith("delegate artifacts")
        for match in _ARTIFACTS_RECEIPT.finditer(line)
        if Path(match.group("root")).resolve() == root
    }
    if len(named) == 1 and _uuid_text(next(iter(named))):
        return _RunIdentity(run_id=next(iter(named)))
    if named:
        return _RunIdentity(
            problem=f"{_NO_RUN_ID}: its artifacts lines name no single run"
        )
    return _RunIdentity(
        problem=(
            f"{_NO_RUN_ID}: no receipt envelope on stdout and no artifacts "
            "line for this state root on stderr"
        )
    )


def _receipt_identity(
    path: Path, identity: _RunIdentity
) -> tuple[dict[str, object], str]:
    """The receipt at ``path`` and why it does not name this run (empty when it does).

    The receipt is the one record the run wrote under its own id. It must exist, be
    an object, and carry the same ``run_id`` (and the same ``correlation_id`` when
    the envelope gave one): an id that points at another run's receipt is never
    taken for this run, and the receipt is dropped with the refusal.
    """
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError, UnicodeError, RecursionError):
        return {}, f"the delegate receipt {path} is missing or unreadable"
    if not isinstance(raw, dict):
        return {}, f"the delegate receipt {path} is not an object"
    receipt = cast("dict[str, object]", raw)
    named = receipt.get("run_id")
    if named != identity.run_id:
        return {}, (
            f"the delegate receipt {path} names run {str(named)[:80]!r}, "
            f"not the run {identity.run_id} the delegate printed"
        )
    if (
        identity.correlation_id
        and receipt.get("correlation_id") != identity.correlation_id
    ):
        return {}, (
            f"the delegate receipt {path} names correlation "
            f"{str(receipt.get('correlation_id'))[:80]!r}, "
            f"not {identity.correlation_id}"
        )
    if _identity_conflict(receipt):
        return {}, "the saved delegate receipt contains conflicting identifiers"
    return receipt, ""


def _identity_conflict(receipt: dict[str, object]) -> bool:
    """Never charge another run's usage, even for a failed turn."""
    cid = receipt.get("correlation_id")
    if not _uuid_text(cid) or receipt.get("receipt_id", cid) != cid:
        return True
    inner = receipt.get("receipt")
    if not isinstance(inner, dict):
        return False  # Pre-dispatch refusals carry a null envelope.
    if ("run_id" in inner and inner["run_id"] != receipt["run_id"]) or (
        "correlation_id" in inner and inner["correlation_id"] != cid
    ):
        return True
    result = inner.get("result")
    if not isinstance(result, dict):
        return False
    if result.get("correlation_id", cid) != cid:
        return True
    if result.get("wire_correlation_id") not in (None, cid):
        return True
    # Both carriers may be present. Check both event envelopes and their
    # payloads before selecting a terminal for the answer or its usage.
    for carrier in _carriers(result):
        for block in (carrier, carrier.get("payload")):
            if isinstance(block, dict) and block.get("correlation_id", cid) != cid:
                return True
    return False


def _zero_exit(code: object) -> bool:
    return type(code) is int and code == 0


def _saved_outcome(receipt: dict[str, object]) -> str:
    """A matching run can owe tokens even when its saved outcome forbids an answer."""
    if receipt.get("status") != "success":
        return "saved receipt lacks a success status"
    if "exit_code" in receipt and not _zero_exit(receipt["exit_code"]):
        return "saved receipt declares an invalid exit code"
    if any(
        key in receipt and receipt[key] is not True
        for key in ("terminal_recorded", "route_attributed")
    ):
        return "saved receipt records no attributed terminal"
    if (
        receipt.get("backend_pin_honoured") is False
        or receipt.get("model_choice_honoured") is False
    ):
        return "saved receipt declares a routing mismatch"
    inner = receipt.get("receipt")
    if not isinstance(inner, dict) or "run_id" not in inner or _envelope_outcome(inner):
        return "saved receipt lacks a successful delegate envelope"
    result = inner.get("result")
    if not isinstance(result, dict):
        return "saved delegate envelope lacks a terminal"
    if "exit_code" in result and not _zero_exit(result["exit_code"]):
        return "saved workflow declares an invalid exit code"
    if "workflow_result" in result and result["workflow_result"] != "completed":
        return "saved workflow did not complete"
    for carrier in _carriers(result):
        if "exit_code" in carrier and not _zero_exit(carrier["exit_code"]):
            return "saved terminal declares an invalid exit code"
        try:
            terminal = ModelDelegateSkillResponse.model_validate(_terminal(carrier))
        except ValidationError:
            return "invalid saved delegate terminal"
        if not delegate_skill_succeeded(terminal):
            return "saved delegation did not succeed"
    return ""


def delegate_usage(receipt: dict[str, object]) -> tuple[str, int, int]:
    """The model, input tokens and output tokens a verified receipt records.

    ``receipt.json`` keeps the whole envelope under ``receipt``. Where the delegation
    terminal sits in it depends on how the run ended (omnibase_infra
    ``cli_delegate._delegation_result``): ``result`` is the terminal itself when the
    runtime returned a handler result, and otherwise ``result`` is a runtime summary
    carrying the terminal in ``terminal_payload`` (or ``handler_result``), bare for an
    in-process run and inside an event envelope, under ``payload``, for a dispatched
    one. A shape that names none of them counts zero tokens.
    """
    inner = receipt.get("receipt")
    block = inner.get("result") if isinstance(inner, dict) else None
    result = block if isinstance(block, dict) else {}
    # Usage is a single observation even when both carriers repeat it.
    metrics = _terminal(_carriers(result)[0]).get("metrics")
    counts = metrics if isinstance(metrics, dict) else {}
    return (
        str(receipt.get("model", "")),
        _count(counts.get("input_tokens")),
        _count(counts.get("output_tokens")),
    )


def _carriers(result: dict[str, object]) -> tuple[dict[str, object], ...]:
    """Keep both carriers in CLI order so neither can hide a contradiction."""
    return tuple(
        cast("dict[str, object]", carrier)
        for carrier in (result.get("terminal_payload"), result.get("handler_result"))
        if isinstance(carrier, dict)
    ) or (result,)


def _terminal(carrier: dict[str, object]) -> dict[str, object]:
    """Unwrap a dispatched event or keep the in-process terminal."""
    event = carrier.get("payload")
    if "envelope_id" in carrier and isinstance(event, dict):
        return cast("dict[str, object]", event)
    return carrier


def _count(value: object) -> int:
    return value if type(value) is int and value >= 0 else 0


__all__ = ["DelegateRun", "delegate_run", "delegate_usage"]
