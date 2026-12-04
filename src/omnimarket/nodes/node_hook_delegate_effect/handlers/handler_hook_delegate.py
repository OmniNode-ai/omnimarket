# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Answer a delegated Claude Code subagent task with `onex delegate`.

omniclaude's PreToolUse delegation hook used to classify a task, print a
routing label and exit 2, so Claude Code blocked the subagent and no model was
called. The hook now hands a delegatable task to this handler: only an
ANSWERED result blocks the subagent, and every other outcome passes the task
through to Claude Code, so a subagent is never blocked without an answer.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnibase_core.cli.cli_user_config import user_config_path
from pydantic import ValidationError

from omnimarket.nodes.node_hook_delegate_effect.models import (
    EnumDelegateCliState,
    EnumHookDelegateOutcome,
    ModelHookDelegateRequest,
    ModelHookDelegateResult,
)
from omnimarket.nodes.node_hook_delegate_effect.models.model_delegation_switches import (
    ModelDelegationSwitches,
)
from omnimarket.nodes.node_hook_delegate_effect.protocols.protocol_delegate_cli import (
    ProtocolDelegateCli,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

#: The classifier's intent as an `onex delegate` task class. Without one,
#: onex delegate guesses, and a prose question judged as code_generation was
#: vetoed for not compiling. An intent with no matching public class (debug,
#: database, unknown) is left for onex delegate to resolve.
TASK_CLASS_BY_INTENT = {
    "implement": "code_generation",
    "refactor": "refactor",
    "research": "research",
    "test": "test",
    "document": "document",
}

CLI_PROTOCOL: type[Any] = ProtocolDelegateCli

_PASS_THROUGH = {
    EnumDelegateCliState.NOT_FOUND: EnumHookDelegateOutcome.NO_ONEX,
    EnumDelegateCliState.TIMED_OUT: EnumHookDelegateOutcome.TIMED_OUT,
    EnumDelegateCliState.NOT_STARTED: EnumHookDelegateOutcome.FAILED,
}

#: Outcomes reused for an identical task within a turn. A decline is reused too:
#: delegating the same task again only delays the real subagent (review
#: 2026-11-15, R5). A failure is not, so the next identical task may answer.
_REUSED = frozenset(
    {EnumHookDelegateOutcome.ANSWERED, EnumHookDelegateOutcome.DECLINED}
)

#: The turn file's key for the current turn's id; task keys are sha256 hex.
_TURN = "_turn"


# Each hook's own switch (operator 2026-11-15: "build separate switches").
#: An install from before the switches has no file: both hooks delegate.
_DEFAULT = ModelDelegationSwitches()
#: A file onex cannot read may hold a switch the user turned off, so nothing delegates.
_UNREADABLE = ModelDelegationSwitches(prompts=False, subagents=False)


def switches_path() -> Path:
    return user_config_path().parent / "delegation.json"


def read_switches() -> ModelDelegationSwitches:
    try:
        text = switches_path().read_text()
    except FileNotFoundError:
        return _DEFAULT
    except OSError:
        return _UNREADABLE
    try:
        return ModelDelegationSwitches.model_validate(json.loads(text))
    except (ValueError, ValidationError):
        return _UNREADABLE


def write_switches(switches: ModelDelegationSwitches) -> None:
    """Replace the file whole, so a hook never reads half of it."""
    path = switches_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".delegation-")
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(switches.model_dump(mode="json"), stream)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


class HandlerHookDelegate:
    """Runs `onex delegate <task> --json` through the container's ProtocolDelegateCli."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    @staticmethod
    def _turn_file(session_id: str) -> Path:
        root = Path(os.environ.get("ONEX_STATE_DIR", str(Path.home() / ".onex_state")))
        return (
            root
            / "claude_hook_turns"
            / (
                hashlib.sha256(session_id.encode("utf-8", "surrogatepass")).hexdigest()
                + ".json"
            )
        )

    @staticmethod
    def _save_turn(path: Path, answers: dict[str, Any]) -> None:
        fd, temporary = tempfile.mkstemp(dir=path.parent)
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump(answers, stream)
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)

    @staticmethod
    @contextmanager
    def _locked_turn(path: Path) -> Iterator[dict[str, Any]]:
        """The turn file's content under the session lock."""
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(path.with_suffix(".lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                answers = json.loads(path.read_text())
            except (OSError, ValueError):
                answers = {}
            yield answers if isinstance(answers, dict) else {}

    def begin_turn(self, session_id: str) -> None:
        """Even an ineligible new prompt invalidates the previous turn's answers."""
        if not session_id:
            return
        path = self._turn_file(session_id)
        with self._locked_turn(path):
            self._save_turn(path, {_TURN: uuid.uuid4().hex})

    def handle(self, request: ModelHookDelegateRequest) -> ModelHookDelegateResult:
        """The subagent hook: delegates the task unless its switch is off."""
        if not read_switches().subagents:
            return ModelHookDelegateResult(outcome=EnumHookDelegateOutcome.PAUSED)
        return self.delegate(request)

    def delegate(self, request: ModelHookDelegateRequest) -> ModelHookDelegateResult:
        """Delegate one task, reusing this turn's result for an identical task."""
        path = self._turn_file(request.session_id)
        if not request.session_id or not path.is_file():
            return self._delegate(request)
        # Only the hook path owns this cache; different sessions do not share it.
        # The session lock covers the turn file only, never the `onex delegate`
        # run: held for the run, a session's subagent tasks ran one after another
        # and a new prompt's begin_turn waited for them (review 2026-11-15, R5).
        # Identical tasks started together may each run once.
        key = hashlib.sha256(request.task.strip().encode()).hexdigest()
        with self._locked_turn(path) as answers:
            turn = answers.get(_TURN)
            cached = _reusable(answers.get(key))
        if cached is not None:
            return cached
        result = self._delegate(request)
        if result.outcome in _REUSED:
            with self._locked_turn(path) as answers:
                # A new prompt reset the turn while this ran: keep nothing.
                if answers.get(_TURN) == turn:
                    answers[key] = result.model_dump(mode="json")
                    self._save_turn(path, answers)
        return result

    def _delegate(self, request: ModelHookDelegateRequest) -> ModelHookDelegateResult:
        args = ["delegate", request.task, "--json"]
        task_class = TASK_CLASS_BY_INTENT.get(request.intent)
        if task_class:
            args += ["--task-type", task_class]
        if request.system_prompt:
            args += ["--system-prompt", request.system_prompt]
        for slug in request.criteria:
            args += ["--criteria", slug]
        if request.criteria and request.criteria_mode:
            args += ["--criteria-mode", request.criteria_mode]
        if request.max_tokens is not None:
            args += ["--max-tokens", str(request.max_tokens)]
        cli: ProtocolDelegateCli = self._container.get_service(CLI_PROTOCOL)
        ran = cli.run(args, request.timeout_seconds)
        if ran.state in _PASS_THROUGH:
            return ModelHookDelegateResult(outcome=_PASS_THROUGH[ran.state])
        declined = read_decline(ran.stdout, request.decline_token)
        if declined is not None:
            return declined
        if ran.exit_code != 0:
            # A quality gate's veto exits non-zero with its receipt on stdout;
            # keep who ran it, so the routing row can trace it (OMN-23413 B4).
            model, run_id = read_run(ran.stdout)
            return ModelHookDelegateResult(
                outcome=EnumHookDelegateOutcome.FAILED, model=model, run_id=run_id
            )
        return read_answer(ran.stdout)


def _reusable(entry: object) -> ModelHookDelegateResult | None:
    """A turn file entry this turn may reuse, else None."""
    if not isinstance(entry, dict):
        return None
    try:
        cached = ModelHookDelegateResult.model_validate(entry)
    except ValueError:  # a damaged entry is delegated again, never trusted
        return None
    return cached if cached.outcome in _REUSED else None


#: How deep read_decline looks for the model's raw reply inside a receipt.
_DECLINE_SEARCH_DEPTH = 8

#: Markdown and quoting that may open a line before the token, and close it after.
_OPENERS = r"[\s`*_~>#\[(\"']*"
_CLOSERS = r"[`*_~\])\"'.]*"
#: What may follow the token when it opens a reply: nothing, a colon, a dash or
#: a bracket, or anything once a closing bracket wrapped it ("[TOKEN] reason").
_SEPARATOR = r"(?:(?<=\])|\s*(?:$|[:\-\u2013\u2014(\[]))"


def _declares(text: str, token: str) -> bool:
    """The reply declares the token.

    Declared when "token:" appears anywhere, or the reply opens with the token
    (after any heading lines), in any case and any Markdown, followed by nothing,
    a colon, a dash or a bracket (seen in review 2026-11-15, R4: "**TOKEN**:",
    "`TOKEN`:", "token:", "TOKEN - reason" were read as answers). Models that
    reason aloud put the decline inline at the end (Qwen3.8-27B, run 33bab27a:
    'the response is `TOKEN: needs the user's files`'). A passing mention of the
    token in prose is not a decline.
    """
    escaped = re.escape(token)
    if re.search(rf"(?<![A-Za-z0-9_]){escaped}[`*_]*\s*:", text):
        return True
    lines = [line for line in text.splitlines() if line.strip()]
    opening = re.compile(rf"{_OPENERS}{escaped}{_CLOSERS}{_SEPARATOR}", re.IGNORECASE)
    first_text = next((line for line in lines if not line.lstrip().startswith("#")), "")
    if any(opening.match(line) for line in (*lines[:1], first_text)):
        return True
    return any(
        line.strip().strip("`*_>.").strip() == token for line in text.splitlines()
    )


def _replies(node: object, depth: int = 0) -> list[str]:
    """Every raw_response.text and response string in a receipt, outermost first."""
    if depth > _DECLINE_SEARCH_DEPTH:
        return []
    found: list[str] = []
    if isinstance(node, dict):
        raw = node.get("raw_response")
        if isinstance(raw, dict) and isinstance(raw.get("text"), str):
            found.append(raw["text"])
        if isinstance(node.get("response"), str):
            found.append(node["response"])
        for value in node.values():
            found += _replies(value, depth + 1)
    elif isinstance(node, list):
        for value in node:
            found += _replies(value, depth + 1)
    return found


def _terminals(doc: dict[str, Any]) -> list[dict[str, Any]]:
    """Every place this receipt can keep the delegation terminal, outermost
    first. onex delegate --json prints the receipt itself (omnibase_infra
    cli/cli_delegate.py _render_receipt_for_person); its terminal is the
    result, or on a runtime summary result.terminal_payload, the payload of
    the envelope there, or result.handler_result (cli/delegate_human_output.py
    _terminal_of). An older wrapper keeps the receipt under "receipt"."""
    raw = doc.get("receipt")
    found: list[dict[str, Any]] = []
    for top in (doc, raw):
        if not isinstance(top, dict):
            continue
        found.append(top)
        result = top.get("result")
        if not isinstance(result, dict):
            continue
        found.append(result)
        for key in ("terminal_payload", "handler_result"):
            carrier = result.get(key)
            if isinstance(carrier, dict):
                found.append(carrier)
                payload = carrier.get("payload")
                if key == "terminal_payload" and isinstance(payload, dict):
                    found.append(payload)
    return found


def _model_of(doc: dict[str, Any]) -> str:
    """The answering model: the terminal's model_name when it names one,
    else the last attempt that names a model_id, the one whose answer came
    back (R2-I2). Empty names are skipped."""
    terminals = _terminals(doc)
    for node in terminals:
        name = node.get("model_name")
        if isinstance(name, str) and name.strip():
            return name
    for node in terminals:
        attempts = node.get("attempts")
        named = [
            attempt["model_id"]
            for attempt in (attempts if isinstance(attempts, list) else [])
            if isinstance(attempt, dict)
            and isinstance(attempt.get("model_id"), str)
            and attempt["model_id"].strip()
        ]
        if named:
            return str(named[-1])
    return ""


def _run_id_of(doc: dict[str, Any]) -> str:
    """The run id, only when it is a non-empty string (R2-I2)."""
    receipt = doc.get("receipt")
    for top in (doc, receipt):
        if isinstance(top, dict):
            run_id = top.get("run_id")
            if isinstance(run_id, str) and run_id:
                return run_id
    return ""


def _is_receipt(doc: dict[str, Any]) -> bool:
    """A delegate receipt carries a run id or a result; a progress line does not."""
    return any(key in doc for key in ("run_id", "result", "receipt"))


def read_run(stdout: str) -> tuple[str, str]:
    """The model and run id of the last JSON receipt line, or empty strings.
    JSON lines that are not a receipt are passed over."""
    for line in reversed(stdout.splitlines()):
        try:
            doc = json.loads(line.strip())
        except json.JSONDecodeError:
            continue
        if not isinstance(doc, dict) or not _is_receipt(doc):
            continue
        return _model_of(doc), _run_id_of(doc)
    return "", ""


def read_decline(stdout: str, token: str) -> ModelHookDelegateResult | None:
    """DECLINED when the model's reply declares ``token`` (OMN-23413 AC33).

    onex delegate's quality gates veto a short decline (a bare one-word reply,
    a refusal phrase, a task mismatch), so the run exits failed with the reply
    kept only in the receipt's raw_response. Prose that merely mentions the
    token is not a decline. With no token, nothing is ever declined.
    """
    if not token:
        return None
    for line in reversed(stdout.splitlines()):
        try:
            doc = json.loads(line.strip())
        except json.JSONDecodeError:
            continue
        if not isinstance(doc, dict):
            continue
        if not any(_declares(reply, token) for reply in _replies(doc)):
            return None
        receipt = doc.get("receipt")
        run_id = doc.get("run_id") or (
            receipt.get("run_id") if isinstance(receipt, dict) else ""
        )
        return ModelHookDelegateResult(
            outcome=EnumHookDelegateOutcome.DECLINED,
            model=_model_of(doc),
            run_id=str(run_id or ""),
        )
    return None


def read_answer(stdout: str) -> ModelHookDelegateResult:
    """The answer in the last JSON object line of `onex delegate --json`."""
    for line in reversed(stdout.splitlines()):
        try:
            doc = json.loads(line.strip())
        except json.JSONDecodeError:
            continue
        if not isinstance(doc, dict):
            continue
        receipt = doc.get("receipt", doc)
        if not isinstance(receipt, dict):
            break
        if (
            doc.get("status", "success") != "success"
            or receipt.get("status", "success") != "success"
        ):
            break
        result = receipt.get("result")
        if not isinstance(result, dict):
            break
        if (
            result.get("status", "completed") != "completed"
            or result.get("quality_gate_passed") is False
        ):
            break
        answer = result.get("response")
        if not isinstance(answer, str) or not answer.strip():
            break
        model = result.get("model_name")
        run_id = doc.get("run_id") or receipt.get("run_id")
        if (
            not isinstance(model, str)
            or not model
            or not isinstance(run_id, str)
            or not run_id
        ):
            break
        correlation_id = result.get("correlation_id")
        try:
            correlation_id = (
                str(uuid.UUID(correlation_id))
                if isinstance(correlation_id, str)
                else ""
            )
        except ValueError:
            correlation_id = ""
        return ModelHookDelegateResult(
            outcome=EnumHookDelegateOutcome.ANSWERED,
            answer=answer,
            model=model,
            run_id=run_id,
            correlation_id=correlation_id,
        )
    model, run_id = read_run(stdout)
    return ModelHookDelegateResult(
        outcome=EnumHookDelegateOutcome.NO_ANSWER, model=model, run_id=run_id
    )
