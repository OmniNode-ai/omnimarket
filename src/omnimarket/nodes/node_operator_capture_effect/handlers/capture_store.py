# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The local capture store of node_operator_capture_effect (OMN-20905).

The serve process takes each operator prompt from the bus into this store before anything else
happens, so a model or ledger outage loses nothing: the prompt waits in the inbox until its rows
are appended. Standard library only.

Layout under the store directory (``ONEX_OPERATOR_CAPTURE_DIR``, else
``~/.local/state/omni/operator-capture``):

* ``inbox/<stamp>-<pid>-<rand>.json``: one operator prompt as the bus delivered it, written
  atomically before anything else happens, so a crash later loses nothing;
* ``sessions/<session>.digests``: one digest per line of every prompt taken in for a session,
  so a redelivered record is taken in once;
* ``replies/<session>.json``: the session's last few assistant replies with the time each was
  taken in, so a prompt is joined to the reply it answered (OMN-19513);
* ``captures.jsonl``: a projection derived from ledger rows (raw and classified), never a source;
* ``dead-letter/``: inbox records whose append failed ``dead_letter_after_attempts`` times;
* ``machine.jsonl``: machine injections taken out of the inbox;
* ``pushed.json``: which overdue asks were pushed on which day;
* ``lock``: the fcntl lock one worker holds while it processes the inbox.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
import tempfile
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from omnimarket.handlers.operator_capture_raw_rows import (
    STAMP_FORMAT,
    build_raw_rows,
    read_captures,
)
from omnimarket.models.operator_capture import (
    ModelCaptureProcessRequest,
    ModelCapturesReadRequest,
    ModelRawRowsRequest,
    ModelUtterance,
    ModelUtteranceClassification,
)
from omnimarket.nodes.node_operator_capture_effect.handlers.capture_ports import (
    LedgerAppender,
)

STORE_ENV = "ONEX_OPERATOR_CAPTURE_DIR"
_SAFE = re.compile(r"[^A-Za-z0-9_.-]")


def store_dir(env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    configured = env.get(STORE_ENV, "").strip()
    if configured:
        return Path(configured).expanduser()
    return Path.home() / ".local" / "state" / "omni" / "operator-capture"


def text_digest(session_id: str, text: str, prompt_id: str | None = None) -> str:
    """Whitespace-insensitive digest of one message within one session.

    A prompt id names one typed prompt, so two prompts with the same words (the operator says
    "Yes, to your recommendations" twice) digest apart, while a redelivery of one prompt does not.
    """
    normalized = " ".join(text.split())
    keyed = (
        f"{session_id}\0{prompt_id}\0{normalized}"
        if prompt_id
        else f"{session_id}\0{normalized}"
    )
    return hashlib.sha256(keyed.encode()).hexdigest()[:24]


def _ensure(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def _atomic_write(path: Path, text: str) -> None:
    _ensure(path.parent)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _append_line(path: Path, line: str) -> None:
    _ensure(path.parent)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, (line.rstrip("\n") + "\n").encode())
    finally:
        os.close(fd)


def session_digests(root: Path, session_id: str) -> frozenset[str]:
    path = root / "sessions" / f"{_SAFE.sub('_', session_id)}.digests"
    try:
        return frozenset(
            line.strip() for line in path.read_text().splitlines() if line.strip()
        )
    except OSError:
        return frozenset()


def ingest(
    root: Path,
    *,
    session_id: str,
    text: str,
    source: str,
    received_at: datetime,
    origin_event: str,
    transcript_path: str | None = None,
    prompt_id: str | None = None,
) -> Path | None:
    """Write one prompt to the inbox and record its digest; None when already taken in."""
    digest = text_digest(session_id, text, prompt_id)
    if digest in session_digests(root, session_id):
        return None
    stamp = received_at.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    record = {
        "session_id": session_id,
        "text": text,
        "source": source,
        "received_at": received_at.astimezone(UTC).isoformat(),
        "origin_event": origin_event,
        "transcript_path": transcript_path,
        "digest": digest,
        "prompt_id": prompt_id,
    }
    # Same-second prompts sort by prompt id, the order the projection derived from ledger rows uses.
    tiebreak = _SAFE.sub("_", prompt_id or digest)
    path = (
        root / "inbox" / f"{stamp}-{tiebreak}-{os.getpid()}-{secrets.token_hex(3)}.json"
    )
    _atomic_write(path, json.dumps(record, ensure_ascii=False))
    _append_line(root / "sessions" / f"{_SAFE.sub('_', session_id)}.digests", digest)
    return path


REPLIES_KEPT = 8


def _replies_path(root: Path, session_id: str) -> Path:
    return root / "replies" / f"{_SAFE.sub('_', session_id)}.json"


def _read_replies(root: Path, session_id: str) -> list[dict[str, str]]:
    try:
        loaded: object = json.loads(_replies_path(root, session_id).read_text())
    except (OSError, ValueError):
        return []
    if not isinstance(loaded, list):
        return []
    return [
        {"at": str(r["at"]), "text": str(r["text"])}
        for r in loaded
        if isinstance(r, dict) and "at" in r and "text" in r
    ]


def remember_reply(root: Path, *, session_id: str, text: str, at: datetime) -> None:
    """Keep one assistant reply of the session, the last ``REPLIES_KEPT`` only."""
    replies = _read_replies(root, session_id)
    replies.append({"at": at.astimezone(UTC).isoformat(), "text": text})
    replies.sort(key=lambda r: r["at"])
    _atomic_write(
        _replies_path(root, session_id),
        json.dumps(replies[-REPLIES_KEPT:], ensure_ascii=False),
    )


def reply_before(root: Path, *, session_id: str, at: datetime) -> str | None:
    """The session's latest assistant reply taken in before ``at``: the one a prompt answered."""
    when = at.astimezone(UTC).isoformat()
    earlier = [r for r in _read_replies(root, session_id) if r["at"] < when]
    return earlier[-1]["text"] if earlier else None


def pending(root: Path) -> list[Path]:
    inbox = root / "inbox"
    if not inbox.is_dir():
        return []
    return sorted(p for p in inbox.glob("*.json") if not p.name.startswith("."))


def read_pending(path: Path) -> dict[str, Any]:
    loaded: object = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise ValueError(f"{path.name} is not a JSON object")
    return loaded


def rewrite_pending(path: Path, record: Mapping[str, Any]) -> None:
    _atomic_write(path, json.dumps(dict(record), ensure_ascii=False, default=str))


def record_machine(root: Path, record: Mapping[str, Any]) -> None:
    """A machine injection, kept apart: ``captures.jsonl`` holds only what ledger rows hold."""
    _append_line(
        root / "machine.jsonl", json.dumps(record, ensure_ascii=False, default=str)
    )


def _classification_from_rows(rows: list[dict[str, str]]) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    classifier = "heuristic"
    for cells in rows:
        classifier = cells.get("classifier", classifier).split(":")[0]
        if "item" not in cells or "kind" not in cells:
            continue
        items.append(
            {
                "item_id": cells["item"],
                "kind": cells["kind"],
                "quote": cells["words"],
                "subject": cells.get("subject", ""),
                "confidence": float(cells.get("confidence", "0") or 0),
            }
        )
    return {"origin": "human", "classifier": classifier, "items": items}


def derive_captures(rows: tuple[str, ...]) -> list[str]:
    """The ``captures.jsonl`` lines, a function of ledger rows alone (OMN-27481, RC.3)."""
    captures = read_captures(
        ModelCapturesReadRequest(rows=rows, since=datetime.min.replace(tzinfo=UTC))
    ).captures
    classified: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        cells = row.split(" | ")
        if len(cells) < 4 or cells[1] != "STATUS" or "kind=raw" in cells:
            continue
        parsed: dict[str, str] = {}
        for cell in cells[2:-1]:
            key, _, value = cell.partition("=")
            parsed[key] = value
        last = cells[-1]
        if (
            parsed.get("lane") == "operator-capture"
            and "capture" in parsed
            and last.startswith('"')
        ):
            parsed["words"] = last.strip('"')
            classified.setdefault(parsed["capture"], []).append(parsed)
    return [
        json.dumps(
            {
                "capture_id": c.capture_id,
                "prompt_id": c.prompt_id,
                "session_id": c.session_id,
                "source": c.source,
                "received_at": c.said.isoformat(),
                "text": c.text,
                "status": "recorded",
                "complete": c.complete,
                "classification": _classification_from_rows(
                    classified.get(c.capture_id, [])
                ),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        for c in captures
    ]


def rebuild_captures(root: Path, rows: tuple[str, ...]) -> None:
    """Write ``captures.jsonl`` again from ledger rows; deleting the file loses nothing."""
    lines = derive_captures(rows)
    _atomic_write(root / "captures.jsonl", "".join(f"{line}\n" for line in lines))


def _projection_order(line: str) -> tuple[str, str]:
    """The key ``derive_captures`` orders lines by: when it was said, then the prompt id."""
    try:
        record = json.loads(line)
        return str(record["received_at"]), str(record.get("prompt_id", ""))
    except (ValueError, KeyError, TypeError):
        return "", ""


def record_capture(root: Path, rows: tuple[str, ...]) -> None:
    """Add the lines the ``rows`` of one just-appended prompt derive to ``captures.jsonl``.

    A prompt whose append was retried lands after later ones, so its line is put where a
    re-derive would put it, not at the end.
    """
    path = root / "captures.jsonl"
    try:
        lines = path.read_text(encoding="utf-8").split("\n")
    except FileNotFoundError:
        lines = []
    lines = [line for line in lines if line]
    for line in derive_captures(rows):
        key = _projection_order(line)
        at = len(lines)
        while at and _projection_order(lines[at - 1]) > key:
            at -= 1
        lines.insert(at, line)
    _atomic_write(path, "".join(f"{line}\n" for line in lines))


def raw_rows(
    request: ModelCaptureProcessRequest,
    utterance: ModelUtterance,
    prompt_id: str,
    stamp: datetime,
) -> tuple[str, ...]:
    """The raw ledger rows of one prompt; a record with no prompt id uses its capture id."""
    return build_raw_rows(
        ModelRawRowsRequest(
            utterance=utterance,
            prompt_id=prompt_id or utterance.capture_id,
            stamp=stamp,
            row_cap_chars=request.row_cap_chars,
        )
    ).rows


def restamp(row: str, stamp: str) -> str:
    """The planned row stamped now; a message's id carries its stamp, so it moves with it."""
    old = row[:20]
    out = stamp + row[20:]
    return out.replace(f" | id={old}-", f" | id={stamp}-", 1)


def classification_summary(
    classification: ModelUtteranceClassification | None,
) -> dict[str, Any] | None:
    """The classification as the pending record keeps it between runs."""
    if classification is None:
        return None
    return {
        "origin": classification.origin.value,
        "classifier": classification.classifier.value,
        "classifier_model": classification.classifier_model,
        "reason": classification.reason,
        "items": [i.model_dump(mode="json") for i in classification.items],
        "drops": list(classification.drops),
    }


def dead_letter(
    root: Path,
    path: Path,
    record: dict[str, Any],
    *,
    capture_id: str,
    now: datetime,
    friction_existing: str,
    append: LedgerAppender,
) -> str:
    """Move a prompt that failed its last allowed append out of the inbox, with a FRICTION row."""
    friction = (
        f"{now.strftime(STAMP_FORMAT)} | FRICTION | lane=operator-capture | existing={friction_existing} "
        f"| class=capture-dead-letter | cost=~0.1 lane-hours per stuck prompt | "
        f"capture {capture_id} moved to dead-letter after "
        f"{record['attempts']} failed appends"
    )
    ok, detail = append(friction)
    record["friction_row"] = None if ok else friction
    target = root / "dead-letter" / path.name
    _atomic_write(target, json.dumps(record, ensure_ascii=False, default=str))
    path.unlink(missing_ok=True)
    return f"{path.name}: dead-lettered after {record['attempts']} attempts" + (
        "" if ok else f" (FRICTION row not appended: {detail})"
    )


def read_pushed(root: Path) -> dict[str, str]:
    try:
        loaded: object = json.loads((root / "pushed.json").read_text())
    except (OSError, ValueError):
        return {}
    return (
        {str(k): str(v) for k, v in loaded.items()} if isinstance(loaded, dict) else {}
    )


def write_pushed(root: Path, pushed: Mapping[str, str]) -> None:
    _atomic_write(root / "pushed.json", json.dumps(dict(pushed), sort_keys=True))


@contextlib.contextmanager
def worker_lock(root: Path) -> Iterator[bool]:
    """Hold the store's worker lock without waiting; yields False when another worker has it."""
    _ensure(root)
    fd = os.open(root / "lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


__all__ = [
    "STORE_ENV",
    "classification_summary",
    "dead_letter",
    "derive_captures",
    "ingest",
    "pending",
    "raw_rows",
    "read_pending",
    "read_pushed",
    "rebuild_captures",
    "record_capture",
    "record_machine",
    "remember_reply",
    "reply_before",
    "restamp",
    "rewrite_pending",
    "session_digests",
    "store_dir",
    "text_digest",
    "worker_lock",
    "write_pushed",
]
