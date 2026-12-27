# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Runtime-profile-selected transport for the LLM delegation call effect.

The canonical effect handler ``HandlerLlmDelegationCall`` executes exactly one
LLM call. The HTTP transport it uses is a runtime-profile-internal detail of the
handler (OMN-13160), NOT a freestanding port:

  * ``local_macos_claude_hooks``  -> curl subprocess. This is the ONLY LAN-safe
    transport from the uv-managed Python on the local Mac: macOS grants Local
    Network access per binary path/signature, and adhoc-signed uv Pythons never
    obtain the grant, so httpx connections to the local inference LAN host fail
    silently with EHOSTUNREACH. The system ``curl`` binary carries the grant.
    (memory feedback_macos_lan_grant_per_binary.md)
  * every other profile          -> httpx (CI runners, Docker, the inference
    server — none of which are subject to the macOS Local Network privacy gate).

OMN-12815 / OMN-13159 verbatim-URL doctrine: the POST URL is the resolved
``endpoint_url`` byte-for-byte — no append, no rstrip, no construction. Both
transports fail closed with a ``ValueError`` when the resolved value is not an
http(s) URL.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import subprocess
import time
from collections.abc import Iterator
from typing import Any, Final
from urllib.parse import urlsplit

import httpx

from omnimarket.handlers import answer_parts
from omnimarket.handlers.container.container_overlay_dependencies import (
    installed_overlay_document,
    packaged_contract_value,
)
from omnimarket.handlers.network_bindings import on_this_computer

logger = logging.getLogger(__name__)

_LAN_CURL_RUNTIME_PROFILE = "local_macos_claude_hooks"
_TRANSPORT_DOCUMENT = "transport"

# OMN-26620 AC196: an answer that is read while the model writes it. It is told at most
# ten times a second, and a long one less often: all of it is drawn again each time.
#: The shortest time between two reports, in seconds.
_EVERY_SECONDS: Final = float(
    packaged_contract_value(
        "omnimarket.nodes.node_llm_delegation_call_effect",
        "transport",
        "report_every_seconds",
    )
)
#: How many letters may be told in a second, all reports together.
_LETTERS_A_SECOND: Final = 20_000
#: The statuses a server answers a request it cannot take with. 500 is llama.cpp's for
#: parts together with tools. Not every server says what it is that it cannot take.
_CANNOT_TAKE: Final = (400, 404, 405, 415, 422, 500, 501)
#: How the lines of a stream begin that are no part: a comment, and what nobody needs.
_NO_PART: Final = (":", "event:", "id:", "retry:")


class ModelTransportResponse:
    """Typed transport result shared by the curl and httpx transports.

    Not a Pydantic model: this is a tiny in-process value object passed straight
    back to the handler, which extracts the JSON body. Keeping it plain avoids a
    second validation pass over a provider payload the handler already parses.
    """

    __slots__ = ("json_body", "latency_ms", "status_code")

    def __init__(
        self, *, status_code: int, json_body: dict[str, Any], latency_ms: int
    ) -> None:
        self.status_code = status_code
        self.json_body = json_body
        self.latency_ms = latency_ms


def resolve_runtime_profile() -> str:
    """Return the active runtime profile name (lower-cased).

    The lane overlay's ``transport`` document sets ``runtime_profile``; without one
    the contract's ``transport.runtime_profile`` applies (``main``, the bus/effects
    runtime, never the local macOS LAN case).
    """
    document = installed_overlay_document(_TRANSPORT_DOCUMENT) or {}
    profile = document.get(
        "runtime_profile",
        packaged_contract_value(
            "omnimarket.nodes.node_llm_delegation_call_effect",
            "transport",
            "runtime_profile",
        ),
    )
    return str(profile).strip().lower()


def uses_lan_curl_transport(runtime_profile: str | None = None) -> bool:
    """Return True when the curl transport must be used for LAN safety."""
    profile = (
        runtime_profile if runtime_profile is not None else resolve_runtime_profile()
    )
    return profile.strip().lower() == _LAN_CURL_RUNTIME_PROFILE


def _require_http_url(endpoint_url: str) -> None:
    """Fail closed unless ``endpoint_url`` is a COMPLETE http(s) URL (OMN-13159)."""
    if not endpoint_url.startswith(("http://", "https://")):
        raise ValueError(
            "endpoint_url must be the COMPLETE resolved http(s) endpoint URL "
            "(OMN-12815/OMN-13159); it is posted verbatim with no construction. "
            f"Got: {endpoint_url!r}"
        )


def _client(url: str, **options: Any) -> httpx.Client:
    """The client for ``url``: a server on this computer is asked itself, whatever
    proxy this computer uses for all others (OMN-26620 AC190)."""
    if on_this_computer(url):
        options["transport"] = httpx.HTTPTransport()
    return httpx.Client(**options)


def _curl_direct(url: str) -> tuple[str, ...]:
    """curl's flags for the same rule."""
    return ("--noproxy", "*") if on_this_computer(url) else ()


def health_probe_url(endpoint_url: str) -> str:
    """Return ``scheme://host[:port]/health`` for the COMPLETE endpoint URL.

    The POST URL stays ``endpoint_url`` verbatim; the liveness probe is a separate
    auxiliary request against the host root's ``/health`` path. This derives only
    the probe URL and never affects the POST URL.
    """
    parts = urlsplit(endpoint_url)
    return f"{parts.scheme}://{parts.netloc}/health"


def probe_health(
    endpoint_url: str,
    *,
    runtime_profile: str | None = None,
    timeout_seconds: float = 5.0,
    attempts: int = 3,
    backoff_seconds: float = 0.4,
) -> bool:
    """Probe ``/health`` for the endpoint host, returning False on any failure.

    Uses curl on the LAN-curl profile and httpx elsewhere, mirroring the POST
    transport so the LAN-safe path is exercised end-to-end on the macOS profile.

    OMN-14063: retries up to ``attempts`` times (default 3) with a short
    ``backoff_seconds`` pause between them before declaring the endpoint
    unhealthy. A single 5s attempt cannot distinguish a genuinely dead backend
    from a transient Tailscale/DERP-relay blip — live repro against a healthy
    local endpoint over Tailscale showed a 1-in-5 single-shot timeout rate
    while the backend was up throughout. Treating that blip as "unavailable"
    silently escalates LOCAL-FIRST work to a paid cloud tier (the binding
    local-first mandate is only supposed to escalate on a graded eval failure,
    not a network hiccup). Retrying inline, before the caller ever sees
    ``False``, fixes the false negative at the source instead of pushing
    retry logic onto every caller.
    """
    _require_http_url(endpoint_url)
    probe_url = health_probe_url(endpoint_url)
    use_curl = uses_lan_curl_transport(runtime_profile)
    healthy = False
    for attempt in range(attempts):
        healthy = (
            _curl_probe_health(probe_url, timeout_seconds=timeout_seconds)
            if use_curl
            else _httpx_probe_health(probe_url, timeout_seconds=timeout_seconds)
        )
        if healthy:
            return True
        if attempt < attempts - 1:
            time.sleep(backoff_seconds)
    return healthy


def served_models_url(endpoint_url: str) -> str:
    """Return ``scheme://host[:port]/v1/models`` for the COMPLETE endpoint URL.

    OMN-16419: mirrors ``health_probe_url`` — the POST URL stays ``endpoint_url``
    verbatim; this derives only the auxiliary OpenAI-compatible model-list URL
    used by the fail-closed model-attribution guard.
    """
    parts = urlsplit(endpoint_url)
    return f"{parts.scheme}://{parts.netloc}/v1/models"


def probe_served_models(
    endpoint_url: str,
    *,
    runtime_profile: str | None = None,
    timeout_seconds: float = 5.0,
    extra_headers: dict[str, str] | None = None,
) -> frozenset[str] | None:
    """Return the set of model ids served at ``endpoint_url``'s ``/v1/models``.

    OMN-16419: this is the fail-closed model-attribution guard's evidence
    source — the ONLY signal in this module that reflects what the endpoint
    actually has loaded, as opposed to what a caller asked for. It is
    deliberately NOT derived from the chat-completions response body: SGLang
    (and some other OpenAI-compat servers) echo the REQUESTED ``model`` string
    back in the response verbatim regardless of what is actually serving the
    request, so that field cannot detect a mismatch — only a separate read of
    ``/v1/models`` can.

    Returns ``None`` (never raises) when the model list cannot be determined —
    unreachable host, non-2xx status, or a response that doesn't parse as the
    OpenAI ``{"data": [{"id": ...}, ...]}`` shape. A ``None`` result means "no
    evidence either way" and the caller must NOT treat it as a mismatch — most
    non-local/cloud backends do not expose this path at
    ``scheme://netloc/v1/models`` (their OpenAI-compat surface lives at a
    different, provider-specific path), so probing them here fails closed on
    the probe itself, not on a genuine attribution mismatch. Only a
    successfully retrieved, non-empty id set is authoritative evidence.
    """
    _require_http_url(endpoint_url)
    models_url = served_models_url(endpoint_url)
    try:
        if extra_headers:
            # The same bounded authenticated transport used by model discovery;
            # credentials never enter a curl argv or follow redirects.
            body = get_provider_json(
                url=models_url,
                timeout_seconds=timeout_seconds,
                extra_headers=extra_headers,
            )
        elif uses_lan_curl_transport(runtime_profile):
            body = _curl_get_json(models_url, timeout_seconds=timeout_seconds)
        else:
            body = _httpx_get_json(models_url, timeout_seconds=timeout_seconds)
    except Exception:
        logger.debug("served-model probe failed — treating as no evidence")
        return None
    if body is None:
        return None
    data = body.get("data")
    if not isinstance(data, list):
        return None
    ids = {
        entry["id"]
        for entry in data
        if isinstance(entry, dict) and isinstance(entry.get("id"), str)
    }
    return frozenset(ids) if ids else None


# OMN-16419 / OMN-17098: cache of ``probe_served_models`` results, keyed by
# endpoint URL and an opaque per-process credential identity, shared by BOTH boundaries.
# Authenticated catalogs must never be reused for another credential at that URL.
# Both effect boundaries run the served-model
# attribution guard (``HandlerLlmDelegationCall`` and ``HandlerInferenceIntent``),
# so a hot route is not re-probed on every call. A ``None`` served-id set is
# cached too (it means "no evidence either way", e.g. a cloud backend without
# this path), so a backend that never exposes ``/v1/models`` is not re-probed.
_SERVED_MODELS_CACHE_TTL_SECONDS = 60
served_models_cache: dict[str, tuple[float, frozenset[str] | None]] = {}
_SERVED_MODELS_CACHE_KEY = os.urandom(32)


def get_served_model_ids(
    endpoint_url: str,
    *,
    refresh: bool = False,
    extra_headers: dict[str, str] | None = None,
) -> frozenset[str] | None:
    """Return cached (or freshly probed) served model ids for ``endpoint_url``.

    The cache wrapper around ``probe_served_models`` that backs the fail-closed
    model-attribution guard at both effect boundaries (OMN-16419,
    OMN-17098). ``None`` is "no evidence", never a mismatch. Before refusing
    a cached mismatch, callers refresh the list: a provider may have replaced
    its model or restarted at the same address within the cache TTL. A failed
    refresh retains existing evidence so an unreadable listing cannot erase
    a known mismatch.
    """
    now = time.monotonic()
    cache_key = endpoint_url
    if extra_headers:
        identity = json.dumps(
            {key.lower(): value for key, value in extra_headers.items()},
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        cache_key += (
            "#" + hmac.digest(_SERVED_MODELS_CACHE_KEY, identity, "sha256").hex()
        )
    cached = served_models_cache.get(cache_key)
    if cached is not None and not refresh:
        ts, served_ids = cached
        if now - ts < _SERVED_MODELS_CACHE_TTL_SECONDS:
            return served_ids

    served_ids = (
        probe_served_models(endpoint_url, extra_headers=extra_headers)
        if extra_headers
        else probe_served_models(endpoint_url)
    )
    if refresh and served_ids is None and cached is not None:
        return cached[1]
    served_models_cache[cache_key] = (now, served_ids)
    return served_ids


def _httpx_get_json(url: str, *, timeout_seconds: float) -> dict[str, Any] | None:
    with _client(url, timeout=timeout_seconds) as client:
        resp = client.get(url, timeout=timeout_seconds)
    if resp.status_code >= 400:
        return None
    body = resp.json()
    return body if isinstance(body, dict) else None


def _curl_get_json(url: str, *, timeout_seconds: float) -> dict[str, Any] | None:
    proc = subprocess.run(
        [
            "curl",
            "-sS",
            "--max-time",
            str(int(timeout_seconds)),
            *_curl_direct(url),
            url,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    body = json.loads(proc.stdout)
    return body if isinstance(body, dict) else None


# A transport safety bound, independent of provider/model catalog contents.
PROVIDER_JSON_MAX_BYTES = 8 * 1024 * 1024


def get_provider_json(
    *,
    url: str,
    timeout_seconds: float,
    extra_headers: dict[str, str] | None = None,
    trust_env: bool = True,
    max_bytes: int = PROVIDER_JSON_MAX_BYTES,
    follow_redirects: bool = False,
) -> Any:
    """GET a provider's JSON endpoint VERBATIM and return the decoded body.

    OMN-20157: the read a BYOK registration and a call-time re-resolve use to
    ask a provider which models a customer's key may use. httpx on every
    runtime profile, deliberately: the curl transport exists for the ``.201``
    LAN, this read only ever addresses a provider's public endpoint, and httpx
    keeps the credential header off a subprocess argv, where ``ps`` would show
    it. A non-2xx raises ``httpx.HTTPStatusError`` with the provider's status
    and bounded body preserved, the same shape the chat POST raises, so one
    classifier reads both. Oversized responses, including error bodies and
    decompressed bodies, are refused before JSON parsing. ``max_bytes`` and
    ``follow_redirects`` let a public catalogue read (models.dev, OMN-23413)
    state its own size and redirects; the defaults are the provider read's.
    """
    _require_http_url(url)
    with (
        _client(
            url,
            timeout=timeout_seconds,
            trust_env=trust_env,
            follow_redirects=follow_redirects,
        ) as client,
        client.stream("GET", url, headers=extra_headers or {}) as streamed,
    ):
        body = bytearray()
        for chunk in streamed.iter_bytes(chunk_size=65536):
            if len(body) + len(chunk) > max_bytes:
                raise ValueError("Provider JSON response exceeds the size limit")
            body.extend(chunk)
        # Preserve a readable error body after the stream is closed. The
        # bytes are already decoded; carrying Content-Encoding would decode
        # them twice when constructing the in-memory response.
        headers = dict(streamed.headers)
        headers.pop("content-encoding", None)
        headers.pop("content-length", None)
        response = httpx.Response(
            streamed.status_code,
            headers=headers,
            content=bytes(body),
            request=streamed.request,
        )
    response.raise_for_status()
    return response.json()


def post_chat_completion(
    *,
    endpoint_url: str,
    payload: dict[str, Any],
    timeout_seconds: float,
    extra_headers: dict[str, str] | None = None,
    runtime_profile: str | None = None,
) -> ModelTransportResponse:
    """POST ``payload`` to ``endpoint_url`` VERBATIM via the selected transport.

    curl on ``local_macos_claude_hooks`` (LAN-safe), httpx elsewhere. The URL is
    posted byte-for-byte; non-http(s) values fail closed before any network call.

    ``timeout_seconds`` is REQUIRED — the caller threads the contract-resolved
    per-backend timeout (OMN-13170). There is no hardcoded default that would
    silently cap a large generation regardless of the backend's configured
    ``timeout_ms``.
    """
    _require_http_url(endpoint_url)
    if uses_lan_curl_transport(runtime_profile):
        return _curl_post(
            endpoint_url=endpoint_url,
            payload=payload,
            extra_headers=extra_headers or {},
            timeout_seconds=timeout_seconds,
        )
    return _httpx_post(
        endpoint_url=endpoint_url,
        payload=payload,
        extra_headers=extra_headers or {},
        timeout_seconds=timeout_seconds,
    )


def _httpx_probe_health(probe_url: str, *, timeout_seconds: float) -> bool:
    """Probe ``/health`` via httpx, returning False ONLY on a genuine transport failure.

    OMN-14097: a bare ``except Exception: return False`` here conflated a real
    reachability failure (connection refused, DNS failure, timeout — all raised
    as ``httpx.HTTPError``/``OSError``) with a programming or environment defect
    (``ImportError``, ``AttributeError``, ``TypeError``, ``NameError`` — the exact
    signature of a broken/mismatched venv, such as the stale ``omnibase-spi``
    import gap that originally surfaced this bug). Both used to resolve to the
    SAME ``False`` -> "unhealthy" -> silently escalate to a paid cloud tier with
    a fully successful (``exit 0``) result, spending real money for a bug that
    had nothing to do with the endpoint being unreachable. Only the network/
    transport exception classes are caught here; anything else propagates so
    the caller fails loud instead of quietly paying for cloud.
    """
    try:
        with _client(probe_url, timeout=timeout_seconds) as client:
            resp = client.get(probe_url, timeout=timeout_seconds)
        return resp.status_code < 500
    except (httpx.HTTPError, OSError):
        return False


def _curl_probe_health(probe_url: str, *, timeout_seconds: float) -> bool:
    proc = subprocess.run(
        [
            "curl",
            "-sS",
            "-o",
            os.devnull,
            "-w",
            "%{http_code}",
            "--max-time",
            str(int(timeout_seconds)),
            *_curl_direct(probe_url),
            probe_url,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return False
    try:
        return int(proc.stdout.strip()) < 500
    except ValueError:
        return False


def _lines(sent: httpx.Response) -> Iterator[str]:
    """The lines of a reply as they come. CR, LF or both end one, a mark may come first.

    httpx's own reader also ends a line at U+2028 and its like, which an answer may hold.
    """
    rest = b""
    for some in sent.iter_bytes():
        *lines, rest = (rest + some).replace(b"\r", b"\n").split(b"\n")
        yield from (line.decode("utf-8-sig", errors="replace") for line in lines)
    if rest:
        yield rest.decode("utf-8-sig", errors="replace")


def read_in_parts(
    client: httpx.Client,
    url: str,
    payload: dict[str, Any],
    *,
    headers: dict[str, str],
    timeout_seconds: float,
    hear: answer_parts.Listen,
) -> httpx.Response:
    """POST ``payload`` and ask for the answer in parts; the reply as if sent in one piece.

    Raises:
        PartsRefusedError: the server cannot take the request, perhaps for the parts.
        httpx.HTTPStatusError: the server refused the call itself, with its own text.
        httpx.HTTPError: no answer in ``timeout_seconds``, or it broke off half way.
    """
    ends_at = time.monotonic() + timeout_seconds
    asked = {**payload, "stream": True, "stream_options": {"include_usage": True}}
    with client.stream(
        "POST", url, json=asked, headers=headers, timeout=timeout_seconds
    ) as sent:
        if not sent.is_success:
            sent.read()
            if sent.status_code in _CANNOT_TAKE:
                raise answer_parts.PartsRefusedError(sent.text[:300])
            sent.raise_for_status()
        reply = answer_parts.Reply()
        no_parts: list[str] = []
        tell_at = 0.0
        try:
            for line in _lines(sent):
                now = time.monotonic()
                if now > ends_at:
                    raise httpx.ReadTimeout(
                        "the answer took too long", request=sent.request
                    )
                if not line.startswith("data:"):
                    if line.strip() and not line.startswith(_NO_PART):
                        no_parts.append(line)
                    continue
                event = line[len("data:") :].strip()
                if event == "[DONE]":
                    reply.ended = True
                    break
                part = json.loads(event)
                reply.add(part)
                if now >= tell_at:
                    so_far = reply.so_far()
                    pause = max(_EVERY_SECONDS, len(so_far.text) / _LETTERS_A_SECOND)
                    tell_at = now + pause
                    hear(so_far)
        except httpx.TransportError:
            # A complete answer stays one, however its connection ends.
            if not reply.ended:
                raise
        if no_parts and not reply.begun:  # the whole answer all the same
            return httpx.Response(
                sent.status_code, text="\n".join(no_parts), request=sent.request
            )
        if not reply.ended:
            raise httpx.RemoteProtocolError(
                "the server closed the connection before the answer was complete",
                request=sent.request,
            )
        hear(reply.so_far())
        return httpx.Response(
            sent.status_code, json=reply.whole(), request=sent.request
        )


def _httpx_post(
    *,
    endpoint_url: str,
    payload: dict[str, Any],
    extra_headers: dict[str, str],
    timeout_seconds: float,
) -> ModelTransportResponse:
    headers = {"Content-Type": "application/json", **extra_headers}
    t0 = time.monotonic_ns()
    with _client(endpoint_url, timeout=timeout_seconds) as client:
        # OMN-12815/OMN-13159: post the COMPLETE endpoint URL VERBATIM.
        hear = answer_parts.listener.get()
        if hear is None:
            response = client.post(
                endpoint_url, json=payload, headers=headers, timeout=timeout_seconds
            )
        else:  # OMN-26620 AC196: someone reads the answer while it is written
            response = read_in_parts(
                client,
                endpoint_url,
                payload,
                headers=headers,
                timeout_seconds=timeout_seconds,
                hear=hear,
            )
    latency_ms = (time.monotonic_ns() - t0) // 1_000_000
    response.raise_for_status()
    return ModelTransportResponse(
        status_code=response.status_code,
        json_body=response.json(),
        latency_ms=int(latency_ms),
    )


# OMN-16530: out-of-band marker curl appends (via -w) after the response body so
# the HTTP status can be recovered WITHOUT the "-f" flag, which silently
# discards the response body on any >=400 status. Before this, a rejected
# secret (e.g. a resolved-but-invalid GEMINI_API_KEY) surfaced as a bare
# "curl: (22) The requested URL returned error: 400" with the provider's own
# diagnostic ("Please pass a valid API key", etc.) permanently unreadable —
# live-reproduced on an off-box LAN Mac, the exact curl transport this
# constant serves. Unlikely-to-collide with a JSON response body by design.
_CURL_HTTP_STATUS_MARKER = "\x1e__ONEX_CURL_HTTP_STATUS__\x1e"


def _curl_post(
    *,
    endpoint_url: str,
    payload: dict[str, Any],
    extra_headers: dict[str, str],
    timeout_seconds: float,
) -> ModelTransportResponse:
    header_args: list[str] = ["-H", "Content-Type: application/json"]
    for key, value in extra_headers.items():
        header_args += ["-H", f"{key}: {value}"]

    t0 = time.monotonic_ns()
    proc = subprocess.run(
        [
            "curl",
            # OMN-16530: "-f" was removed deliberately — see
            # ``_CURL_HTTP_STATUS_MARKER`` above for why. "-sS" is unchanged
            # (silent progress meter, but errors still go to stderr for the
            # genuine-transport-failure branch below).
            "-sS",
            "--max-time",
            str(int(timeout_seconds)),
            *_curl_direct(endpoint_url),
            *header_args,
            "-X",
            "POST",
            # OMN-12815/OMN-13159: the resolved endpoint_url is posted VERBATIM —
            # no path append, no rstrip, no construction.
            endpoint_url,
            "-d",
            json.dumps(payload),
            "-w",
            f"{_CURL_HTTP_STATUS_MARKER}%{{http_code}}",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    latency_ms = (time.monotonic_ns() - t0) // 1_000_000

    if proc.returncode != 0:
        # A genuine transport failure (DNS, connection refused, curl's own
        # --max-time deadline, TLS error, ...) — curl never reached an HTTP
        # response to classify, so there is no status/body to preserve.
        raise RuntimeError(
            f"curl LLM call failed (rc={proc.returncode}): {proc.stderr.strip()}"
        )

    body, marker_sep, status_text = proc.stdout.rpartition(_CURL_HTTP_STATUS_MARKER)
    if not marker_sep:
        raise RuntimeError(
            "curl LLM call succeeded (rc=0) but its -w status-code marker was "
            f"not found in stdout (malformed curl output): {proc.stdout[:500]!r}"
        )
    status_code = int(status_text.strip())

    if status_code >= 400:
        # OMN-16530: raise the SAME exception type the httpx transport raises
        # (below) on a non-2xx response, so the handler's failure
        # classification and diagnostic-enrichment logic
        # (HandlerLlmDelegationCall._execute_call) is transport-agnostic —
        # curl and httpx now report an HTTP-level failure identically, body
        # included, never a bare status code.
        raise httpx.HTTPStatusError(
            f"Client error '{status_code}' for url {endpoint_url!r}",
            request=httpx.Request("POST", endpoint_url),
            response=httpx.Response(status_code, text=body),
        )

    return ModelTransportResponse(
        status_code=status_code,
        json_body=json.loads(body),
        latency_ms=int(latency_ms),
    )


__all__ = [
    "ModelTransportResponse",
    "get_provider_json",
    "get_served_model_ids",
    "health_probe_url",
    "post_chat_completion",
    "probe_health",
    "probe_served_models",
    "read_in_parts",
    "resolve_runtime_profile",
    "served_models_cache",
    "served_models_url",
    "uses_lan_curl_transport",
]
