# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one writer and the one parser of the Lab proof record (OMN-19998).

The record is omnibase_core's ``ModelDodReceipt``: the ticket-contract receipt the Done gate reads. ``write`` builds
the model from the lane's fields and serializes the model's own dump as a fenced yaml block under a ``Lab: head=`` line;
``check`` loads each such block back with the same model and answers whether one names the head. A record without host,
known_good and known_bad, one that is not PASS, or one that names no full head is refused. A refusal names the writer.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

import yaml
from omnibase_core.enums.ticket.enum_receipt_status import EnumReceiptStatus
from omnibase_core.models.contracts.ticket.model_dod_receipt import ModelDodReceipt
from pydantic import ValidationError

from omnimarket.nodes.node_lab_proof_record_compute.models.model_lab_proof_request import (
    ModelLabProofRequest,
    ModelLabProofResult,
)

REQUIRED_FIELDS: tuple[str, ...] = (
    "ticket_id",
    "host",
    "runner",
    "commit_sha",
    "probe_command",
    "probe_stdout",
    "known_good",
    "known_bad",
    "run_timestamp",
)
WRITER = (
    "python3 -m omnimarket.nodes.node_lab_proof_record_compute write --lane L --ticket OMN-n --head <full sha> "
    "--host H --command C --observed O --known-good G --known-bad B > lab.md, then "
    "onex scm pr-comment <owner/repo#n> --lane L --head-sha <full sha> --bus-lane dev --body-file lab.md"
)
FENCE = "```yaml lab-proof"
_BLOCK = re.compile(
    r"^```yaml lab-proof[ \t]*\r?\n(.*?)^```[ \t]*$", re.DOTALL | re.MULTILINE
)
_FULL_SHA = re.compile(r"^[0-9a-f]{40}$")
_VERIFIER = "record-writer"


def _lab_receipt(data: dict[str, object]) -> ModelDodReceipt:
    """The model, validated, and then held to the Lab proof's own requirements."""
    receipt = ModelDodReceipt.model_validate(data)
    missing = [n for n in REQUIRED_FIELDS if getattr(receipt, n, None) in (None, "")]
    if missing:
        raise ValueError(f"missing {', '.join(missing)}")
    if receipt.status is not EnumReceiptStatus.PASS:
        raise ValueError(f"status is {receipt.status.value}, not PASS")
    if not _FULL_SHA.match(receipt.commit_sha):
        raise ValueError("commit_sha is not a full 40 hex head")
    return receipt


def render(receipt: ModelDodReceipt) -> str:
    """The one serialization: a title line naming the head, then the model's own dump as a fenced yaml block."""
    dump = receipt.model_dump(mode="json", exclude_none=True, exclude_defaults=True)
    body = yaml.safe_dump(
        dump, sort_keys=True, default_flow_style=False, allow_unicode=True, width=10**6
    )
    return f"Lab: head={receipt.commit_sha}\n\n{FENCE}\n{body}```\n"


def parse_records(text: str) -> tuple[list[ModelDodReceipt], list[str]]:
    """Every Lab proof record the text holds, and why each block that is not one was refused."""
    records: list[ModelDodReceipt] = []
    refused: list[str] = []
    for n, match in enumerate(_BLOCK.finditer(str(text)), start=1):
        try:
            data = yaml.safe_load(match.group(1))
            if not isinstance(data, dict):
                raise ValueError("not a mapping")
            records.append(_lab_receipt(data))
        except ValidationError as exc:
            names = sorted({".".join(map(str, e["loc"])) or "?" for e in exc.errors()})
            refused.append(f"lab-proof block {n} is invalid: {', '.join(names)}")
        except (yaml.YAMLError, ValueError, TypeError) as exc:
            refused.append(f"lab-proof block {n} is refused: {exc}")
    return records, refused


def lab_verdict(texts: Iterable[str], head: str) -> tuple[bool, list[str]]:
    """(True, []) when a record in the texts names ``head`` (a full sha, or a 7+ char prefix of the record's); else (False, heads named)."""
    named = [r.commit_sha for text in texts for r in parse_records(text)[0]]
    ok = any(
        sha == head or (7 <= len(head) < 40 and sha.startswith(head)) for sha in named
    )
    return ok, [] if ok else list(dict.fromkeys(named))


def refusal(head: str, named: list[str]) -> str:
    seen = (
        f"; the records name {', '.join(c[:12] for c in named)}"
        if named
        else "; it holds no Lab proof record"
    )
    return (
        f"no Lab proof record names head {head[:12]}{seen}. A Lab proof is written by one command, never by hand; "
        f"run it and post the record as a PR comment: {WRITER}"
    )


class HandlerLabProofRecord:
    """The writer (``write``) and the parser (``check``) of the Lab proof record."""

    def handle(self, request: ModelLabProofRequest) -> ModelLabProofResult:
        if request.operation == "write":
            missing = [n for n in REQUIRED_FIELDS if not request.fields.get(n)]
            if missing:
                return ModelLabProofResult(
                    code=65,
                    stderr=f"refused: the Lab proof record lacks {', '.join(missing)}\n",
                )
            try:
                receipt = _lab_receipt(
                    {
                        "schema_version": "1.0.0",
                        "evidence_item_id": "dod-lab-proof",
                        "check_type": "command",
                        "check_value": request.fields["probe_command"],
                        "status": "PASS",
                        "verifier": _VERIFIER,
                        **request.fields,
                    }
                )
            except (ValidationError, ValueError) as exc:
                what = (
                    ", ".join(
                        sorted({".".join(map(str, e["loc"])) for e in exc.errors()})
                    )
                    if isinstance(exc, ValidationError)
                    else str(exc)
                )
                return ModelLabProofResult(
                    code=65,
                    stderr=f"refused: the Lab proof record has an invalid field: {what}\n",
                )
            return ModelLabProofResult(code=0, stdout=render(receipt))
        ok, named = lab_verdict([request.text], request.head)
        if ok:
            return ModelLabProofResult(
                code=0, stdout=f"OK Lab proof names {request.head}\n"
            )
        _, refused = parse_records(request.text)
        return ModelLabProofResult(
            code=65,
            stderr="".join(r + "\n" for r in refused)
            + refusal(request.head, named)
            + "\n",
        )
