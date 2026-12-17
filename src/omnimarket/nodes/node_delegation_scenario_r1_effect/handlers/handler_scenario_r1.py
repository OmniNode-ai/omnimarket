# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Scenario R1, a fresh install that delegates with only a customer key (OMN-27762, readiness plan 2.2 row R1).

One run, in a fresh home directory, with the onex command line in an environment that holds only the home, the search
path and the state directory (no key variable exists in it):

1. ``onex models list --json`` names no provider set up;
2. a delegation with no key is a typed refusal (an ``ONEX_`` code, a non-zero exit, no accepted attempt);
3. the one provider key is registered the customer way, ``onex models add <provider> --model <m>`` with the key on stdin;
4. ``onex models list --json`` names the provider with the chosen model;
5. ``onex delegate ... --json`` in process: exactly one accepted attempt, every attempt on the provider, the accepted
   model the chosen one, the receipt's endpoint host the provider's own host;
6. no name under an OmniNode domain appears in any output of the session, and the key value appears in none.

Every assertion compares fields or bytes of the command output; no model judges a pass. A setting that is missing, a
command that cannot run and an exception are failures, never a skip. The result goes to the ledger first (one STATUS row,
the row the green-days reading counts) and then to the bus; a bus emit that fails raises after the row is written.

The handler takes the container and resolves one service from it, ``ModelScenarioR1Wiring``: the contract's runtime block,
the registry home, the run's settings and the routes the result is written to. The entry points build that wiring.
"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from omnimarket.models.model_delegation_scenario import (
    EnumScenarioConclusion,
    ModelScenarioR1RunCommand,
    ModelScenarioResult,
    floor_to_slot,
)
from omnimarket.models.model_scenario_command_outcome import ModelCommandOutcome
from omnimarket.nodes.node_delegation_scenario_r1_effect.models.model_scenario_r1_wiring import (
    ModelScenarioR1Wiring,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

DETAIL_LIMIT = 240
REFUSAL_CODE = re.compile(r"ONEX_[A-Z0-9_]+")
RATE_LIMITED = "rate_limited"


def _documents(text: str) -> list[dict[str, object]]:
    """Every line of ``text`` that is a JSON object, in order."""
    found: list[dict[str, object]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            found.append(parsed)
    return found


def _listing(outcome: ModelCommandOutcome) -> dict[str, dict[str, object]] | None:
    """``onex models list --json`` as rows keyed by provider, or ``None`` when it did not list."""
    if outcome.returncode != 0:
        return None
    rows = {
        str(row["provider"]): row
        for row in _documents(outcome.stdout)
        if "provider" in row
    }
    return rows or None


def _attempts(node: object, depth: int = 0) -> list[dict[str, object]]:
    """The ``attempts`` list of a delegate receipt, wherever the receipt nests its terminal payload."""
    if depth > 6:
        return []
    if isinstance(node, dict):
        attempts = node.get("attempts")
        if isinstance(attempts, list):
            return [a for a in attempts if isinstance(a, dict)]
        for value in node.values():
            found = _attempts(value, depth + 1)
            if found:
                return found
    return []


def _receipt_attempts(outcome: ModelCommandOutcome) -> list[dict[str, object]]:
    for document in reversed(_documents(outcome.stdout)):
        attempts = _attempts(document)
        if attempts:
            return attempts
    return []


def _first_string(node: object, key: str, depth: int = 0) -> str | None:
    """The first non-empty string held under ``key`` anywhere in a receipt document, depth first."""
    if depth > 8:
        return None
    if isinstance(node, dict):
        value = node.get(key)
        if isinstance(value, str) and value.strip():
            return value
        for child in node.values():
            found = _first_string(child, key, depth + 1)
            if found is not None:
                return found
    elif isinstance(node, list):
        for child in node:
            found = _first_string(child, key, depth + 1)
            if found is not None:
                return found
    return None


def _receipt_string(outcome: ModelCommandOutcome, key: str) -> str | None:
    for document in reversed(_documents(outcome.stdout)):
        found = _first_string(document, key)
        if found is not None:
            return found
    return None


def _names_provider(backend_id: object, provider: str) -> bool:
    """The backend id carries the provider slug as one of its ``-`` or ``_`` separated words."""
    return isinstance(backend_id, str) and provider in re.split(r"[-_.:/]", backend_id)


def _strings(node: object) -> Iterator[str]:
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for value in node.values():
            yield from _strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from _strings(value)


def _throttled(attempts: Sequence[dict[str, object]]) -> bool:
    """Every attempt failed on the provider's rate limit: the provider's limit, not a regression."""
    return bool(attempts) and all(
        attempt.get("failure_class") == RATE_LIMITED for attempt in attempts
    )


class HandlerScenarioR1:
    """Run scenario R1 once, write its STATUS row and emit its result on the bus."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._wiring: ModelScenarioR1Wiring = container.get_service(
            ModelScenarioR1Wiring  # type: ignore[type-abstract]
        )

    @property
    def work_home(self) -> Path:
        return self._wiring.home / self._wiring.runtime.work_relpath

    def handle(self, request: ModelScenarioR1RunCommand) -> ModelScenarioResult:
        return self.run()

    def run(self) -> ModelScenarioResult:
        wiring = self._wiring
        runtime = wiring.runtime
        now = wiring.clock()
        assertions: list[str] = []
        detail = ""
        try:
            detail = self._scenario(assertions)
        except Exception as exc:
            assertions.append("-unexpected_error")
            detail = f"{type(exc).__name__}: {exc}"
        held = all(item.startswith("+") for item in assertions) and bool(assertions)
        result = ModelScenarioResult(
            scenario_id=runtime.scenario_id,
            slot_start=floor_to_slot(now, runtime.cadence),
            trigger=wiring.trigger,
            conclusion=EnumScenarioConclusion.SUCCESS
            if held
            else EnumScenarioConclusion.FAILURE,
            recorded_at=now,
            assertions=tuple(assertions),
            detail=self._redacted(detail)[:DETAIL_LIMIT],
        )
        wiring.appender(
            result.to_status_row(
                lane=runtime.lane, ticket=runtime.ticket, actor=runtime.actor
            )
        )
        wiring.sink.emit(wiring.terminal_topic, result.model_dump(mode="json"))
        return result

    def _redacted(self, text: str) -> str:
        key = self._wiring.environment.get(self._wiring.runtime.key_env, "").strip()
        return text.replace(key, "***") if key else text

    # -- the scenario ---------------------------------------------------------------------------------------------

    def _scenario(self, assertions: list[str]) -> str:
        wiring = self._wiring
        runtime = wiring.runtime
        key = wiring.environment.get(runtime.key_env, "").strip()
        model = wiring.environment.get(runtime.model_env, "").strip()
        missing = [
            name
            for name, value in ((runtime.key_env, key), (runtime.model_env, model))
            if not value
        ]
        if missing:
            assertions.append("-settings_present")
            return "missing settings: " + ", ".join(missing)
        assertions.append("+settings_present")

        self._fresh_home()
        problems: list[str] = []
        outputs: list[str] = []

        def run(*args: str, stdin: str | None = None) -> ModelCommandOutcome:
            outcome = wiring.runner.run(
                [*runtime.onex_command, *args],
                stdin=stdin,
                home=self.work_home,
                timeout_seconds=runtime.command_timeout_seconds,
            )
            outputs.extend((outcome.stdout, outcome.stderr))
            return outcome

        def check(name: str, held: bool, why: str = "") -> None:
            assertions.append(("+" if held else "-") + name)
            if not held and why:
                problems.append(f"{name}: {why}")

        def delegate() -> ModelCommandOutcome:
            return run(
                "delegate",
                runtime.delegate_prompt,
                "--task-type",
                runtime.delegate_task_type,
                *runtime.delegate_args,
                "--json",
            )

        empty = _listing(run("models", "list", "--json"))
        check(
            "fresh_home",
            empty is not None and not any(row.get("set_up") for row in empty.values()),
            "the home already held a provider",
        )

        keyless = delegate()
        keyless_attempts = _receipt_attempts(keyless)
        refusal = REFUSAL_CODE.search(keyless.stdout + keyless.stderr)
        check(
            "keyless_refused",
            keyless.returncode != 0
            and refusal is not None
            and not any(
                a.get("acceptance_decision") == "accept" for a in keyless_attempts
            ),
            f"exit {keyless.returncode}, typed code: {refusal and refusal.group(0)}, "
            f"attempts: {len(keyless_attempts)}",
        )

        # The key reaches the product on this command's stdin only; the child's environment holds no key variable.
        run(
            "models",
            "add",
            runtime.provider,
            "--model",
            model,
            "--json",
            stdin=key + "\n",
        )
        onboarded = (_listing(run("models", "list", "--json")) or {}).get(
            runtime.provider
        )
        listed_models = onboarded.get("models") if onboarded else None
        check(
            "onboarded",
            bool(onboarded and onboarded.get("set_up"))
            and isinstance(listed_models, list)
            and model in listed_models,
            f"provider row: {onboarded}",
        )

        keyed = delegate()
        for pause in runtime.throttle_backoff_seconds:
            if not _throttled(_receipt_attempts(keyed)):
                break
            wiring.sleeper(pause)
            keyed = delegate()
        attempts = _receipt_attempts(keyed)
        accepted = [a for a in attempts if a.get("acceptance_decision") == "accept"]
        check(
            "delegated_on_own_key",
            keyed.returncode == 0 and len(accepted) == 1,
            f"exit {keyed.returncode}, accepted attempts: {len(accepted)}"
            + (", provider rate limited every attempt" if _throttled(attempts) else ""),
        )
        check(
            "names_provider_and_model",
            len(accepted) == 1
            and _names_provider(accepted[0].get("backend_id"), runtime.provider)
            and accepted[0].get("model_id") == model
            and all(
                _names_provider(a.get("backend_id"), runtime.provider) for a in attempts
            ),
            "attempts: "
            + ", ".join(f"{a.get('backend_id')}/{a.get('model_id')}" for a in attempts),
        )
        endpoint = _receipt_string(keyed, "endpoint")
        host = urlparse(endpoint or "").hostname
        check(
            "endpoint_is_provider_host",
            host == runtime.provider_host,
            f"receipt endpoint host: {host}",
        )

        combined = "\n".join(outputs)
        contacts = sorted(
            {
                found.lower()
                for domain in runtime.omninode_domains
                for found in re.findall(
                    r"(?i)(?:[a-z0-9-]+\.)*" + re.escape(domain) + r"(?![a-z0-9-])",
                    combined,
                )
            }
        )
        check(
            "no_omninode_contact",
            not contacts,
            "OmniNode names in the session output: " + ", ".join(contacts),
        )
        check(
            "key_not_echoed",
            key not in combined,
            "the key value appears in a command's output",
        )
        return "; ".join(problems) if problems else "every assertion held"

    def _fresh_home(self) -> None:
        target = self.work_home.resolve()
        if self._wiring.home.resolve() not in target.parents:
            raise RuntimeError("the scenario home is outside the registry home")
        if target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True)
