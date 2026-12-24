# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tenant-facing delegation client over the gateway's HTTPS surface (OMN-16967).

Three calls, in the order a customer makes them:

    POST /v1/workflows                      -> 202 + workflow_id
    GET  /v1/workflows/{id}/status          -> poll to a terminal status
    GET  /v1/workflows/{id}/receipt         -> the signed receipt + result

Doctrine placement. Customers never speak Kafka
(``feedback_customers_never_speak_kafka_gateway_only``); the gateway is the
external/tenant ingress and this is its client. That is why this lives beside
the gateway package's other client adapters rather than inside the
bus-oriented ``onex delegate`` path, whose transport is the event bus.

WHAT THIS DOES CLASSIFY -- and why, unlike ``gateway_transport_httpx``, it does
    That adapter deliberately hands every reached status back unclassified,
    because its two callers need different messages for the same code. This
    client has exactly one caller (``onex cloud``) and one audience (a beta
    customer at a terminal), so classification belongs here, once, where the
    HTTP semantics are known:

    * ``401``/``403`` -> the dashboard key was rejected. Named as such, with
      the remediation, and NEVER echoing the key.
    * ``400`` carrying ``fenced: true`` -> the gateway declares the workflow
      type but refuses to serve it (OMN-15365 fencing). A distinct message,
      because "not a real type" and "real type, deliberately not servable
      right now" call for different customer actions.
    * ``429`` -> back-pressure, raised as :class:`CloudDelegationThrottledError`.
      On ``submit`` it is waited out only when the body names the per-minute
      window with a limit above zero: the submission was never accepted and
      that window rolls (OMN-27346). Any other refused submit is surfaced at
      once, because a retried quota denial becomes a timeout. On a STATUS POLL
      or a ``receipt`` read it is not a verdict -- see below (OMN-27740).
    * a connection failure -> distinguished from any refusal, because "your
      gateway refused you" and "your gateway is not there" have nothing in
      common operationally.

    A 5xx is reported as a 5xx: this is an interactive, single-shot customer
    command, not an unattended spooler, and a silent retry loop is precisely
    what hides the failure classes above.

WHY THE POLL LOOP IS THE ONE PLACE THAT BACKS OFF (OMN-18222)
    The gateway meters requests per tenant per minute -- 30/minute on the
    default ``discovery`` plan, over a 60-second sliding window. Polling status
    every 2 seconds is exactly 30 requests a minute, so the poll ALONE spent
    the entire plan and every delegation longer than about 40 seconds ended
    with a 429 on a poll. Treating that 429 as terminal reported a delegation
    that completed server-side as a failed one: measured twice on 2026-09-12,
    both runs finishing at the runtime ~52 seconds in, after the client had
    already given up.

    So a 429 on ``GET /status`` is back-pressure on the QUESTION, never an
    answer about the WORKFLOW. ``poll_until_terminal`` honours ``Retry-After``
    when the gateway sends one, backs off exponentially with jitter when it
    does not, and keeps asking until the workflow is terminal or the caller's
    wall-clock ceiling expires. The default cadence starts at 3 s and backs off
    toward 10 s, which costs at most half the discovery budget in steady state
    and leaves the rest for the customer's own submissions.

SECRET DISCIPLINE
    The key is held as ``SecretStr`` and read only at the header boundary. No
    request, header, body, or exception payload is logged, and no raised error
    interpolates the key or the response body's arbitrary content beyond the
    server's own ``detail`` string.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from typing import Any, Final

import httpx
from omnibase_core.enums.enum_core_error_code import EnumCoreErrorCode
from omnibase_core.errors.model_onex_error import ModelOnexError
from pydantic import SecretStr

from omnimarket.cloud.model_cloud_delegation import (
    ModelCloudDelegationAck,
    ModelCloudDelegationReceipt,
    ModelCloudDelegationStatus,
)
from omnimarket.models.gateway_refusal import (
    gateway_detail,
    is_fenced,
    is_rate_window_refusal,
    retry_after_seconds,
)
from omnimarket.models.throttle_backoff import (
    next_throttle_pause,
    poll_budget_note,
    poll_failure_note,
    poll_throttle_note,
    receipt_budget,
    receipt_refusal,
    submit_refusal,
)

__all__ = [
    "CLOUD_DELEGATION_WORKFLOW_TYPE",
    "DEFAULT_MAX_POLL_INTERVAL_SECONDS",
    "DEFAULT_POLL_INTERVAL_SECONDS",
    "TERMINAL_STATUSES",
    "CloudDelegationThrottledError",
    "TransportCloudDelegation",
]

# The one workflow type this client submits. Declared in the gateway's own
# allowlist (``docker/onex-api/workflow-contracts.yaml``); named here as a
# constant so the CLI cannot be talked into submitting an arbitrary type.
CLOUD_DELEGATION_WORKFLOW_TYPE: Final[str] = "delegation-inference"

# Lifecycle states from which a workflow never moves again
# (``routers/workflows.py::_TERMINAL_STATUSES``). Polling stops at either --
# including ``failed``, which is a result, not a reason to keep waiting.
TERMINAL_STATUSES: Final[frozenset[str]] = frozenset({"completed", "failed"})

_API_KEY_HEADER: Final[str] = "x-api-key"
_DEFAULT_TIMEOUT_SECONDS: Final[float] = 30.0
_LOGIN_HINT: Final[str] = (
    "run 'onex cloud login --base-url <gateway origin> --api-key-stdin' with a "
    "key created in the dashboard"
)

# The cadence a customer gets when they say nothing. 3 s -> 10 s costs between
# 6 and 20 requests a minute against a 30/minute plan, so the poll never owns
# more than about half the budget and a burst of it never owns all of it.
DEFAULT_POLL_INTERVAL_SECONDS: Final[float] = 3.0
DEFAULT_MAX_POLL_INTERVAL_SECONDS: Final[float] = 10.0

# How the interval grows between successive non-terminal polls. Geometric and
# gentle: a delegation that answers in 5 s is still answered in 5 s.
_POLL_BACKOFF_FACTOR: Final[float] = 1.5


class CloudDelegationThrottledError(ModelOnexError):
    """The gateway answered 429: back-pressure, not a verdict on the workflow.

    A subclass rather than a new error family, so every caller that already
    handles ``ModelOnexError`` with ``QUOTA_EXCEEDED`` is unchanged; only the
    poll loop, which is the one caller for which a 429 means something
    different, looks for the subclass.

    ``retry_after_seconds`` is the server's own instruction when it sent one.
    It is ``None`` when the header was absent or not a number of seconds -- the
    gateway's RPM middleware sends no such header today, which is exactly why
    the loop must own a backoff of its own rather than depending on one.
    """

    def __init__(self, message: str, *, retry_after_seconds: float | None) -> None:
        super().__init__(message, error_code=EnumCoreErrorCode.QUOTA_EXCEEDED)
        self.retry_after_seconds = retry_after_seconds


class TransportCloudDelegation:
    """Submit, poll and retrieve one delegation over the gateway HTTPS API."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: SecretStr,
        timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
        http_client: httpx.Client | None = None,
    ) -> None:
        """Bind the client to one origin and one credential.

        Args:
            base_url: Gateway origin. Required, never defaulted — the caller
                resolves it from explicit configuration and refuses when unset.
            api_key: The dashboard-minted ``onxk_`` key.
            timeout_seconds: Per-request timeout.
            http_client: Injected transport. Supplied by tests
                (``httpx.MockTransport``); constructed here otherwise so the
                real path owns its own connection pool and closes it.
        """
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._timeout = timeout_seconds
        # This module IS the EFFECT boundary for the `onex cloud` slice -- the
        # single component that opens a socket, exactly as
        # `omnibase_infra.gateway.client.gateway_transport_httpx` is for the
        # `onex auth` slice. Confining the client construction to this one line
        # is what keeps the credential store, the models and the CLI itself
        # transport-free and driveable by `httpx.MockTransport` with no network.
        # A customer's CLI calling the gateway over HTTPS has no bus-mediated
        # transport to route through -- customers never speak Kafka
        # (`feedback_customers_never_speak_kafka_gateway_only`), the gateway IS
        # their transport, and this is a client calling out, not a node
        # emitting. The no-contract-check tag is the scanner's sanctioned
        # per-line boundary annotation, NOT a path-allowlist broadening.
        self._client = (
            http_client
            if http_client is not None
            else httpx.Client(timeout=timeout_seconds)  # no-contract-check: the seam
        )
        self._owns_client = http_client is None
        self._poll_ends_at: float | None = None
        self._submit_waited_seconds: float = 0.0
        # OMN-18294. The gateway's declared ``prompt`` ceiling, learned over
        # the wire. Two fields rather than one because ``None`` is a real
        # answer ("this gateway does not advertise it") that must be cached
        # like any other — a single nullable field would re-ask on every
        # submission exactly when the gateway has already said it cannot say.
        self._prompt_max_length_resolved: bool = False
        self._prompt_max_length_cached: int | None = None

    # -- lifecycle ---------------------------------------------------------

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> TransportCloudDelegation:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- calls -------------------------------------------------------------

    def submit(
        self,
        *,
        prompt: str,
        task_type: str,
        max_tokens: int | None,
        budget_seconds: float | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        monotonic_fn: Callable[[], float] = time.monotonic,
        jitter_fn: Callable[[], float] = random.random,
    ) -> ModelCloudDelegationAck:
        """Submit one delegation and return the gateway's acknowledgement.

        ``max_tokens`` is omitted from the payload entirely when ``None`` so
        the runtime resolves the response budget from its own routing contract
        rather than from a client-side default.

        A refusal by the per-minute request window is waited out and the same
        body sent again, within ``budget_seconds`` (unset: the client's timeout,
        which ``onex cloud delegate`` sets to the delegation's whole budget).
        What was waited comes out of the next ``poll_until_terminal`` deadline.
        """
        self._refuse_oversize_prompt(prompt)

        payload: dict[str, Any] = {"prompt": prompt, "task_type": task_type}
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        body = {"workflow_type": CLOUD_DELEGATION_WORKFLOW_TYPE, "payload": payload}

        budget = self._timeout if budget_seconds is None else budget_seconds
        self._submit_waited_seconds = 0.0
        started_at = monotonic_fn()
        base: float | None = None
        while True:
            response = self._request(
                "POST",
                "/v1/workflows",
                json_body=body,
                operation="submit the delegation",
            )
            try:
                self._raise_for_status(response, operation="submit the delegation")
            except CloudDelegationThrottledError as throttled:
                if not is_rate_window_refusal(response):
                    raise
                waited = monotonic_fn() - started_at
                if waited >= budget:
                    raise CloudDelegationThrottledError(
                        submit_refusal(throttled.message, waited),
                        retry_after_seconds=throttled.retry_after_seconds,
                    ) from throttled
                base, wait = next_throttle_pause(
                    previous=base,
                    retry_after_seconds=throttled.retry_after_seconds,
                    floor=DEFAULT_POLL_INTERVAL_SECONDS,
                    minimum=DEFAULT_POLL_INTERVAL_SECONDS,
                    jitter_fn=jitter_fn,
                )
                sleep_fn(min(wait, budget - waited))
                continue
            self._submit_waited_seconds = (
                monotonic_fn() - started_at if base is not None else 0.0
            )
            return ModelCloudDelegationAck.model_validate(self._json(response))

    # -- contract-resolved input limits (OMN-18294) -------------------------

    def _refuse_oversize_prompt(self, prompt: str) -> None:
        """Refuse locally, before the network, when the ceiling is known.

        A customer who exceeds a declared limit should learn that from the
        limit, not from a round trip. The refusal names both numbers: the
        ceiling alone does not tell you how far over you are, and the measured
        size alone does not tell you what you broke.

        Silent when the ceiling is unknown — see :meth:`_prompt_max_length`.
        """
        limit = self._prompt_max_length()
        if limit is None or len(prompt) <= limit:
            return
        raise ModelOnexError(
            f"the prompt is {len(prompt)} characters and this gateway's "
            f"'delegation-inference' contract declares a maximum of {limit} "
            f"for the 'prompt' field, so it would be refused at submission. "
            f"Shorten the prompt by {len(prompt) - limit} characters, or split "
            f"the work across delegations. Read the live limits with "
            f"GET {self._base_url}/v1/workflows/contracts.",
            error_code=EnumCoreErrorCode.INVALID_INPUT,
        )

    def _prompt_max_length(self) -> int | None:
        """The gateway's declared ``prompt`` ceiling, or ``None`` if unknown.

        Resolved from the gateway's own advertised contract
        (``GET /v1/workflows/contracts``, OMN-18294), never from a constant in
        this repo. A client-side number the server never agreed to would be
        the same undeclared, unreadable limit this ticket exists to remove,
        merely relocated from the server to the laptop.

        ``None`` means "this gateway did not tell me", and the ONLY correct
        response to that is to submit and let the gateway decide. Picking a
        default here would refuse work a newer gateway would have accepted,
        and would do it with a number nothing can be held to.

        Fetched at most once per transport and cached, including the unknown
        answer. The gateway meters requests per tenant per minute (30/minute
        on the default discovery plan, see the module docstring), so this must
        cost one request per CLI run, not one per submission.
        """
        if self._prompt_max_length_resolved:
            return self._prompt_max_length_cached

        self._prompt_max_length_resolved = True
        self._prompt_max_length_cached = None
        try:
            response = self._request(
                "GET",
                "/v1/workflows/contracts",
                json_body=None,
                operation="read the workflow contracts",
            )
        except ModelOnexError:
            # Discovery is a legibility improvement, never a new dependency of
            # submission. A gateway that cannot answer it can still accept
            # work, and turning "I could not pre-check" into "I refuse to try"
            # would be a strictly worse client than the one before this ticket.
            return None
        if response.status_code != 200:
            return None
        try:
            body = response.json()
            for entry in body["contracts"]:
                if entry["workflow_type"] != CLOUD_DELEGATION_WORKFLOW_TYPE:
                    continue
                declared = entry["payload_schema"]["properties"]["prompt"]["maxLength"]
                if isinstance(declared, int) and not isinstance(declared, bool):
                    self._prompt_max_length_cached = declared
                return self._prompt_max_length_cached
        except (ValueError, KeyError, TypeError):
            # A shape this client does not recognise is an unknown limit, not
            # a crash: the submission below is still the customer's real
            # request and the gateway is still the authority on it.
            return None
        return None

    def status(
        self, workflow_id: str, *, max_timeout_seconds: float | None = None
    ) -> ModelCloudDelegationStatus:
        """Read one workflow's current lifecycle state.

        ``max_timeout_seconds`` lowers this request's timeout, never raises it.
        """
        response = self._request(
            "GET",
            f"/v1/workflows/{workflow_id}/status",
            json_body=None,
            operation="read the delegation status",
            max_timeout_seconds=max_timeout_seconds,
        )
        self._raise_for_status(response, operation="read the delegation status")
        return ModelCloudDelegationStatus.model_validate(self._json(response))

    def poll_until_terminal(
        self,
        workflow_id: str,
        *,
        deadline_seconds: float,
        deadline_source: str | None = None,
        interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
        max_interval_seconds: float = DEFAULT_MAX_POLL_INTERVAL_SECONDS,
        sleep_fn: Callable[[float], None] = time.sleep,
        monotonic_fn: Callable[[], float] = time.monotonic,
        jitter_fn: Callable[[], float] = random.random,
    ) -> ModelCloudDelegationStatus:
        """Poll ``status`` until it is terminal or the wall-clock budget is spent.

        The budget is wall clock, not a poll count, because the cadence is not
        constant: it grows from ``interval_seconds`` toward
        ``max_interval_seconds``, and a throttled poll waits longer still. A
        count would mean a customer who asked for five minutes got a different
        number of minutes depending on how hard the gateway pushed back.

        Each status request's timeout is capped by the time left, and no poll
        starts once none is left (OMN-18296).

        Returns the last status observed. ``failed`` ends the loop on the spot:
        it is a terminal answer, and continuing to poll it would turn a legible
        runtime failure (a quota-dead model key, say) into an indistinguishable
        timeout.

        A 429 is NOT such an answer. It is the gateway declining to be asked,
        so the loop waits -- ``Retry-After`` if the gateway named one, an
        exponentially growing jittered wait if it did not -- and asks again.
        Throttled polls consume the budget like any other wait; they never end
        the loop, and they never produce a verdict.

        Args:
            workflow_id: The submitted workflow.
            deadline_seconds: Total wall-clock budget for reaching a terminal
                state, measured from the first poll, less whatever ``submit``
                waited out before the gateway accepted the workflow.
            deadline_source: Where the budget came from, named verbatim in the
                timeout error. A caller that took it from the platform's own
                declared completion bound says so, so the customer can tell
                "my client gave up early" from "the platform was supposed to
                have closed this out by now and did not" — two facts with
                different owners that a bare number cannot distinguish
                (OMN-18296).
            interval_seconds: The starting cadence.
            max_interval_seconds: The ceiling the cadence backs off toward.
            sleep_fn: Injected so tests do not wait.
            monotonic_fn: Injected so tests own the clock.
            jitter_fn: Returns a value in ``[0, 1)``. Injected so a test's
                backoff is exact rather than merely bounded.

        Raises:
            ModelOnexError: ``TIMEOUT_EXCEEDED`` if the budget runs out with the
                workflow still non-terminal. The workflow id is included so the
                customer can retrieve it later, and a run that spent its budget
                being throttled says so -- "still running" and "never asked"
                are different facts and the message must not merge them.
            ModelOnexError: a poll failed. The message names the bound and the
                failure; the code is the failure's own, or
                ``TIMEOUT_EXCEEDED`` if the bound was spent by then.
        """
        started_at = monotonic_fn() - self._submit_waited_seconds
        self._poll_ends_at = started_at + deadline_seconds
        last: ModelCloudDelegationStatus | None = None
        interval = interval_seconds
        throttle_base: float | None = None
        throttled_polls = 0

        remaining = deadline_seconds
        while remaining > 0.0:
            try:
                last = self.status(workflow_id, max_timeout_seconds=remaining)
            except CloudDelegationThrottledError as throttled:
                throttled_polls += 1
                throttle_base, wait = next_throttle_pause(
                    previous=throttle_base,
                    retry_after_seconds=throttled.retry_after_seconds,
                    floor=interval,
                    minimum=DEFAULT_POLL_INTERVAL_SECONDS,
                    jitter_fn=jitter_fn,
                )
            except ModelOnexError as failed:
                elapsed = monotonic_fn() - started_at
                raise ModelOnexError(
                    poll_failure_note(
                        workflow_id,
                        failed.message,
                        elapsed_seconds=elapsed,
                        deadline_seconds=deadline_seconds,
                        deadline_source=deadline_source,
                        observed=last.status if last is not None else "unknown",
                    ),
                    error_code=EnumCoreErrorCode.TIMEOUT_EXCEEDED
                    if elapsed >= deadline_seconds
                    else failed.error_code,
                ) from failed
            else:
                if last.status in TERMINAL_STATUSES:
                    return last
                # A poll the gateway answered means the window has room again.
                throttle_base = None
                wait = interval
                interval = min(interval * _POLL_BACKOFF_FACTOR, max_interval_seconds)

            sleep_fn(
                max(0.0, min(wait, deadline_seconds - (monotonic_fn() - started_at)))
            )
            remaining = deadline_seconds - (monotonic_fn() - started_at)

        observed = last.status if last is not None else "unknown"
        throttle_note = poll_throttle_note(throttled_polls)
        # A budget the caller chose and the platform's own declared bound are
        # different facts about the same elapsed time, and the customer's next
        # move differs: the first says wait longer, the second says the runtime
        # owed a terminal and did not deliver one. Say which this was.
        budget_note = poll_budget_note(
            deadline_seconds, deadline_source, observed, workflow_id
        )
        raise ModelOnexError(
            f"delegation {workflow_id} was still '{observed}' after "
            f"{deadline_seconds:g}s and did not reach a terminal state."
            f"{budget_note}{throttle_note}",
            error_code=EnumCoreErrorCode.TIMEOUT_EXCEEDED,
        )

    def receipt(
        self,
        workflow_id: str,
        *,
        runner_identity: str,
        budget_seconds: float | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        monotonic_fn: Callable[[], float] = time.monotonic,
        jitter_fn: Callable[[], float] = random.random,
    ) -> ModelCloudDelegationReceipt:
        """Fetch the signed receipt for a terminal workflow.

        ``runner_identity`` is required by the endpoint and lands in the
        receipt's ``verifier`` field. A 429 is back-pressure, as on the status
        poll (OMN-27696): wait ``Retry-After`` or the jittered backoff and ask
        again, within ``budget_seconds``; past it the throttled error is raised.
        """
        started_at = monotonic_fn()
        # OMN-27740: unset, the budget is what the poll left of its deadline.
        budget_seconds = receipt_budget(budget_seconds, self._poll_ends_at, started_at)
        base: float | None = None
        refused = 0
        while True:
            response = self._request(
                "GET",
                f"/v1/workflows/{workflow_id}/receipt",
                json_body=None,
                operation="fetch the delegation receipt",
                params={"runner_identity": runner_identity},
            )
            try:
                self._raise_for_status(
                    response, operation="fetch the delegation receipt"
                )
            except CloudDelegationThrottledError as throttled:
                refused += 1
                remaining = budget_seconds - (monotonic_fn() - started_at)
                if remaining <= 0.0:
                    raise CloudDelegationThrottledError(
                        receipt_refusal(throttled.message, refused, budget_seconds),
                        retry_after_seconds=throttled.retry_after_seconds,
                    ) from throttled
                base, wait = next_throttle_pause(
                    previous=base,
                    retry_after_seconds=throttled.retry_after_seconds,
                    floor=DEFAULT_POLL_INTERVAL_SECONDS,
                    minimum=DEFAULT_POLL_INTERVAL_SECONDS,
                    jitter_fn=jitter_fn,
                )
                sleep_fn(min(wait, remaining))
                continue
            return ModelCloudDelegationReceipt.model_validate(self._json(response))

    # -- internals ---------------------------------------------------------

    def _headers(self, *, has_body: bool) -> dict[str, str]:
        headers = {
            _API_KEY_HEADER: self._api_key.get_secret_value(),
            "accept": "application/json",
        }
        if has_body:
            headers["content-type"] = "application/json"
        return headers

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None,
        operation: str,
        params: dict[str, str] | None = None,
        max_timeout_seconds: float | None = None,
    ) -> httpx.Response:
        """Issue one request, translating an unreached server into an error.

        A server that was not reached has no status to classify, and inventing
        one (a synthetic 503) would be indistinguishable from a real server
        answering 503 — the difference between "refused" and "not there".
        """
        try:
            return self._client.request(
                method,
                f"{self._base_url}{path}",
                json=json_body,
                params=params,
                headers=self._headers(has_body=json_body is not None),
                timeout=self._timeout
                if max_timeout_seconds is None
                else min(self._timeout, max_timeout_seconds),
            )
        except httpx.HTTPError as exc:
            raise ModelOnexError(
                f"could not reach the OmniNode gateway at {self._base_url} to "
                f"{operation} ({type(exc).__name__}). Check the base URL and "
                "your network; this is not a credential problem.",
                error_code=EnumCoreErrorCode.NETWORK_ERROR,
            ) from exc

    @staticmethod
    def _json(response: httpx.Response) -> dict[str, Any]:
        try:
            body = response.json()
        except ValueError as exc:
            raise ModelOnexError(
                f"the gateway answered {response.status_code} with a body that "
                "is not JSON.",
                error_code=EnumCoreErrorCode.PARSING_ERROR,
            ) from exc
        if not isinstance(body, dict):
            raise ModelOnexError(
                "the gateway answered with a JSON value that is not an object.",
                error_code=EnumCoreErrorCode.PARSING_ERROR,
            )
        return body

    def _raise_for_status(self, response: httpx.Response, *, operation: str) -> None:
        """Turn a non-2xx into the narrowest honest message for this caller."""
        if 200 <= response.status_code < 300:
            return

        detail = gateway_detail(response)

        if response.status_code in (401, 403):
            raise ModelOnexError(
                f"the gateway rejected the API key ({response.status_code}) when asked "
                f"to {operation}. A key is valid only at the gateway that minted it, "
                f"and this call went to {self._base_url}; the key may also be revoked "
                f"or truncated on paste. To replace it, {_LOGIN_HINT}.",
                error_code=EnumCoreErrorCode.AUTHENTICATION_ERROR,
            )

        if response.status_code == 400 and is_fenced(response):
            raise ModelOnexError(
                f"the gateway declares workflow type "
                f"'{CLOUD_DELEGATION_WORKFLOW_TYPE}' but has it FENCED — it is "
                f"deliberately not servable right now, so this is an operator "
                f"state, not a fault in your request. Gateway detail: {detail}",
                error_code=EnumCoreErrorCode.UNSUPPORTED_OPERATION,
            )

        if response.status_code == 429:
            raise CloudDelegationThrottledError(
                f"the gateway answered 429 when asked to {operation} — a rate "
                f"limit or a plan quota. Gateway detail: {detail}",
                retry_after_seconds=retry_after_seconds(response),
            )

        if 400 <= response.status_code < 500:
            raise ModelOnexError(
                f"the gateway refused the request to {operation} with "
                f"{response.status_code}. Gateway detail: {detail}",
                error_code=EnumCoreErrorCode.INVALID_INPUT,
            )

        raise ModelOnexError(
            f"the gateway failed to {operation} with {response.status_code}. "
            f"Gateway detail: {detail}",
            error_code=EnumCoreErrorCode.SERVICE_UNAVAILABLE,
        )
