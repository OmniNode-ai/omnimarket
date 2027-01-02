"""Delegate receipt reading for a delegated code edit run.

Two checks live here, both on what one ``onex delegate`` call left behind: which
run it was and whether its receipt on disk is that run's own (OMN-27596), and
whether the backend and host that served it are the pinned ones.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from omnimarket.nodes.node_delegated_code_edit_orchestrator.models.model_delegated_code_edit import (
    ModelDelegatePin,
)

#: The text of a run or correlation id as the CLI writes it: a lowercase, hyphenated
#: UUID. Anything else is never joined into a path.
_UUID_TEXT = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

#: The path of a run's receipt as the CLI's "delegate artifacts" line prints it.
_ARTIFACTS_RECEIPT = re.compile(r"(?P<root>\S+)/runs/(?P<id>[^/\s]+)/receipt\.json")

_NO_RUN_ID = "the delegate printed no verifiable run id"

#: The ``skill_name`` values of the one receipt envelope ``onex delegate --json`` prints.
#: ``run_receipt_mode`` (omnibase_infra ``cli/receipt_mode.py``) stamps every run's
#: envelope with the node it ran, ``skill_name=node_name``, and ``onex delegate`` runs
#: ``DELEGATE_NODE_NAME`` (``cli/cli_delegate.py``), so a run that finished says
#: ``node_delegate_skill_orchestrator``. Only the hard-timeout envelope
#: (``_timeout_receipt`` in ``cli_delegate.py``) says ``delegate``.
_ENVELOPE_SKILL_NAMES = frozenset({"node_delegate_skill_orchestrator", "delegate"})


def _uuid_text(value: object) -> str:
    """``value`` when it is the canonical text of a UUID, else an empty string."""
    return value if isinstance(value, str) and _UUID_TEXT.fullmatch(value) else ""


@dataclass(frozen=True)
class DelegateRun:
    """The run one delegate call was, and why it cannot be trusted when it cannot.

    ``run_id`` is a canonical UUID or empty. ``problem`` is empty only when the
    id was verified and the receipt under it names that same run.
    """

    run_id: str = ""
    problem: str = ""
    correlation_id: str = ""
    #: The one reading of the run's receipt; every later check judges this text (OMN-28661).
    receipt_text: str = ""


@dataclass(frozen=True)
class _RunIdentity:
    run_id: str = ""
    correlation_id: str = ""
    problem: str = ""


def delegate_run(
    stdout: str, stderr: str, state_root: Path, read: Callable[[Path], str]
) -> DelegateRun:
    """The run a delegate call named, verified against its receipt under ``state_root``.

    The id is read from the outer receipt envelope ``--json`` prints, or from the
    CLI's own artifacts line for this state root, and must be a canonical UUID
    before any path is built from it. The receipt in ``runs/<id>/`` must then
    name the same ``run_id`` (and the same ``correlation_id`` when the envelope
    gave one). Nothing else is read: not a JSON object the model wrote into its
    answer, and never the newest directory under ``runs/``.
    """
    identity = _run_identity(stdout, stderr, state_root)
    if not identity.run_id:
        return DelegateRun(problem=identity.problem)
    path = state_root / "runs" / identity.run_id / "receipt.json"
    snapshot = read(path)
    problem = _receipt_identity_problem(
        path, snapshot, identity.run_id, identity.correlation_id
    )
    return DelegateRun(identity.run_id, problem, identity.correlation_id, snapshot)


def _receipt_envelope(stdout: str) -> dict[str, object] | None:
    """The one typed receipt line ``--json`` prints on stdout, or ``None``.

    Only the last non-blank line is read, and only a JSON object whose ``skill_name``
    is one of :data:`_ENVELOPE_SKILL_NAMES` counts: a line of another shape, or a
    run id the model wrote into its own answer, is not the envelope.
    """
    for line in reversed(stdout.splitlines()):
        if not line.strip():
            continue
        try:
            payload = json.loads(line)
        except (ValueError, RecursionError):
            return None
        if not isinstance(payload, dict):
            return None
        name = payload.get("skill_name")
        if isinstance(name, str) and name in _ENVELOPE_SKILL_NAMES:
            return cast("dict[str, object]", payload)
        return None
    return None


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
        return _RunIdentity(run_id=run_id, correlation_id=correlation_id)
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


def _receipt_identity_problem(
    path: Path, snapshot: str, run_id: str, correlation_id: str
) -> str:
    """Why the receipt on disk does not name this run, or an empty string.

    The receipt is the one record the run wrote under its own id. It must exist,
    be an object, and carry the same ``run_id`` (and the same ``correlation_id``
    when the envelope gave one): an id that points at another run's receipt is
    never taken for this run.
    """
    try:
        raw = json.loads(snapshot)
    except (ValueError, RecursionError):
        return f"the delegate receipt {path} is missing or unreadable"
    if not isinstance(raw, dict):
        return f"the delegate receipt {path} is not an object"
    named = raw.get("run_id")
    if named != run_id:
        return (
            f"the delegate receipt {path} names run {str(named)[:80]!r}, "
            f"not the run {run_id} the delegate printed"
        )
    if correlation_id and raw.get("correlation_id") != correlation_id:
        return (
            f"the delegate receipt {path} names correlation "
            f"{str(raw.get('correlation_id'))[:80]!r}, not {correlation_id}"
        )
    return ""


def pin_violation(receipt_path: Path, pin: ModelDelegatePin, snapshot: str) -> str:
    """Why a finished turn was not served by ``pin``'s backend and host, or "".

    Judges ``snapshot``, the one reading of the delegate receipt: the run's resolved backend, its own pin
    verdict, and the backend and host of every attempt. A turn whose receipt
    cannot be read, or names no backend, is unverifiable and counts as a
    violation, because the pin is only worth what the receipt can prove.
    """
    try:
        raw = json.loads(snapshot)
    except (ValueError, RecursionError):
        return f"the delegate receipt {receipt_path} is unreadable"
    if not isinstance(raw, dict):
        return f"the delegate receipt {receipt_path} is not an object"
    receipt = cast("dict[str, object]", raw)
    problems: list[str] = []
    if receipt.get("backend_pin_honoured") is False:
        problems.append("the delegate reported its backend pin not honoured")
    backend_id = receipt.get("backend_id")
    if not backend_id and _served_then_vetoed(receipt, pin):
        # A pinned run whose answer a gate refused names no backend of its own
        # (no accepted attempt authored it), yet every attempt names the pinned
        # backend: the pin was served and the model's reply was the failure.
        pass
    elif not backend_id:
        problems.append("the receipt names no backend")
    elif backend_id != pin.backend_id:
        problems.append(f"backend {backend_id!r}")
    for attempt in _attempts(receipt):
        attempt_backend = attempt.get("backend_id")
        attempt_host = attempt.get("host")
        if attempt_backend and attempt_backend != pin.backend_id:
            problems.append(f"an attempt on backend {attempt_backend!r}")
        # A harness pin names no host: a harness runs on whichever host signed it in.
        if pin.host and attempt_host and attempt_host != pin.host:
            problems.append(f"an attempt on host {attempt_host}")
    return "; ".join(dict.fromkeys(problems))


def _served_then_vetoed(receipt: dict[str, object], pin: ModelDelegatePin) -> bool:
    """True when the pinned backend answered and a quality gate refused the answer."""
    if receipt.get("terminal_failure_reason") != "quality_veto":
        return False
    attempts = _attempts(receipt) or _receipt_attempts(receipt)
    return bool(attempts) and all(
        attempt.get("backend_id") == pin.backend_id for attempt in attempts
    )


def _receipt_attempts(receipt: dict[str, object]) -> list[dict[str, object]]:
    attempts = receipt.get("attempts")
    return (
        [a for a in attempts if isinstance(a, dict)]
        if isinstance(attempts, list)
        else []
    )


def delegate_terminal(result: dict[str, object]) -> dict[str, object]:
    """The delegation terminal a receipt's ``result`` carries, wherever it was put.

    ``run_receipt_mode`` puts the terminal in one of three places (omnibase_infra
    ``cli/cli_delegate.py`` ``_delegation_result``): under the ``payload`` of the event
    envelope in ``result.terminal_payload`` for a dispatched run, bare in
    ``result.terminal_payload`` or ``result.handler_result`` for an in-process run, or
    as ``result`` itself when the run produced a typed delegate result.
    """
    carried = result.get("terminal_payload")
    enveloped = carried.get("payload") if isinstance(carried, dict) else None
    for holder in (enveloped, carried, result.get("handler_result")):
        if isinstance(holder, dict) and holder:
            return cast("dict[str, object]", holder)
    return result


def _attempts(receipt: dict[str, object]) -> list[dict[str, object]]:
    inner = receipt.get("receipt")
    result = inner.get("result") if isinstance(inner, dict) else None
    return (
        _receipt_attempts(delegate_terminal(result)) if isinstance(result, dict) else []
    )
