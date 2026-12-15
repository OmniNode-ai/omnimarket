# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The run one ``onex delegate --json`` call was, verified against its receipt on disk (OMN-27610).

Two callers read a delegate run's receipt after it ends, the model setup handler and the
delegation ladder benchmark. Both take the run from the one typed envelope the command
prints on stdout and trust a receipt only when it names that same run.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

#: The ``skill_name`` values of the one receipt envelope ``onex delegate --json`` prints.
#: ``run_receipt_mode`` (omnibase_infra ``cli/receipt_mode.py``) stamps every run's
#: envelope with the node it ran, ``skill_name=node_name``, and ``onex delegate`` runs
#: ``DELEGATE_NODE_NAME`` (``cli/cli_delegate.py``), so a run that finished says
#: ``node_delegate_skill_orchestrator``. Only the hard-timeout envelope
#: (``_timeout_receipt`` in ``cli_delegate.py``) says ``delegate``.
ENVELOPE_SKILL_NAMES = frozenset({"node_delegate_skill_orchestrator", "delegate"})

#: The text of a run or correlation id as the CLI writes it: a lowercase, hyphenated
#: UUID. Anything else is never joined into a path.
_UUID_TEXT = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def uuid_text(value: object) -> str:
    """``value`` when it is the canonical text of a UUID, else an empty string."""
    return value if isinstance(value, str) and _UUID_TEXT.fullmatch(value) else ""


def delegate_envelope(stdout: str) -> dict[str, object] | None:
    """The one typed receipt line ``--json`` prints on stdout, or ``None``.

    Only the last non-blank line is read, and only a JSON object whose ``skill_name``
    is one of :data:`ENVELOPE_SKILL_NAMES` counts: a line of another shape, or a run id
    inside the model's own answer, is not the envelope.
    """
    for line in reversed(stdout.splitlines()):
        if not line.strip():
            continue
        try:
            envelope = json.loads(line)
        except (ValueError, RecursionError):
            return None
        if not isinstance(envelope, dict):
            return None
        name = envelope.get("skill_name")
        if isinstance(name, str) and name in ENVELOPE_SKILL_NAMES:
            return envelope
        return None
    return None


@dataclass(frozen=True)
class VerifiedReceipt:
    """The receipt of the run an envelope names, or why there is none."""

    path: Path | None = None
    receipt: dict[str, object] = field(default_factory=dict)
    problem: str = ""


def verified_receipt(envelope: dict[str, object], state_root: Path) -> VerifiedReceipt:
    """The ``receipt.json`` of the run ``envelope`` names, when it names that run.

    The run id must be a canonical UUID before any path is built from it. The receipt
    in ``<state_root>/runs/<run id>/`` must carry the same top-level ``run_id`` (and the
    same ``correlation_id`` when the envelope gave one), as every receipt writer in
    ``cli_delegate.py`` records them. A missing or foreign receipt is a problem, never
    a receipt to read.
    """
    run_id = uuid_text(envelope.get("run_id"))
    if not run_id:
        return VerifiedReceipt(problem="the delegate printed no verifiable run id")
    given = envelope.get("correlation_id")
    correlation_id = uuid_text(given)
    if given is not None and not correlation_id:
        return VerifiedReceipt(
            problem="the delegate printed a malformed correlation id"
        )
    path = state_root / "runs" / run_id / "receipt.json"
    try:
        on_disk = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError, RecursionError):
        return VerifiedReceipt(
            problem="the receipt for the printed run is missing or unreadable"
        )
    if not isinstance(on_disk, dict) or on_disk.get("run_id") != run_id:
        return VerifiedReceipt(
            problem="the receipt on disk names another run than the one printed"
        )
    if correlation_id and on_disk.get("correlation_id") != correlation_id:
        return VerifiedReceipt(
            problem="the receipt on disk names another correlation than the one printed"
        )
    return VerifiedReceipt(path=path, receipt=on_disk)
