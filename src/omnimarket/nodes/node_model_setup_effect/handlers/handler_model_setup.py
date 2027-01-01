# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Report and test the models delegation can use (OMN-20817).

A developer can use any combination of Gemini, OpenRouter, OpenAI, Anthropic,
GLM and a Local Model; delegation chooses among the ones set up. This effect answers
two questions for ``onex models`` and for onboarding, which calls it once per
chosen model:

* which providers are set up on this machine: a key stored for a keyed provider
  (the same registration ``onex secret set`` makes);
* (OMN-21162) a local model server on an OpenAI-compatible URL, with no key:
  ``add_local`` checks the URL answers, then declares it as one backend in the
  local routes overlay beside whatever else the overlay holds;
* does one answer: a single delegation pinned to its backend with ``onex
  delegate --backend-id``. The pin is pin-or-refuse, so a run answered by any
  other backend fails, and a pass proves this provider answered.

Each test is recorded beside the local store (``model_tests.json``) so ``onex
models list`` can show the last result. Nothing here reads or carries a key: the
delegation resolves it at the effect boundary, as every delegation does.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml
from omnibase_infra.models.pricing.model_pricing_table import ModelPricingTable

from omnimarket.handlers.cli_failure import log_detail, say, shown_path
from omnimarket.handlers.delegation_first_choice import (
    clear_first_choice,
    read_first_choice,
    read_first_choice_url,
    write_first_choice,
)
from omnimarket.handlers.delegation_model_scope import (
    clear_model_scope,
    read_model_scope,
    write_model_scope,
)
from omnimarket.handlers.model_failure_words import plain_failure
from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    load_node_overlay,
    resolve_setting,
)
from omnimarket.handlers.onex_launcher import onex_argv
from omnimarket.handlers.routing.byok_catalog_providers import (
    load_byok_catalog_providers,
)
from omnimarket.handlers.routing.byok_model_discovery import get_models_json
from omnimarket.handlers.routing.byok_provider_backends import (
    byok_declared_price_per_1m,
    key_provider_hint,
    resolve_byok_provider_backend,
)
from omnimarket.handlers.routing.hand_written_models import (
    hand_written_models,
    settings_file_rows,
)
from omnimarket.handlers.routing.local_byok_route import (
    LOCAL_URL_BACKEND,
    is_local_url_backend,
    local_model_test_failed,
    local_url_backend_id,
    own_local_test,
    server_of,
)
from omnimarket.handlers.routing.openrouter_routers import is_openrouter_router
from omnimarket.inference.delegation_config_provenance import (
    resolve_bifrost_path_binding,
)
from omnimarket.inference.local_byok_credential_adapter import (
    local_byok_key_test_failed,
    local_model_tests_path,
    registered_local_byok_providers,
    resolve_local_byok_credential_model,
    resolve_local_byok_credential_models,
)
from omnimarket.inference.provider_response_error import scrub_secrets
from omnimarket.models.delegation.llm_cost_routing import ModelLlmModelRegistryLoader
from omnimarket.models.model_provider_name import DECLARED_PROVIDERS, RETIRED_PROVIDERS
from omnimarket.nodes.node_model_setup_effect import credential_read_adapter
from omnimarket.nodes.node_model_setup_effect.connection_storage import (
    read_named_connections,
)
from omnimarket.nodes.node_model_setup_effect.handlers.delegate_receipt import (
    delegate_envelope,
    verified_receipt,
)
from omnimarket.nodes.node_model_setup_effect.models.model_model_setup_request import (
    ModelModelSetupRequest,
    ModelProvider,
)
from omnimarket.nodes.node_model_setup_effect.models.model_model_setup_result import (
    ModelCostClass,
    ModelModelLadderEntry,
    ModelModelLocalModel,
    ModelModelSetupResult,
    ModelModelStatus,
    ModelModelTestResult,
)
from omnimarket.projection.sqlite_database import default_evidence_db_path

PROVIDERS: tuple[ModelProvider, ...] = DECLARED_PROVIDERS

#: The keyless server named by URL (OMN-21162), and the backend ``onex models add
#: local --url`` declares for it: its own id, so any other overlay entry is left
#: as it is.
LOCAL_URL_PROVIDER: ModelProvider = "local"

#: The overlay entry for a local URL: every field an overlay-added backend must
#: state (OMN-17099). No key, so ``secret_ref`` is an explicit null.
_LOCAL_URL_DEFAULTS: dict[str, object] = {
    "provider": "local",
    "tier": "local",
    "timeout_ms": 300000,
    "max_tokens": 8192,
    "secret_ref": None,
}
_PROBE_TIMEOUT_S = 15
_LOCAL_ADD_HOW = "Add one with: onex models add local --url <base url> --model <name>"

#: The node whose overlay (``<root>/node_model_setup_effect/overlay.yaml``) declares
#: the model onboarding registers (OMN-20844). No model id is written in code: the
#: value is read from the environment variable, else the overlay, else the default
#: this node's contract ships, so a first run needs no private overlay.
DEFAULT_MODEL_NODE = "node_model_setup_effect"
_DEFAULT_MODEL_ENV: dict[str, str] = {"openrouter": "ONEX_OPENROUTER_DEFAULT_MODEL"}
_DEFAULT_MODEL_FIELDS = frozenset(f"{p}_default_model" for p in _DEFAULT_MODEL_ENV)
#: The providers whose default this node declares (overlay or contract). Any
#: other key's default is the best match on its own model list, which the
#: ``onex models`` shim reads with the key (OMN-21059): no key enters this node.
OVERLAY_DEFAULT_PROVIDERS: frozenset[str] = frozenset(_DEFAULT_MODEL_ENV)

_TEST_PROMPT = "Reply with exactly one word: hello"
# OMN-26620 Amendment 23 fixer f10, item 3: a one-word test answers in seconds; a
# provider that has not answered in a minute has failed the test, said in plain words.
_TEST_TIMEOUT_S = 60
# OMN-26620 Amendment 23 fixer f14, item 1: a model on the customer's own machine or
# network may be loading cold (a 27B model on llama.cpp takes minutes), so it gets
# five minutes; a hosted keyed provider still gets one.
_NEAR_TEST_TIMEOUT_S = 300
# OMN-27629 AC16: a tailnet name (MagicDNS, *.ts.net) is the customer's own machine.
_NEAR_NAME_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".lan",
    ".home.arpa",
    ".ts.net",
)


def _is_near_url(url: str | None) -> bool:
    """Whether ``url`` names a loopback, private-network (LAN) or tailnet host."""
    import ipaddress

    host = urlparse(url).hostname if url else None
    if not host:
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host == "localhost" or host.endswith(_NEAR_NAME_SUFFIXES)
    # OMN-27629 AC16: every address Python does not count as global is the
    # customer's own: loopback, a private LAN, link-local, and a tailnet's shared
    # (RFC 6598) and private IPv6 ranges, which ``is_private`` leaves out.
    return not address.is_global


def test_timeout_seconds() -> int:
    """How long one hosted provider's model test waits for its answer, in seconds."""
    return _TEST_TIMEOUT_S


def model_test_bound(provider: str | None = None, url: str | None = None) -> int:
    """How long one model test waits for its answer, in seconds.

    A Local Provider, or any provider whose URL is a loopback, LAN or tailnet address, gets
    :data:`_NEAR_TEST_TIMEOUT_S`; a hosted provider gets :data:`_TEST_TIMEOUT_S`.
    """
    if provider == LOCAL_URL_PROVIDER or _is_near_url(url):
        return _NEAR_TEST_TIMEOUT_S
    return _TEST_TIMEOUT_S


def _pinned_timeout(backend_id: str) -> int:
    """The test timeout for the provider ``backend_id`` routes to."""
    if is_local_url_backend(backend_id):
        return model_test_bound(LOCAL_URL_PROVIDER)
    try:
        from omnimarket.handlers import openai_compatible_endpoint as endpoints

        generic = resolve_byok_provider_backend("openai_compatible")
        if generic is not None and generic.backend_id == backend_id:
            return model_test_bound(
                "openai_compatible", endpoints.stored_base_url("openai_compatible")
            )
    except Exception:  # an unreadable store: the hosted bound still holds
        pass
    return _TEST_TIMEOUT_S


_CONTRACT = Path(__file__).resolve().parents[1] / "contract.yaml"


def packaged_default(setting: str) -> str:
    """The model the registry entry named by ``config.<setting>.registry_model`` serves.

    The contract names a registry entry rather than a model: model ids live only
    in the model registry. ``""`` when either is missing.
    """
    try:
        contract = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8")) or {}
    except (OSError, UnicodeError, yaml.YAMLError):
        return ""
    entry = (contract.get("config") or {}).get(setting) or {}
    key = entry.get("registry_model") if isinstance(entry, dict) else None
    if not isinstance(key, str) or not key.strip():
        return ""
    try:
        profile = ModelLlmModelRegistryLoader().load().get_model(key.strip())
    except (KeyError, OSError, ValueError):
        return ""
    return (profile.model_name or "").strip()


#: (backend id) -> (exit code, stdout, stderr) of one pinned ``onex delegate``.
#: ``(backend_id)`` runs the model stored first; ``(backend_id, model=...)`` pins one
#: other stored model (OMN-21480).
DelegateRunner = Callable[..., tuple[int, str, str]]

#: (base URL) -> ``None`` when the server answers an OpenAI-compatible model
#: list, else why it did not.
LocalUrlProbe = Callable[[str], str | None]

#: (provider, the whole ordered list) -> the list as stored. The write belongs to
#: node_local_secret_store_effect; the shim that runs both nodes passes it in, so
#: this node never imports that node's handler. It raises
#: ``ModelSetupRefusedError`` for a write the store refuses.
ModelListWriter = Callable[[str, tuple[str, ...]], tuple[str, ...]]


class ModelSetupRefusedError(Exception):
    """A model-list edit the setup effect refuses. Its text says what to run instead."""


def nothing_changed(refusal: ModelSetupRefusedError) -> str:
    """The refusal, then "Nothing was changed." once, with no doubled period."""
    said = str(refusal).rstrip()
    if "Nothing was changed" in said:
        return said
    return f"{said.rstrip('.')}. Nothing was changed."


def _refused(name: str, detail: str, **values: object) -> ModelSetupRefusedError:
    """A refusal that says the onex sentence ``name``; the raw ``detail`` goes to the log."""
    log_detail("onex models", detail)
    return ModelSetupRefusedError(say(name, **values))


class LocalModelUrlRefusedError(ModelSetupRefusedError):
    """``add_local`` refused the URL: not a complete http(s) URL, or no
    OpenAI-compatible models or chat answer from it. Nothing was written."""

    def __init__(self, message: str, detail: str | None = None) -> None:
        super().__init__(message)
        #: The raw cause, shown only with --verbose (OMN-26620 AC51).
        self.detail = detail


def local_base_url(url: str) -> str:
    """``url`` without a trailing ``/`` or ``/v1``; refused unless http(s) with a host."""
    base = url.strip().rstrip("/")
    if base.endswith("/v1"):
        base = base[: -len("/v1")]
    parsed = urlparse(base)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise LocalModelUrlRefusedError(
            f"{url!r} is not an http(s) URL with a host, such as "
            "http://<host>:<port>. Nothing was changed"
        )
    return parsed.geturl()  # with http in small letters, as every later check reads it


@contextmanager
def _proof_lock(path: Path) -> Iterator[None]:
    """Keep concurrent model tests from replacing one another's saved verdicts."""
    import fcntl

    # OMN-26620 Amendment 23 fixer f10, item 5: the lock file is 0600.
    from omnimarket.handlers.private_files import private_append

    with private_append(path.with_suffix(".lock")) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _recorded_test(recorded: object) -> ModelModelTestResult | None:
    """A recorded test as a result; ``None`` when absent or unreadable."""
    if not isinstance(recorded, dict):
        return None
    try:
        return ModelModelTestResult.model_validate(recorded)
    except ValueError:
        return None


def _own_test(entry: dict[str, Any], recorded: object) -> ModelModelTestResult | None:
    """``recorded`` when it is of this local entry's model on this entry's server."""
    return own_local_test(
        recorded, str(entry.get("endpoint_url")), str(entry.get("model_name"))
    )


def _entry_base(entry: dict[str, Any]) -> str:
    """The base URL of the server a local model entry runs on."""
    return server_of(str(entry.get("endpoint_url") or ""))


def _named_by(entry: dict[str, Any], model: str | None, base: str | None) -> bool:
    """Whether a command that named ``model`` on ``base`` means ``entry``; ``None`` is any."""
    return model in (None, entry["model_name"]) and base in (
        None,
        _entry_base(entry),
    )


def spelled_local_models(entries: Sequence[dict[str, Any]]) -> list[str]:
    """Each local model as a command names it (OMN-23413): its name, or
    ``MODEL@URL`` when another server runs a model of the same name."""
    names = [str(entry["model_name"]) for entry in entries]
    return [
        name if names.count(name) == 1 else f"{name}@{_entry_base(entry)}"
        for name, entry in zip(names, entries, strict=True)
    ]


def split_local_model(token: str) -> tuple[str, str | None]:
    """``MODEL@URL`` as ``(MODEL, URL)``; a plain ``MODEL`` as ``(MODEL, None)``."""
    for mark in ("@http://", "@https://"):
        model, found, rest = token.rpartition(mark)
        if found and model:
            return model, mark[1:] + rest
    return token, None


def local_named(
    entries: Sequence[dict[str, Any]], model: str, url: str | None
) -> dict[str, Any]:
    """The one local entry ``model`` names, on the server at ``url`` when given.

    OMN-23413: two servers can run a model of the same name. A name alone is
    enough only when one server runs it; otherwise the URL says which, and a
    name that matches nothing, or more than one, is refused.
    """
    named = [entry for entry in entries if entry.get("model_name") == model]
    known = ", ".join(spelled_local_models(entries)) or "none"
    if url is not None:
        base = local_base_url(url)
        named = [entry for entry in named if _entry_base(entry) == base]
        if not named:
            raise ModelSetupRefusedError(
                f"{model} is not one of your local models on {base}: {known}"
            )
    if not named:
        raise ModelSetupRefusedError(
            f"{model} is not one of your local models: {known}"
        )
    if len(named) > 1:
        servers = ", ".join(_entry_base(entry) for entry in named)
        raise ModelSetupRefusedError(
            f"{model} runs on more than one local server ({servers}); "
            "name one with --url"
        )
    return named[0]


def probe_local_url(base: str) -> str | None:
    """``None`` when ``base`` answers an OpenAI-compatible model list, else why not.

    Read through the delegation effect's transport, as every provider model
    list is. A chat request is never sent from here: a server that lists no
    models is tried with the pinned test delegation instead.
    """
    try:
        listed = get_models_json(
            url=f"{base}/v1/models", timeout_seconds=_PROBE_TIMEOUT_S
        )
    except Exception as error:  # any failure is the answer: no list
        return f"GET /v1/models: {type(error).__name__}: {error}"[:300]
    if isinstance(listed, dict) and isinstance(listed.get("data"), list):
        return None
    return "GET /v1/models: no model list in the answer"


def local_server_models(base: str) -> tuple[tuple[str, ...], str | None]:
    """The model ids ``base`` lists at ``/v1/models``, or why it lists none.

    OMN-27629 AC16: ``onex models add local`` without ``--model`` offers these
    to pick from. Read through the same transport as :func:`probe_local_url`;
    a row without a string ``id`` is skipped, never guessed.
    """
    try:
        listed = get_models_json(
            url=f"{base}/v1/models", timeout_seconds=_PROBE_TIMEOUT_S
        )
    except Exception as error:  # any failure is the answer: no list
        return (), f"GET /v1/models: {type(error).__name__}: {error}"[:300]
    data = listed.get("data") if isinstance(listed, dict) else None
    if data is None and isinstance(listed, dict) and listed.get("object") == "list":
        data = []  # Ollama before its first model (OMN-26620 AC190)
    if not isinstance(data, list):
        return (), "GET /v1/models: no model list in the answer"
    ids = tuple(
        row["id"]
        for row in data
        if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"]
    )
    return ids, None


def key_looks_like(value: str, for_provider: str | None = None) -> str | None:
    """The provider whose keys start like ``value``, or ``None`` when unknown.

    OMN-21263: ``None`` too when ``for_provider``'s catalogue row takes its
    endpoint at registration: an endpoint the developer chose takes keys of any
    shape, so a key there is never refused for looking like another provider's.
    """
    return key_provider_hint(value, for_provider)


def _onex_executable() -> str:
    beside = Path(sys.executable).with_name("onex")
    if beside.is_file():
        return str(beside)
    return shutil.which("onex") or "onex"


def _onex_command() -> list[str]:
    """The onex executable when one exists, else the module the launcher names (OMN-25070)."""
    executable = _onex_executable()
    if executable != "onex":
        return [executable]
    return onex_argv()


def run_pinned_delegation(
    backend_id: str, model: str | None = None
) -> tuple[int, str, str]:
    """Run one ``onex delegate`` pinned to ``backend_id``, from the home directory.

    ``model`` (OMN-21480) asks the key's run for one stored model other than
    the first; omitted, the model stored first runs.
    """
    model_args = ["--model", model] if model else []
    limit = _pinned_timeout(backend_id)  # A23 fixer f14, item 1
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    try:
        done = subprocess.run(
            [
                *_onex_command(),
                "delegate",
                "--json",
                "--backend-id",
                backend_id,
                *model_args,
                # OMN-26620 AC56: a model check is not the customer's run, so it
                # is typed synthetic and no measured figure counts it.
                "--traffic-class",
                "synthetic",
                "--source-surface",
                "model_check",
                _TEST_PROMPT,
            ],
            capture_output=True,
            text=True,
            cwd=Path.home(),
            env=env,
            timeout=limit,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return (
            124,
            "",
            f"onex delegate failed: no_answer: no answer within {limit}s",
        )
    except OSError as error:
        return 127, "", f"onex delegate failed: could not run onex ({error})"
    return done.returncode, done.stdout, done.stderr


def _terminal_payload(stdout: str) -> dict[str, Any]:
    """The delegation terminal in the ``onex delegate --json`` stdout, or ``{}``.

    OMN-26620 Amendment 23, item 11: a failed run says one plain line on stderr,
    so the typed cause, the attempts and the run id are read from here.
    """
    for line in reversed(stdout.splitlines()):
        if not line.startswith("{"):
            continue
        try:
            envelope = json.loads(line)
        except ValueError:
            continue
        result = envelope.get("result") if isinstance(envelope, dict) else None
        terminal = result.get("terminal_payload") if isinstance(result, dict) else None
        payload = terminal.get("payload") if isinstance(terminal, dict) else None
        if isinstance(payload, dict):
            return payload
    return {}


def _json_failure_reason(payload: Mapping[str, Any]) -> str | None:
    """``cause: reason; error`` from the terminal, as onex words it on stderr."""
    cause = str(payload.get("terminal_failure_cause") or "").strip()
    reason = " ".join(str(payload.get("terminal_failure_reason") or "").split())
    error = " ".join(str(payload.get("error_message") or "").split())
    if error and error != reason:
        reason = f"{reason}; {error}" if reason else error
    if not reason:
        attempts = [a for a in payload.get("attempts") or [] if isinstance(a, dict)]
        reason = " ".join(
            str(a["error_message"]) for a in attempts if a.get("error_message")
        )
    if cause in _CREDENTIAL_CAUSES:
        # OMN-26620 Amendment 23 item 3: the provider's sentence about a refused key
        # can carry part of the key; the stored reason is onex's own plain words.
        return f"{cause}: the provider refused the key"
    if cause and reason:
        return scrub_secrets(f"{cause}: {reason}")[:300]
    return scrub_secrets(cause or reason)[:300] or None


def _flat_terminal_payload(stdout: str) -> dict[str, Any]:
    """The terminal as ``onex delegate --json`` prints it: ``result.terminal_payload``
    is the terminal itself, with no ``payload`` wrapper (OMN-26620 A23 f10, item 2)."""
    if payload := _terminal_payload(stdout):
        return payload
    for line in reversed(stdout.splitlines()):
        if not line.startswith("{"):
            continue
        try:
            envelope = json.loads(line)
        except ValueError:
            continue
        result = envelope.get("result") if isinstance(envelope, dict) else None
        terminal = result.get("terminal_payload") if isinstance(result, dict) else None
        if isinstance(terminal, dict) and terminal.get("status"):
            return terminal
    return {}


_SERVER_ERROR = re.compile(r"'(5\d\d) [A-Za-z ]+'")


def _typed_test_failure(payload: Mapping[str, Any]) -> str | None:
    """Why a test delegation failed, as a typed cause and onex's own short words.

    OMN-26620 Amendment 23 fixer f10, item 2: a rate limit, a provider error, an
    unreadable or empty answer and an unreachable server each name their cause. Never
    the provider's own text (it can echo a key); ``None`` leaves the older readers.
    """
    # Only a run that ended without its own typed cause (returned to the caller);
    # a typed cause keeps the typed reader's words.
    if not payload or str(payload.get("terminal_failure_cause") or "") not in (
        "",
        "returned_to_caller",
    ):
        return None
    attempts = [a for a in payload.get("attempts") or [] if isinstance(a, dict)]
    last = attempts[-1] if attempts else {}
    why = str(payload.get("terminal_failure_reason") or "")
    failure = str(last.get("failure_class") or "")
    status = last.get("http_status")
    text = " ".join(
        str(last.get("error_message") or payload.get("error_message") or "").split()
    )
    low = text.lower()
    if failure == "provider_billing":  # OMN-26688 AC13: also Z.AI's 1113, an HTTP 429
        code = f"HTTP {status}" if status else "no status"
        return f"PROVIDER_BILLING ({code}): the account has no credit"
    if why in ("provider_key_rejected", "credential_rejected") or status in (
        401,
        402,
        403,
    ):
        return None
    if failure == "rate_limited" or status == 429 or why == "every_rung_rate_limited":
        return "rate_limited: the provider answered HTTP 429"
    server = _SERVER_ERROR.search(text)
    if server or (isinstance(status, int) and 500 <= status < 600):
        code = server.group(1) if server else str(status)
        return f"provider_error: the provider answered HTTP {code}"
    if "response is empty" in low or "empty_response" in why:
        return "empty_answer: the model answered with nothing"
    if "expecting value" in low or "jsondecodeerror" in low or "not json" in low:
        return "unreadable_answer: the provider's answer was not readable"
    if "health probe" in low or "connect" in low:
        endpoint = str(payload.get("provider") or "")
        url = endpoint.removesuffix("/chat/completions").removesuffix("/v1")
        if url.startswith(("http://", "https://")):
            return f"unreachable_server: could not reach {url}"
        return "unreachable_server: could not reach the provider"
    return None


def _refused_key_cause(payload: Mapping[str, Any]) -> str | None:
    """The credential cause a flat terminal ended on, or ``None`` (OMN-27629).

    ``onex delegate --json`` prints the terminal flat, ending ``returned_to_caller``
    with the refusal only on the last attempt, so neither reader below saw a refused
    key and the test said "exited with status 1". Never the provider's own text.
    """
    attempts = [a for a in payload.get("attempts") or [] if isinstance(a, dict)]
    last = attempts[-1] if attempts else {}
    for cause in (
        payload.get("terminal_failure_cause"),
        payload.get("terminal_failure_reason"),
        last.get("failure_class"),
    ):
        if str(cause or "") in _CREDENTIAL_CAUSES:
            return str(cause)
    if last.get("http_status") in (401, 403):
        return "provider_auth_failed"
    return None


def _failure_reason(stdout: str, stderr: str, exit_code: int) -> str:
    flat = _flat_terminal_payload(stdout)
    if (typed := _typed_test_failure(flat)) is not None:
        return typed
    if (refused := _refused_key_cause(flat)) is not None:
        return f"{refused}: the provider refused the key"
    if (from_json := _json_failure_reason(_terminal_payload(stdout))) is not None:
        return from_json
    for line in reversed(stderr.splitlines()):
        if line.startswith("onex delegate failed: "):
            reason = line.removeprefix("onex delegate failed: ")
            return scrub_secrets(reason.split(" (run ", 1)[0].strip())
    for line in reversed(stdout.splitlines()):
        if not line.startswith("{"):
            continue
        try:
            attempts = (json.loads(line).get("result") or {}).get("attempts") or []
        except ValueError:
            continue
        for attempt in reversed(attempts):
            if attempt.get("error_message"):
                return scrub_secrets(str(attempt["error_message"]))[:300]
    return f"the test delegation exited with status {exit_code}"


#: OMN-21464. The typed classes that mean the provider throttled the call.
_THROTTLE_FAILURE_CLASSES = frozenset({"rate_limited"})
_THROTTLE_CAUSE_PREFIXES = ("rate_limited:", "provider_quota_exhausted:")
#: Typed causes that mean the provider refused the key; never a throttle.
_CREDENTIAL_CAUSES = frozenset({"provider_key_rejected", "provider_auth_failed"})


def _was_throttled(stdout: str, stderr: str) -> bool:
    """Whether the test delegation ended on a provider 429 (OMN-21464).

    Read from the typed class of the attempt the run ended on, never from the
    wording of a message. A run that carries a typed credential refusal was
    rejected by the provider and is never a throttle.
    """
    payload = _terminal_payload(stdout)
    if payload:
        cause = str(payload.get("terminal_failure_cause") or "")
        if cause in _CREDENTIAL_CAUSES:
            return False
        attempts = [a for a in payload.get("attempts") or [] if isinstance(a, dict)]
        failed = [a for a in attempts if a.get("failure_class")]
        if failed:
            return str(failed[-1]["failure_class"]) in _THROTTLE_FAILURE_CLASSES
        if cause:
            return f"{cause}:".startswith(_THROTTLE_CAUSE_PREFIXES)
    for line in reversed(stdout.splitlines()):
        if not line.startswith("{"):
            continue
        try:
            result = json.loads(line).get("result") or {}
        except ValueError:
            continue
        if not isinstance(result, dict):
            continue
        if result.get("credential_refusal"):
            return False
        attempts = [a for a in result.get("attempts") or [] if isinstance(a, dict)]
        failed = [a for a in attempts if a.get("failure_class")]
        if failed:
            return str(failed[-1]["failure_class"]) in _THROTTLE_FAILURE_CLASSES
    for line in reversed(stderr.splitlines()):
        if line.startswith("onex delegate failed: "):
            cause = line.removeprefix("onex delegate failed: ")
            return cause.startswith(_THROTTLE_CAUSE_PREFIXES)
    return False


def _read_receipt(path: Path) -> dict[str, object]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _receipt_from_json(stdout: str) -> dict[str, object]:
    """The run's ``receipt.json``, found from the run id in the stdout envelope.

    A failed ``--json`` run says no path on stderr, so the run folder is
    ``<state root>/runs/<run_id>``. The receipt there must name the same run the
    envelope did; anything else reads as no receipt.
    """
    envelope = delegate_envelope(stdout)
    if envelope is None:
        return {}
    try:
        from omnibase_infra.cli.receipt_mode import resolve_state_root

        root = resolve_state_root(None)
    except Exception:  # no resolvable state root names no receipt
        return {}
    return verified_receipt(envelope, root).receipt


def _receipt(stderr: str, stdout: str = "") -> dict[str, object]:
    if delegate_envelope(stdout) is not None:
        # The run printed its own envelope: its receipt is the only one that counts,
        # and a receipt that cannot be verified is not replaced by a second source.
        return _receipt_from_json(stdout)
    for token in reversed(stderr.split()):
        if token.endswith("/receipt.json"):
            return _read_receipt(Path(token))
    return {}


def _answer_ms(receipt: Mapping[str, object]) -> int | None:
    """The model's own answer time from a run receipt (``result.metrics.latency_ms``),
    not the whole run's; ``None`` when the receipt does not measure it."""
    found: object = receipt
    for key in ("receipt", "result", "metrics", "latency_ms"):
        found = found.get(key) if isinstance(found, Mapping) else None
    if isinstance(found, (int, float)) and not isinstance(found, bool) and found >= 1:
        return round(found)
    return None


def _text(value: object) -> str | None:
    return str(value) if value else None


#: The providers whose models the developer runs: no price, no key.
_LOCAL_PROVIDERS: tuple[ModelProvider, ...] = (LOCAL_URL_PROVIDER,)


def _manifest_price_per_1k(model: str) -> tuple[Decimal, Decimal] | None:
    """The pricing manifest's ``(input, output)`` USD per 1k tokens, or ``None``.

    ``None`` means the manifest does not name the model, or cannot be read; it
    never means free.
    """
    try:
        entry = ModelPricingTable.from_yaml().get_entry(model)
    except Exception:  # an unreadable manifest names no price
        return None
    if entry is None:
        return None
    return (
        Decimal(str(entry.input_cost_per_1k)),
        Decimal(str(entry.output_cost_per_1k)),
    )


def model_cost_class(provider: ModelProvider, model: str) -> ModelCostClass:
    """Whether ``model`` on ``provider`` is free, paid, or of unknown cost (OMN-23167).

    ``free``: a model the developer runs, an OpenRouter ``:free`` id, a model the
    catalogue tags free, a provider the catalogue bills as a free tier, or a
    declared price of zero. ``paid``: a price above zero in the provider's own kept
    list, whatever the name says (OMN-26688 AC20), or a declared price above zero, in
    the catalogue or the pricing manifest. A model with
    no price in the catalogue is ``unknown``, never ``free``.
    """
    from omnimarket.handlers.model_catalog import listed_as_paid

    if provider in _LOCAL_PROVIDERS:
        return "free"
    if listed_as_paid(provider, model):
        return "paid"
    if model.endswith(":free"):
        return "free"
    row = resolve_byok_provider_backend(provider)
    if row is None:
        return "unknown"
    if row.limit_model.billing == "free_tier" or any(
        "free" in preference.tags and preference.generation_of(model) is not None
        for preference in row.model_preference
    ):
        return "free"
    price = byok_declared_price_per_1m(row.endpoint_url, model)
    if price is None:
        # The pricing manifest names a model by its own id, per 1k tokens.
        price = _manifest_price_per_1k(model)
    if price is None:
        return "unknown"
    return "free" if price == (Decimal(0), Decimal(0)) else "paid"


class HandlerModelSetup:
    """Status and pinned test delegations for the models delegation can use."""

    def __init__(
        self,
        run_delegation: DelegateRunner | None = None,
        write_model_list: ModelListWriter | None = None,
        probe_url: LocalUrlProbe | None = None,
        *,
        read_only: bool = False,
    ) -> None:
        self._run_delegation = run_delegation or run_pinned_delegation
        self._write_model_list = write_model_list
        self._probe_url = probe_url or probe_local_url
        self._read_only = read_only

    def handle(self, request: ModelModelSetupRequest) -> ModelModelSetupResult:
        if self._read_only and request.operation != "status":
            raise ModelSetupRefusedError(
                "Read-only model observation accepts status only"
            )
        if request.operation == "status":
            selected = (
                (request.provider,)
                if request.provider
                else self._providers(include_retired=True)
            )
            statuses = [
                self._status(p, url=request.url, models=request.models)
                for p in selected
            ]
            # OMN-21346: the provider tried first is listed first.
            statuses.sort(key=lambda status: not status.tried_first)
            return ModelModelSetupResult(
                operation="status",
                providers=tuple(statuses),
                only=read_model_scope(),
            )
        if request.operation == "ladder":
            return ModelModelSetupResult(
                operation="ladder", ladder=self._ladder(), only=read_model_scope()
            )
        # OMN-21267: the developer's local-only or free-only rule.
        if request.operation == "set_only":
            if request.only is None:
                raise ModelSetupRefusedError("name the rule: local or free")
            write_model_scope(request.only)
            return ModelModelSetupResult(operation="set_only", only=request.only)
        if request.operation == "clear_only":
            clear_model_scope()
            return ModelModelSetupResult(operation="clear_only")
        if request.operation == "set_first":
            return self._set_first(request)
        if request.operation == "clear_first":
            clear_first_choice()
            return ModelModelSetupResult(operation="clear_first")
        if request.operation in ("reorder", "remove_model") and (
            request.provider == LOCAL_URL_PROVIDER
        ):
            return self._edit_local(request)
        if request.operation in (
            "add_models",
            "reorder",
            "remove_model",
            "replace_models",
        ):
            return self._edit_models(request)
        if request.operation == "default_model":
            return self._default_model(request)
        if request.operation == "add_local":
            return self._add_local(request)
        if request.operation == "remove_local":
            self._remove_local(request.models, request.url)
            return ModelModelSetupResult(operation="remove_local")
        if request.operation == "forget":
            if request.provider is not None:
                self._forget(request.provider)
            return ModelModelSetupResult(operation="forget")
        if request.models:
            provider = request.provider
            if provider is None or provider == LOCAL_URL_PROVIDER:
                raise ModelSetupRefusedError(
                    "A model-specific test requires a hosted provider."
                )
            saved = resolve_local_byok_credential_models(provider)
            if any(model not in saved for model in request.models):
                raise ModelSetupRefusedError("Choose a model saved for this provider.")
            return ModelModelSetupResult(
                operation="test",
                tests=tuple(
                    self._test(provider, model=model, primary=False)
                    for model in request.models
                ),
            )
        if request.provider is not None:
            providers: tuple[ModelProvider, ...] = (request.provider,)
        else:
            providers = tuple(p for p in self._providers() if self.is_set_up(p))
            if not self._local_url_entries() and not self._asks_settings_file():
                # AC189: no run asks one left in the settings file.
                providers = tuple(p for p in providers if p != LOCAL_URL_PROVIDER)
        # OMN-26620 AC97: each local model is routed by its own test, so a test
        # of Local runs them all; otherwise a skipped one could not come back.
        tests = tuple(
            result
            for p in providers
            for result in (
                self._test_each(p)
                if request.each_model or p == LOCAL_URL_PROVIDER
                else (self._test(p),)
            )
        )
        return ModelModelSetupResult(operation="test", tests=tests)

    # -- the order models are tried in ---------------------------------------

    def _ladder(self) -> tuple[ModelModelLadderEntry, ...]:
        """Every routable model in the order delegation tries it (OMN-23167).

        The model chosen with ``onex models first`` leads, then the local models
        (each server's, by URL) in the order declared, then each key's models in
        its own order. A key whose last test failed is not routed, so it is not
        listed; the model the rule ``only`` would skip is still listed, with its
        cost class.
        """
        providers = self._providers()
        statuses = {p: self._status(p) for p in providers}
        ordered: list[tuple[ModelProvider, str]] = []
        for provider in (
            *_LOCAL_PROVIDERS,
            *(p for p in providers if p not in _LOCAL_PROVIDERS),
        ):
            status = statuses[provider]
            if not status.set_up:
                continue
            if provider not in _LOCAL_PROVIDERS and local_byok_key_test_failed(
                provider
            ):
                continue
            # A provider that names no model is routed by its backend alone.
            names = status.models or (self.backend_for(provider) or provider,)
            if provider == LOCAL_URL_PROVIDER and status.local_models:
                # OMN-26620 AC97: a local model that failed its test is not routed.
                names = tuple(
                    local.model
                    for local in status.local_models
                    if local.kept_in is None
                    and not local_model_test_failed(
                        local.base_url,
                        local.model,
                        last_test=local.last_test.model_dump()
                        if local.last_test
                        else None,
                    )
                )
            ordered.extend((provider, name) for name in names)
        # OMN-26620 AC189: a run asks one of the settings file's models, and none
        # after it, so all of them are first.
        kept = [
            local.model
            for local in statuses[LOCAL_URL_PROVIDER].local_models
            if local.kept_in and not local.not_used
        ]
        ordered.extend((LOCAL_URL_PROVIDER, model) for model in kept)
        first = next(
            (
                (s.provider, s.first_model)
                for s in statuses.values()
                if s.tried_first and s.first_model
            ),
            None,
        )
        if first is not None and first in ordered:
            ordered.remove(first)
            ordered.insert(0, first)
        return tuple(
            ModelModelLadderEntry(
                position=1 if kept else index,
                provider=provider,
                model=model,
                cost_class=model_cost_class(provider, model),
            )
            for index, (provider, model) in enumerate(ordered, start=1)
        )

    # -- the model onboarding registers ------------------------------------

    def _default_model(self, request: ModelModelSetupRequest) -> ModelModelSetupResult:
        """The provider's default model: environment, overlay, else the contract's; stores nothing."""
        provider = request.provider
        if provider not in _DEFAULT_MODEL_ENV:
            raise ModelSetupRefusedError(
                "only a provider where you choose the model has a default declared "
                f"({', '.join(sorted(_DEFAULT_MODEL_ENV))}); name one of them"
            )
        setting = f"{provider}_default_model"
        try:
            model = resolve_setting(
                DEFAULT_MODEL_NODE,
                setting,
                fields=_DEFAULT_MODEL_FIELDS,
                env_vars=(_DEFAULT_MODEL_ENV[provider],),
            )
        except NodeOverlayError as error:
            raw = str(error)

            def refusal() -> ModelSetupRefusedError:
                # Logged only when the refusal is raised: an absent overlay that the
                # packaged default answers is not a failure (review W3-1).
                return _refused(
                    "model_setup_default_unavailable",
                    raw,
                    provider=provider,
                    setting=setting,
                    node=DEFAULT_MODEL_NODE,
                    env=_DEFAULT_MODEL_ENV[provider],
                )

            # Only an absent value falls back to the packaged default: an overlay
            # that is present but broken is refused, never read as absent.
            try:
                load_node_overlay(DEFAULT_MODEL_NODE, fields=_DEFAULT_MODEL_FIELDS)
            except NodeOverlayError:
                raise refusal() from None
            model = packaged_default(setting)
            if not model:
                raise refusal() from None
        return ModelModelSetupResult(operation="default_model", models=(model,))

    # -- the ordered models of a stored key --------------------------------

    def _edit_models(self, request: ModelModelSetupRequest) -> ModelModelSetupResult:
        """Compute the key's next list and hand the write to the local secret store."""
        provider = request.provider
        if provider is None:
            raise ModelSetupRefusedError(
                "name a provider that holds a key: gemini, openrouter, openai, "
                "anthropic or glm"
            )
        stored = resolve_local_byok_credential_models(provider)
        if provider not in registered_local_byok_providers():
            raise ModelSetupRefusedError(
                f"no {provider} key is stored; add one with: onex models add {provider}"
            )
        asked = request.models
        if not asked:
            raise ModelSetupRefusedError("name at least one model")
        if len(set(asked)) != len(asked):
            raise ModelSetupRefusedError("a model is named twice")
        if request.operation == "add_models":
            already = [model for model in asked if model in stored]
            if already:
                raise ModelSetupRefusedError(
                    f"{', '.join(already)} is already in your {provider} list: "
                    f"{', '.join(stored)}"
                )
            wanted = (*stored, *asked)
        elif request.operation == "replace_models":
            wanted = asked
        elif request.operation == "reorder":
            if set(asked) != set(stored):
                raise ModelSetupRefusedError(
                    "reorder names exactly the models your "
                    f"{provider} list holds ({', '.join(stored) or 'none'}), "
                    "each once; add or remove models with their own commands"
                )
            wanted = asked
        else:
            missing = [model for model in asked if model not in stored]
            if missing:
                raise ModelSetupRefusedError(
                    f"{', '.join(missing)} is not in your {provider} list: "
                    f"{', '.join(stored) or 'empty'}"
                )
            wanted = tuple(model for model in stored if model not in asked)
            if not wanted:
                raise ModelSetupRefusedError(
                    f"that would leave your {provider} key with no model; add the "
                    f"one you want first, or delete the key with: onex models "
                    f"remove {provider}"
                )
        if self._write_model_list is None:
            raise ModelSetupRefusedError(
                "no writer for the model list was given; the list is stored by "
                "the local secret store, which the onex models command passes in"
            )
        chosen = read_first_choice() if request.operation == "replace_models" else None
        if chosen is None or chosen[0] != provider:
            models = self._write_model_list(provider, wanted)
        elif chosen[1] not in stored:
            # It no longer counted, and must not count again when its model comes back.
            clear_first_choice()
            models = self._write_model_list(provider, wanted)
        else:
            # The new list says what is tried first, not a choice made from the old one.
            write_first_choice(provider, wanted[0])
            try:
                models = self._write_model_list(provider, wanted)
            except BaseException:
                write_first_choice(*chosen)
                raise
        return ModelModelSetupResult(operation=request.operation, models=models)

    # -- the model delegation tries first (OMN-21346) -----------------------

    def _set_first(self, request: ModelModelSetupRequest) -> ModelModelSetupResult:
        """Move the chosen model to the front of its list and record it as the choice."""
        provider = request.provider
        if provider is None:
            raise ModelSetupRefusedError("name the provider whose model is tried first")
        if request.url is not None and provider != LOCAL_URL_PROVIDER:
            raise ModelSetupRefusedError(
                "--url names a local model's server; other providers take no URL"
            )
        if not self.is_set_up(provider):
            how = (
                _LOCAL_ADD_HOW
                if provider == LOCAL_URL_PROVIDER
                else f"Add it with: onex models add {provider}"
            )
            raise ModelSetupRefusedError(f"{provider} is not set up. {how}")
        if len(request.models) > 1:
            raise ModelSetupRefusedError("name one model to try first")
        if provider == LOCAL_URL_PROVIDER:
            return self._set_first_local(request)
        stored = self._status(provider).models
        if not stored:
            raise ModelSetupRefusedError(
                f"{provider} keeps no list of models to choose from; choose a "
                "key's model or a local model by URL"
            )
        model = request.models[0] if request.models else stored[0]
        if model not in stored:
            raise ModelSetupRefusedError(
                f"{model} is not in your {provider} list: {', '.join(stored)}"
            )
        if model != stored[0]:
            ordered = (model, *(m for m in stored if m != model))
            self.handle(
                ModelModelSetupRequest(
                    operation="reorder", provider=provider, models=ordered
                )
            )
        write_first_choice(provider, model)
        return ModelModelSetupResult(
            operation="set_first", models=self._status(provider).models
        )

    def _set_first_local(
        self, request: ModelModelSetupRequest
    ) -> ModelModelSetupResult:
        """Move one local server's model to the front and record it, with its URL.

        OMN-23413: the entry is found by name and, when two servers run the
        name, by URL; it moves as one entry, so the other server stays declared.
        """
        self._refuse_kept(
            [(request.models[0] if request.models else None, request.url)]
        )
        entries = self._local_url_entries()
        if request.models:
            chosen = local_named(entries, request.models[0], request.url)
        elif request.url is not None:
            raise ModelSetupRefusedError("name the model to try first on that server")
        else:
            chosen = entries[0]
        ordered = [chosen, *(e for e in entries if e is not chosen)]
        if ordered != entries:
            text, before = self._overlay_text()
            self._write_overlay(
                before, _with_local_urls(_without_local_url(text), ordered), ordered
            )
        write_first_choice(
            LOCAL_URL_PROVIDER, str(chosen["model_name"]), _entry_base(chosen)
        )
        return ModelModelSetupResult(
            operation="set_first", models=self._status(LOCAL_URL_PROVIDER).models
        )

    # -- a local model server by URL (OMN-21162) ---------------------------

    def _add_local(self, request: ModelModelSetupRequest) -> ModelModelSetupResult:
        """Check the URL answers, then declare each model after the local ones there.

        OMN-21211: the local models are an ordered list, first tried first. A
        model already declared at this URL keeps its place; every other one is
        added after the last, as its own backend. Each named model is then
        tested with one delegation pinned to its backend.
        """
        if request.url is None or not request.url.strip():
            raise LocalModelUrlRefusedError(
                "name the server's URL with --url, such as http://<host>:<port>"
            )
        models = tuple(model.strip() for model in request.models)
        if not models or not all(models):
            raise ModelSetupRefusedError(
                "name each model the server runs with --model, first tried first"
            )
        if len(set(models)) != len(models):
            raise ModelSetupRefusedError("a model is named twice. Nothing was changed")
        base = local_base_url(request.url)
        endpoint = f"{base}/v1/chat/completions"
        models_reason = self._probe_url(base)
        entries = [dict(entry) for entry in self._local_url_entries()]
        named: list[dict[str, object]] = []
        for model in models:
            entry = next(
                (
                    e
                    for e in entries
                    if e.get("endpoint_url") == endpoint
                    and e.get("model_name") == model
                ),
                None,
            )
            if entry is None:
                entry = {
                    "backend_id": _free_local_url_id(entries),
                    "endpoint_url": endpoint,
                    "model_name": model,
                    **_LOCAL_URL_DEFAULTS,
                }
                entries.append(entry)
            named.append(entry)
        existed = self.overrides_path().exists()
        text, before = self._overlay_text()
        earlier_results = self._read_results()
        self._write_overlay(
            before, _with_local_urls(_without_local_url(text), entries), entries
        )
        # One pinned delegation per named model: the test, and for a server that
        # listed no models, the chat request that decides whether it is kept.
        results = tuple(
            self._test(
                LOCAL_URL_PROVIDER,
                backend_id=str(entry["backend_id"]),
                chosen=str(entry["model_name"]),
            )
            for entry in named
        )
        # OMN-26620 AC52: a model that does not pass its first test is not saved.
        # A throttled test is no verdict (OMN-21464), unless the server also
        # listed no models and so nothing shows it is a model server at all.
        refused = ("failed",) if models_reason is None else ("failed", "throttled")
        failed = next((r for r in results if r.status in refused), None)
        if failed is not None:
            self._restore_overlay(text if existed else None)
            with _proof_lock(self._results_path()):
                results_now = self._read_results()
                ids = [str(e["backend_id"]) for e in named]
                for key in (
                    LOCAL_URL_PROVIDER,
                    *(f"local:{i}" for i in ids),
                    *(f"tried:{LOCAL_URL_PROVIDER}:{i}" for i in ids),
                ):
                    if key in earlier_results:
                        results_now[key] = earlier_results[key]
                    else:
                        results_now.pop(key, None)
                self._write_results(results_now)
        if failed is not None and models_reason is not None:
            said = plain_failure(
                failed.reason,
                label="Local Provider",
                local=True,
                endpoint=endpoint,
                headline=True,
                then="add it again",
            )
            # A silent server's sentence is whole; other causes name the URL.
            if not said.startswith("No model answered:"):
                said = (
                    f"{base} does not answer an OpenAI-compatible models or chat "
                    f"request: {said}."
                )
            raise LocalModelUrlRefusedError(
                f"{said} Nothing was changed",
                detail=f"GET /v1/models: {models_reason}; chat: {failed.reason}",
            )
        return ModelModelSetupResult(
            operation="add_local", models=models, tests=results
        )

    def _restore_overlay(self, text: str | None) -> None:
        """Put the overlay back as it was before a refused add; ``None``: there was none."""
        path = self.overrides_path()
        try:
            if text is None:
                path.unlink(missing_ok=True)
                return
            tmp = path.with_suffix(".tmp")
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(path)
        except OSError as error:
            raise _refused(
                "model_setup_overlay_unwritable",
                f"{type(error).__name__}: {error}",
                file=shown_path(path),
            ) from None

    def _remove_local(
        self, models: tuple[str, ...] = (), url: str | None = None
    ) -> None:
        """Take the local models out of the overlay, or only ``models``; keep every other entry.

        OMN-23413: with ``url``, only that server's entries go (all of them when
        no model is named); a model two servers run is refused without it.
        """
        self._refuse_kept([(model, url) for model in models] or [(None, url)])
        entries = self._local_url_entries()
        if not entries:
            raise ModelSetupRefusedError("no local model URL is set up")
        if models:
            gone = [local_named(entries, model, url) for model in models]
        elif url is not None:
            base = local_base_url(url)
            gone = [entry for entry in entries if _entry_base(entry) == base]
            if not gone:
                raise ModelSetupRefusedError(
                    f"no local model runs on {base}: "
                    f"{', '.join(spelled_local_models(entries))}"
                )
        else:
            gone = entries
        kept = [entry for entry in entries if all(entry is not g for g in gone)]
        text, before = self._overlay_text()
        self._write_overlay(
            before, _with_local_urls(_without_local_url(text), kept), kept
        )
        if not kept:
            self._forget(LOCAL_URL_PROVIDER)

    def _edit_local(self, request: ModelModelSetupRequest) -> ModelModelSetupResult:
        """Reorder the local models, or remove some of them (OMN-21211)."""
        asked = request.models
        self._refuse_kept(
            [
                (model, url or request.url)
                for model, url in map(split_local_model, asked)
            ]
            or [(None, request.url)]
        )
        entries = self._local_url_entries()
        if not entries:
            raise ModelSetupRefusedError(
                f"no local model URL is set up. {_LOCAL_ADD_HOW}"
            )
        if request.operation == "remove_model":
            self._remove_local(asked, request.url)
        else:
            # OMN-23413: each token names one entry, as MODEL or, for a model two
            # servers run, MODEL@URL; together they name every entry once.
            refused = ModelSetupRefusedError(
                "reorder names exactly your local models "
                f"({', '.join(spelled_local_models(entries))}), each once; add or "
                "remove models with their own commands"
            )
            try:
                ordered = [local_named(entries, *split_local_model(t)) for t in asked]
            except ModelSetupRefusedError:
                raise refused from None
            if len(ordered) != len(entries) or any(
                sum(o is e for o in ordered) != 1 for e in entries
            ):
                raise refused
            text, before = self._overlay_text()
            self._write_overlay(
                before, _with_local_urls(_without_local_url(text), ordered), ordered
            )
        return ModelModelSetupResult(
            operation=request.operation,
            models=tuple(str(e["model_name"]) for e in self._local_url_entries()),
        )

    def _overlay_text(self) -> tuple[str, dict[str, Any]]:
        """The overlay's text and its mapping; refused if it cannot be read."""
        path = self.overrides_path()
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return "", {}
        except OSError as error:
            raise _refused(
                "model_setup_overlay_unreadable",
                f"cannot read {path}: {error}",
                file=shown_path(path),
            ) from None
        try:
            data = yaml.safe_load(text) or {}
        except yaml.YAMLError as error:
            raise _refused(
                "model_setup_overlay_invalid",
                f"{path} is not valid YAML: {error}",
                file=shown_path(path),
            ) from None
        if not isinstance(data, dict):
            raise _refused(
                "model_setup_overlay_invalid",
                f"{path} is not a mapping",
                file=shown_path(path),
            )
        return text, data

    def _write_overlay(
        self,
        before: dict[str, Any],
        text: str,
        entries: Sequence[dict[str, object]],
    ) -> None:
        """Write ``text``, checked to hold exactly ``before`` with only the local
        models replaced by ``entries``, in order (or dropped). Every other line
        stays as it was, so the files onboarding writes and reads with sed keep
        their shape."""
        others = [
            backend
            for backend in before.get("backends") or []
            if not (
                isinstance(backend, dict)
                and is_local_url_backend(backend.get("backend_id"))
            )
        ]
        expected = {**before, "backends": [*others, *entries]}
        written = yaml.safe_load(text) or {}
        # An emptied ``backends:`` reads back as null; it holds nothing either way.
        if isinstance(written, dict) and written.get("backends") is None:
            written["backends"] = []
        if not expected["backends"] and "backends" not in before:
            expected.pop("backends")
            written.pop("backends", None)
        if written != expected:
            raise _refused(
                "model_setup_overlay_edit_by_hand",
                f"the edit to {self.overrides_path()} would change its other entries",
                file=shown_path(self.overrides_path()),
            )
        self._refuse_unread_overlay()
        path = self.overrides_path()
        from omnimarket.handlers.private_files import (
            private_write_text,
        )  # A23 f10 item 5

        try:
            private_write_text(path, text)
        except OSError as error:
            raise _refused(
                "model_setup_overlay_unwritable",
                f"{type(error).__name__}: {error}",
                file=shown_path(path),
            ) from None

    def _local_url_entry(self) -> dict[str, Any] | None:
        """The first local model, the one tried first."""
        entries = self._local_entries_in_use()
        return entries[0] if entries else None

    def _local_entries_in_use(self) -> list[dict[str, Any]]:
        """The local models added in onex or, with none, those of the settings file:
        a run asks one of them, by the kind of task (OMN-26620 AC189)."""
        return self._local_url_entries() or self._kept_entries()

    def _local_url_entries(self) -> list[dict[str, Any]]:
        """The local models added in onex, first tried first (OMN-21211)."""
        return local_url_entries(self.overrides_path())

    def _kept_entries(self) -> list[dict[str, Any]]:
        """The local models written in the settings file, not added in onex
        (OMN-26620 AC189): shown, never changed. One that was also added in
        onex is that one."""
        own = {
            (entry["model_name"], entry["endpoint_url"])
            for entry in self._local_url_entries()
        }
        return [
            entry
            for entry in hand_written_models(self.overrides_path())
            if (entry["model_name"], entry["endpoint_url"]) not in own
        ]

    def _asks_settings_file(self) -> bool:
        """Whether a run asks a model of the settings file (OMN-26620 AC189).

        It does only while nothing added in onex can answer: no local model (one
        whose test failed keeps the run for itself), no named connection, and no
        key but those whose last test failed. Routing decides the same from
        ``selected_model_routes``.
        """
        return not (
            self._local_url_entries()
            or read_named_connections()
            or any(
                self.is_set_up(p) and not local_byok_key_test_failed(p)
                for p in self._providers()
                if p not in _LOCAL_PROVIDERS
            )
        )

    def _refuse_kept(self, asked: Iterable[tuple[str | None, str | None]]) -> None:
        """Refuse an edit when what it names is only in the settings file.

        ``asked`` holds each (model, server) the command named; ``None`` is any.
        """
        own, kept = self._local_url_entries(), self._kept_entries()
        for model, url in asked:
            base = None if url is None else local_base_url(url)
            if any(_named_by(entry, model, base) for entry in own):
                continue
            for entry in kept:
                if _named_by(entry, model, base):
                    raise ModelSetupRefusedError(
                        say(
                            "local_kept_edit",
                            model=entry["model_name"],
                            file=shown_path(self.overrides_path()),
                        )
                    )

    # -- where things live -------------------------------------------------

    @staticmethod
    def _state_dir() -> Path:
        return default_evidence_db_path().parent

    def _results_path(self) -> Path:
        # OMN-21259: the routes read the same record to skip a key that failed.
        return local_model_tests_path()

    def overrides_path(self) -> Path:
        """The local routes overlay a Local Model is declared in.

        OMN-26867: the file the test's resolver reads, through the same seam
        (``resolve_bifrost_path_binding``): the ``BIFROST_OVERLAY_PATH`` binding
        when one is set, else the install's own overlay beside its store. Setup
        and test must never name two files.
        """
        bound = resolve_bifrost_path_binding().overlay_path
        if bound is not None:
            return bound
        return self._state_dir() / "bifrost_overrides.yaml"

    def _refuse_unread_overlay(self) -> None:
        """Refuse a write the test's resolver would not read (OMN-26867).

        A bound contract with no bound overlay merges no file overlay at all, so
        a model written to the default path would be "added" yet never called.
        """
        binding = resolve_bifrost_path_binding()
        if binding.contract_path is not None and binding.overlay_path is None:
            raise _refused(
                "model_setup_overlay_unbound",
                f"contract bound without an overlay; would write {self.overrides_path()}",
                file=shown_path(self.overrides_path()),
            )

    # -- set up? -----------------------------------------------------------

    def _providers(self, *, include_retired: bool = False) -> tuple[ModelProvider, ...]:
        """Declared providers, then listed or retired providers with saved keys.

        OMN-26688: a provider on the shipped list is shown and tested once its key
        is stored, so a status read lists what the developer set up, never all of
        the list.
        """
        registered = (
            credential_read_adapter.registered_providers()
            if self._read_only
            else registered_local_byok_providers()
        )
        # Saved keys belong in status, never in the ladder or an automatic test.
        listed = load_byok_catalog_providers()
        saved = (
            p
            for p in registered
            if p in listed or (include_retired and p in RETIRED_PROVIDERS)
        )
        return (
            *PROVIDERS,
            *sorted(p for p in saved if p not in PROVIDERS),
        )

    def is_set_up(self, provider: ModelProvider) -> bool:
        if provider == LOCAL_URL_PROVIDER:
            return self._local_url_entry() is not None
        if self._read_only:
            return provider in credential_read_adapter.registered_providers()
        return provider in registered_local_byok_providers()

    @staticmethod
    def backend_for(provider: ModelProvider) -> str | None:
        if provider == LOCAL_URL_PROVIDER:
            return LOCAL_URL_BACKEND
        backend = resolve_byok_provider_backend(provider)
        return backend.backend_id if backend is not None else None

    # -- the recorded results ----------------------------------------------

    def _read_results(self) -> dict[str, object]:
        try:
            data = json.loads(self._results_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _write_results(self, results: dict[str, object]) -> None:
        path = self._results_path()
        from omnimarket.handlers.private_files import (
            private_write_text,
        )  # A23 f10 item 5

        private_write_text(path, json.dumps(results, indent=2, sort_keys=True))

    @staticmethod
    def connection_tests(
        connection_id: str, *, db_path: Path | None = None
    ) -> tuple[ModelModelTestResult, ...]:
        """Read named endpoint proofs through the existing model-test record."""
        try:
            data = json.loads(local_model_tests_path(db_path).read_text())
            rows = data.get("connection:" + connection_id, [])
            return tuple(ModelModelTestResult.model_validate(row) for row in rows)
        except (OSError, ValueError, TypeError, AttributeError):
            return ()

    def test_backend(
        self,
        connection_id: str,
        backend_id: str,
        model: str,
        endpoint: str,
        *,
        db_path: Path | None = None,
    ) -> ModelModelTestResult:
        """Run the same pinned delegation and verify its actual route and receipt."""
        from omnimarket.nodes.node_model_setup_effect.connection_storage import (
            read_named_connections,
        )
        from omnimarket.nodes.node_model_setup_effect.models.model_endpoint_connection import (
            ModelEndpointConnection,
        )

        configured = next(
            (
                row
                for row in read_named_connections(db_path=db_path)
                if row["connection_id"] == connection_id
            ),
            None,
        )
        if configured is None:
            raise ValueError("The named connection is not configured")
        connection = ModelEndpointConnection.model_validate(configured)
        if (
            model not in connection.models
            or backend_id != connection.backend_id(model)
            or endpoint != connection.url + "/v1/chat/completions"
        ):
            raise ValueError("The pinned test does not match the named connection")
        code, stdout, stderr = self._run_delegation(backend_id)
        receipt = _receipt(stderr, stdout)
        passed = (
            code == 0
            and receipt.get("status") == "success"
            and receipt.get("backend_id") == backend_id
            and receipt.get("model") == model
            and receipt.get("endpoint") == endpoint
        )
        result = ModelModelTestResult(
            provider="openai_compatible" if connection.secret_ref else "local",
            status="passed" if passed else "failed",
            tested_at=datetime.now(UTC).isoformat(timespec="seconds"),
            backend_id=backend_id,
            model=model,
            endpoint=endpoint,
            duration_ms=_answer_ms(receipt) if passed else None,
            reason=None
            if passed
            else (
                "The receipt does not match the selected backend, model and endpoint"
                if code == 0
                else _failure_reason(stdout, stderr, code)
            ),
        )
        path = local_model_tests_path(db_path)
        with _proof_lock(path):
            try:
                data = json.loads(path.read_text())
                if not isinstance(data, dict):
                    raise ValueError("Invalid model proof record")
            except FileNotFoundError:
                data = {}
            key = "connection:" + connection_id
            rows = [
                row
                for row in data.get(key, [])
                if isinstance(row, dict) and row.get("backend_id") != backend_id
            ]
            data[key] = [*rows, result.model_dump(mode="json")]
            from omnimarket.handlers.private_files import (
                private_write_text,
            )  # A23 f10 item 5

            private_write_text(path, json.dumps(data, indent=2, sort_keys=True))
        return result

    def provider_results(self, provider: str) -> dict[str, object]:
        """``provider``'s recorded tests, to be put back if an add is not kept."""
        of_models = (f"model:{provider}:", f"tried:{provider}:")
        return {
            key: value
            for key, value in self._read_results().items()
            if key == provider or key.startswith(of_models)
        }

    def put_provider_results(self, provider: str, saved: dict[str, object]) -> None:
        with _proof_lock(self._results_path()):
            self._forget_unlocked(provider, saved)

    def _forget_unlocked(self, provider: str, put: dict[str, object]) -> None:
        results = self._read_results()
        of_models = (f"model:{provider}:", f"tried:{provider}:")
        kept = {
            key: value
            for key, value in results.items()
            if key != provider and not key.startswith(of_models)
        } | put
        if kept != results:
            self._write_results(kept)

    def _forget(self, provider: ModelProvider) -> None:
        self.put_provider_results(provider, {})

    def _status(
        self,
        provider: ModelProvider,
        *,
        url: str | None = None,
        models: tuple[str, ...] = (),
    ) -> ModelModelStatus:
        result_key = str(provider)
        local_entries: list[dict[str, Any]] = []
        kept: list[dict[str, Any]] = []
        if provider == LOCAL_URL_PROVIDER:
            local_entries = self._local_url_entries()
            kept = [] if url else self._kept_entries()
            set_up = bool(local_entries or kept)
        else:
            set_up = self.is_set_up(provider)
        wanted: dict[str, Any] | None = None
        if provider == LOCAL_URL_PROVIDER and url:
            endpoint = f"{local_base_url(url)}/v1/chat/completions"
            local_entries = [
                entry
                for entry in local_entries
                if entry.get("endpoint_url") == endpoint
            ]
            set_up = bool(local_entries)
            wanted = next(
                (
                    entry
                    for entry in local_entries
                    if not models or entry.get("model_name") == models[0]
                ),
                None,
            )
            if wanted:
                result_key = f"local:{wanted['backend_id']}"
        results = self._read_results() if set_up else {}
        recorded = results.get(result_key)
        last = _recorded_test(recorded)
        # One for each entry: two blocks of an edited file can share an id.
        own_tests = [
            _own_test(e, results.get(f"local:{e['backend_id']}"))
            for e in (*local_entries, *kept)
        ]
        if provider == LOCAL_URL_PROVIDER:
            models = tuple(str(e["model_name"]) for e in local_entries or kept)
            if wanted:  # the one model asked for
                last = _own_test(wanted, recorded)
            else:
                # The first model's test or, when it has none (OMN-26620 AC182),
                # another model's: a failure before a pass. The provider's record
                # was kept for the model that was first then: it speaks only for
                # a model with no record of its own (AC185). None of those in the
                # settings file goes before another (AC189).
                tests = [
                    own or _own_test(e, recorded)
                    for e, own in zip(local_entries or kept, own_tests, strict=False)
                ]
                lead = 1 if local_entries else 0
                ranked = sorted(
                    (test for test in tests[lead:] if test),
                    key=lambda test: test.status != "failed",
                )
                last = next(filter(None, (*tests[:lead], *ranked)), None)
        else:
            read_models = (
                credential_read_adapter.credential_models
                if self._read_only
                else resolve_local_byok_credential_models
            )
            models = read_models(provider) if set_up else ()
        # OMN-21346: the choice counts only while it still routes: its model is
        # still in the list, and a key's last test did not fail.
        choice = read_first_choice()
        # OMN-23413: a local choice names its server; it counts only while that
        # server still runs the model.
        first_url = read_first_choice_url() if provider == LOCAL_URL_PROVIDER else None
        tried_first = (
            choice is not None
            and choice[0] == provider
            and choice[1] in models
            and (
                first_url is None
                or any(
                    e.get("model_name") == choice[1] and _entry_base(e) == first_url
                    for e in local_entries
                )
            )
            # OMN-26620 AC97: nor does a local choice whose own test failed.
            and not (
                provider == LOCAL_URL_PROVIDER
                and all(
                    local_model_test_failed(
                        str(e.get("endpoint_url")),
                        choice[1],
                        last_test=self._read_results().get(f"local:{e['backend_id']}"),
                    )
                    for e in local_entries
                    if e.get("model_name") == choice[1]
                    and (first_url is None or _entry_base(e) == first_url)
                )
            )
            and not (
                provider != LOCAL_URL_PROVIDER and local_byok_key_test_failed(provider)
            )
        )
        kept_asked = bool(kept) and self._asks_settings_file()
        return ModelModelStatus(
            provider=provider,
            set_up=set_up,
            last_test=last,
            models=models,
            tried_first=tried_first,
            first_model=choice[1] if tried_first and choice is not None else None,
            first_url=first_url if tried_first else None,
            model_tests=tuple(
                test
                for model in models
                if provider != LOCAL_URL_PROVIDER
                and (test := _recorded_test(results.get(f"model:{provider}:{model}")))
            ),
            local_models=tuple(
                ModelModelLocalModel(
                    model=str(e["model_name"]),
                    base_url=_entry_base(e),
                    backend_id=str(e["backend_id"]),
                    last_test=own,
                    kept_in=file,
                    not_used=file is not None and not kept_asked,
                )
                for (e, file), own in zip(
                    (
                        *((e, None) for e in local_entries),
                        *((e, shown_path(self.overrides_path())) for e in kept),
                    ),
                    own_tests,
                    strict=True,
                )
                if e.get("endpoint_url")
            ),
        )

    # -- the test ----------------------------------------------------------

    def _chosen_model(self, provider: ModelProvider) -> str | None:
        """The model the customer chose for ``provider``'s key, if its row asks them.

        OMN-20844. ``None`` for a provider whose catalogue row picks the model
        (the stored model there can move on a re-aim) and for no stored model.
        A local URL's model is the one stored with it (OMN-21162).
        """
        if provider == LOCAL_URL_PROVIDER:
            entry = self._local_url_entry()
            return str(entry["model_name"]) if entry is not None else None
        row = resolve_byok_provider_backend(provider)
        if row is None or not row.customer_chooses_model:
            return None
        return resolve_local_byok_credential_model(provider)

    @staticmethod
    def _stored_model(provider: ModelProvider) -> str | None:
        if provider == LOCAL_URL_PROVIDER:
            return None
        return resolve_local_byok_credential_model(provider)

    def _test_each(self, provider: ModelProvider) -> tuple[ModelModelTestResult, ...]:
        """One pinned delegation for every model of ``provider`` (OMN-26620 AC68).

        The first model's result stays the provider's own record, which routing
        reads; every model's is kept under its own name.
        """
        if provider == LOCAL_URL_PROVIDER:
            entries = self._local_entries_in_use()
            if entries:
                return tuple(
                    self._test(
                        provider,
                        backend_id=str(entry["backend_id"]),
                        chosen=str(entry["model_name"]),
                    )
                    for entry in entries
                )
        stored = (
            resolve_local_byok_credential_models(provider)
            if provider != LOCAL_URL_PROVIDER and self.is_set_up(provider)
            else ()
        )
        if len(stored) < 2:
            return (self._test(provider),)
        return tuple(
            self._test(provider, model=model, primary=at == 0)
            for at, model in enumerate(stored)
        )

    def _test(
        self,
        provider: ModelProvider,
        *,
        backend_id: str | None = None,
        chosen: str | None = None,
        model: str | None = None,
        primary: bool = True,
    ) -> ModelModelTestResult:
        """One delegation pinned to ``provider``'s backend, or to ``backend_id``.

        ``backend_id`` and ``chosen`` name one local model other than the first
        (OMN-21211); the result recorded for ``provider`` is the first model's.
        ``model`` names one stored model of a key, which must answer on its own
        backend; with ``primary`` False its result is kept for that model alone.
        """
        now = datetime.now(UTC).isoformat(timespec="seconds")
        first = backend_id is None
        if backend_id is None and provider == LOCAL_URL_PROVIDER:
            entry = self._local_url_entry()
            backend_id = str(entry["backend_id"]) if entry is not None else None
        if backend_id is None:
            backend_id = self.backend_for(provider)
        if backend_id is None:
            return ModelModelTestResult(
                provider=provider,
                status="failed",
                tested_at=now,
                reason=f"this onex does not route a {provider} key yet",
            )
        if not self.is_set_up(provider):
            return ModelModelTestResult(
                provider=provider, status="not_set_up", tested_at=now
            )
        if model is None:
            exit_code, stdout, stderr = self._run_delegation(backend_id)
        else:
            chosen = model
            exit_code, stdout, stderr = self._run_delegation(backend_id, model=model)
        retried: str | None = None
        every_throttled: tuple[str, ...] = ()
        if (
            first
            and model is None
            and provider != LOCAL_URL_PROVIDER
            and exit_code != 0
            and _was_throttled(stdout, stderr)
        ):
            # OMN-21480: a 429 on one model says nothing about the next one in
            # the key's own stored order, so try each in turn.
            stored = resolve_local_byok_credential_models(provider)
            every_throttled = stored
            for nxt in stored[1:]:
                exit_code, stdout, stderr = self._run_delegation(backend_id, model=nxt)
                retried = nxt
                if not (exit_code != 0 and _was_throttled(stdout, stderr)):
                    every_throttled = ()
                    break
        receipt = _receipt(stderr, stdout)
        answered = receipt.get("backend_id")
        if chosen is None:
            chosen = self._chosen_model(provider)
            if retried is not None and chosen is not None:
                chosen = retried
        tested = chosen or retried or self._stored_model(provider)
        answered_model = _text(receipt.get("model"))
        # OMN-26620 AC111: a router answers from the model OpenRouter picks; the
        # test passes for the router and names the model that answered.
        router = tested is not None and is_openrouter_router(tested)
        router_answer = (
            answered_model
            if router and answered_model is not None and answered_model != tested
            else None
        )
        if (
            exit_code == 0
            and receipt.get("status") == "success"
            and answered == backend_id
            and chosen is not None
            and answered_model != chosen
            and not router
        ):
            # OMN-20844: the customer chose this model, so an answer on any
            # other model is not a pass for their choice.
            result = ModelModelTestResult(
                provider=provider,
                status="failed",
                tested_at=now,
                backend_id=backend_id,
                model=chosen,
                reason=f"answered on {answered_model}, not your chosen model {chosen}",
            )
        elif (
            exit_code == 0
            and receipt.get("status") == "success"
            and answered == backend_id
        ):
            result = ModelModelTestResult(
                provider=provider,
                status="passed",
                tested_at=now,
                backend_id=backend_id,
                model=tested if router else _text(receipt.get("model")),
                endpoint=_text(receipt.get("endpoint")),
                duration_ms=_answer_ms(receipt),
                answered_by=router_answer,
            )
        else:
            reason = _failure_reason(stdout, stderr, exit_code)
            if exit_code == 0 and answered not in (None, backend_id):
                reason = f"answered by {answered}, not {backend_id}"
            elif exit_code != 0 and _was_throttled(stdout, stderr):
                # OMN-21464: a 429 is the provider's or the model's condition,
                # not the key's. It is no verdict, so the earlier one stands.
                if len(every_throttled) > 1:
                    reason = (
                        "every stored model is throttled upstream (HTTP 429): "
                        f"{', '.join(every_throttled)}; {reason}"
                    )
                self._record_attempt(provider, backend_id, tested, now)
                return ModelModelTestResult(
                    provider=provider,
                    status="throttled",
                    tested_at=now,
                    backend_id=backend_id,
                    model=tested,
                    reason=reason,
                )
            # OMN-21259: name the model that failed, so the developer knows
            # which of the key's models to fix or replace.
            result = ModelModelTestResult(
                provider=provider,
                status="failed",
                tested_at=now,
                backend_id=backend_id,
                model=tested,
                reason=reason,
            )
        if provider == LOCAL_URL_PROVIDER and result.status == "failed":
            result = result.model_copy(
                update={
                    # Not rounded down: the re-check counts five minutes from it.
                    "tested_at": datetime.now(UTC).isoformat(),
                    "endpoint": self._local_endpoint(backend_id),
                }
            )
        is_first_local = provider == LOCAL_URL_PROVIDER and (
            first or backend_id == self.backend_for_first_local()
        )
        self._store_result(
            result,
            provider,
            backend_id,
            is_first_local=is_first_local,
            primary=primary,
        )
        return result

    def _store_result(
        self,
        result: ModelModelTestResult,
        provider: ModelProvider,
        backend_id: str,
        *,
        is_first_local: bool,
        primary: bool,
    ) -> None:
        """Put ``result`` where the pages and routing read a model's last test."""
        with _proof_lock(self._results_path()):
            results = self._read_results()
            if provider == LOCAL_URL_PROVIDER:
                results[f"local:{backend_id}"] = result.model_dump(mode="json")
            elif result.model:
                results[f"model:{provider}:{result.model}"] = result.model_dump(
                    mode="json"
                )
            if is_first_local or (provider != LOCAL_URL_PROVIDER and primary):
                results[provider] = result.model_dump(mode="json")
            self._write_results(results)

    def record_task_failure(
        self,
        provider: ModelProvider,
        model: str,
        reason: str,
        *,
        server_url: str | None = None,
    ) -> ModelModelTestResult | None:
        """Record a failed test for ``model`` after a task it was asked to run
        failed because its key was refused or its server could not be reached
        (OMN-26620 AC115). It goes through the record ``onex models test`` writes,
        so the pages and routing agree at once. ``reason`` is onex's own plain
        words, never the provider's text. ``None`` when the model is not set up.
        """
        now = datetime.now(UTC).isoformat(timespec="seconds")
        if provider == LOCAL_URL_PROVIDER:
            wanted = (server_url or "").rstrip("/")
            entry = next(
                (
                    e
                    for e in self._local_url_entries()
                    if e.get("model_name") == model
                    and (not wanted or _entry_base(e).rstrip("/") == wanted)
                ),
                None,
            )
            if entry is None:
                return None
            backend_id = str(entry["backend_id"])
            result = ModelModelTestResult(
                provider=provider,
                status="failed",
                # Not rounded down: the re-check counts five minutes from it.
                tested_at=datetime.now(UTC).isoformat(),
                backend_id=backend_id,
                model=model,
                endpoint=str(entry.get("endpoint_url") or "") or None,
                reason=reason,
            )
            self._store_result(
                result,
                provider,
                backend_id,
                is_first_local=backend_id == self.backend_for_first_local(),
                primary=True,
            )
            return result
        backend_id_or_none = self.backend_for(provider)
        if backend_id_or_none is None or not self.is_set_up(provider):
            return None
        stored = resolve_local_byok_credential_models(provider)
        result = ModelModelTestResult(
            provider=provider,
            status="failed",
            tested_at=now,
            backend_id=backend_id_or_none,
            model=model,
            reason=reason,
        )
        self._store_result(
            result,
            provider,
            backend_id_or_none,
            is_first_local=False,
            primary=not stored or stored[0] == model,
        )
        return result

    def _record_attempt(
        self, provider: ModelProvider, backend_id: str, model: str | None, when: str
    ) -> None:
        """When a throttled test ran (OMN-26620 AC72): a time and no verdict, so
        Last test moves and what routing reads is left as it was."""
        tried = {"provider": provider, "model": model, "tested_at": when}
        name = model
        if provider == LOCAL_URL_PROVIDER:
            name = backend_id
            tried["endpoint"] = self._local_endpoint(backend_id)
        with _proof_lock(self._results_path()):
            results = self._read_results()
            results[f"tried:{provider}:{name}"] = tried
            self._write_results(results)

    def _local_endpoint(self, backend_id: str) -> str | None:
        """The chat endpoint of the local model stored under ``backend_id``."""
        return next(
            (
                str(e.get("endpoint_url"))
                for e in self._local_entries_in_use()
                if e.get("backend_id") == backend_id
            ),
            None,
        )

    def backend_for_first_local(self) -> str | None:
        """The backend id of the local model tried first, if any is declared."""
        entry = self._local_url_entry()
        return str(entry["backend_id"]) if entry is not None else None


_LOCAL_URL_LINE = re.compile(
    rf"^(?P<indent>[ ]*)- backend_id: [\"']?{re.escape(LOCAL_URL_BACKEND)}"
    r"(-[2-9]|-[1-9][0-9]+)?[\"']?[ ]*$"
)


def _without_local_url(text: str) -> str:
    """``text`` with every local model's list item lines taken out."""
    lines = text.splitlines(keepends=True)
    kept: list[str] = []
    skipping_under: int | None = None
    for line in lines:
        if skipping_under is not None:
            body = line.strip()
            indent = len(line) - len(line.lstrip(" "))
            if body and (indent <= skipping_under):
                skipping_under = None
            else:
                continue
        match = _LOCAL_URL_LINE.match(line.rstrip("\n"))
        if match:
            skipping_under = len(match.group("indent"))
            continue
        kept.append(line)
    return "".join(kept)


def _with_local_url(text: str, entry: dict[str, object]) -> str:
    """``text`` with ``entry`` appended as the last item of its ``backends`` list."""
    # An emptied list is written ``backends: []`` (OMN-23413); grow it in place.
    text = _EMPTIED_BACKENDS.sub("backends:", text)
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    start = next(
        (i for i, line in enumerate(lines) if line.rstrip() == "backends:"), None
    )
    if start is None:
        return "".join(lines) + "backends:\n" + _render_item(entry, "  ")
    end = len(lines)
    for i in range(start + 1, len(lines)):
        line = lines[i]
        if line.strip() and not line.startswith((" ", "-", "#")):
            end = i
            break
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    items = [line for line in lines[start + 1 : end] if line.lstrip().startswith("- ")]
    indent = items[0][: len(items[0]) - len(items[0].lstrip(" "))] if items else "  "
    return "".join(lines[:end]) + _render_item(entry, indent) + "".join(lines[end:])


def _with_local_urls(text: str, entries: Sequence[dict[str, object]]) -> str:
    """``text`` with ``entries`` appended, in order, to its ``backends`` list.

    A ``backends:`` line left with no items is written ``backends: []``: bare,
    YAML reads it as null, which emptied routing (OMN-23413).
    """
    for entry in entries:
        text = _with_local_url(text, entry)
    data = yaml.safe_load(text) if text.strip() else None
    if isinstance(data, dict) and "backends" in data and data["backends"] is None:
        text = _BARE_BACKENDS.sub("backends: []", text)
    return text


_BARE_BACKENDS = re.compile(r"^backends:[ \t]*$", re.MULTILINE)
_EMPTIED_BACKENDS = re.compile(r"^backends:[ \t]*\[\][ \t]*$", re.MULTILINE)


def _free_local_url_id(entries: Sequence[dict[str, object]]) -> str:
    """The lowest local model backend id no entry holds."""
    taken = {entry.get("backend_id") for entry in entries}
    position = 1
    while local_url_backend_id(position) in taken:
        position += 1
    return local_url_backend_id(position)


def local_url_entries(path: Path) -> list[dict[str, Any]]:
    """The local models the overlay at ``path`` declares, first tried first (OMN-21211)."""
    return [
        backend
        for backend in settings_file_rows(path)
        if is_local_url_backend(backend.get("backend_id"))
        and backend.get("endpoint_url")
        and backend.get("model_name")
    ]


def _render_item(entry: dict[str, object], indent: str) -> str:
    rendered = yaml.safe_dump([entry], sort_keys=False, default_flow_style=False)
    return "".join(
        f"{indent}{line}" if line.strip() else line
        for line in rendered.splitlines(keepends=True)
    )


__all__ = [
    "LOCAL_URL_BACKEND",
    "LOCAL_URL_PROVIDER",
    "PROVIDERS",
    "DelegateRunner",
    "HandlerModelSetup",
    "LocalModelUrlRefusedError",
    "LocalUrlProbe",
    "is_local_url_backend",
    "key_looks_like",
    "local_base_url",
    "local_url_backend_id",
    "local_url_entries",
    "probe_local_url",
    "run_pinned_delegation",
]
