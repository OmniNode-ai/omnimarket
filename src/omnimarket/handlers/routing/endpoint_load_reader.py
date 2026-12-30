# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Read each declared lab model server's waiting-request count (OMN-26534).

The routing overlay declares the lab model endpoints (``local_endpoints``, bound
onto the contract's local rungs) and ``placement`` names which of them share a
rung's traffic. Nothing here names a host: the endpoints to read are the ones
those declarations already carry, and :func:`endpoint_load_targets` derives them.

The read is the caller's I/O boundary. :func:`read_endpoint_load` scrapes each
server's Prometheus ``/metrics`` once, in parallel; a server that answers with no
waiting counter there (an oMLX server answers 404) is asked for its
``/api/status`` form instead (OMN-19215). It returns a
``ModelEndpointLoadSnapshot`` that is then passed INTO routing as an input, so
the pick itself stays a pure function of that snapshot. It never raises: a
server that cannot be read is recorded as unreadable with the reason, and the
pick skips it (or, when every server is unreadable, keeps its existing choice).
A server that gave no HTTP answer at all is also recorded as not answering, which
takes it out of selection by order too.

OMN-18925: that reading costs the whole read timeout, so every fetch goes through
the handler the model call effect's contract names under ``unanswered_load_read``,
which does not ask a URL again for the stored time after it gave no answer.
"""

from __future__ import annotations

import functools
import inspect
import json
import re
from collections.abc import Callable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from itertools import repeat
from typing import TYPE_CHECKING, cast
from urllib.parse import urlsplit

import httpx

from omnimarket.handlers.container.container_overlay_dependencies import (
    packaged_factory,
)
from omnimarket.models.delegation.model_endpoint_load import ModelEndpointLoad
from omnimarket.models.delegation.model_endpoint_load_snapshot import (
    ModelEndpointLoadSnapshot,
)

if TYPE_CHECKING:
    from omnimarket.nodes.node_delegation_routing_reducer.models.model_delegation_config import (
        ModelDelegationConfig,
    )
    from omnimarket.nodes.node_delegation_routing_reducer.models.model_tier_model import (
        ModelTierModel,
    )

#: The scrape's own read budget. A server that does not answer inside it is
#: recorded unreadable, so one hung host cannot delay a decision by more.
LOAD_READ_TIMEOUT_SECONDS = 2.0

#: vLLM's counter of requests accepted but not yet scheduled.
VLLM_WAITING_METRIC = "vllm:num_requests_waiting"
#: llama.cpp's counter of requests deferred because every slot was busy.
LLAMACPP_WAITING_METRIC = "llamacpp:requests_deferred"
#: The same two servers' counters of requests being worked on.
VLLM_RUNNING_METRIC = "vllm:num_requests_running"
LLAMACPP_RUNNING_METRIC = "llamacpp:requests_processing"

#: The status form's counts of requests waiting and being worked on (oMLX).
STATUS_WAITING_FIELD = "waiting_requests"
STATUS_RUNNING_FIELD = "active_requests"

#: One scrape sample line: name, optional label set, value.
_SAMPLE = re.compile(
    r"^(?P<name>[A-Za-z_:][A-Za-z0-9_:]*)(?:\{[^}]*\})?\s+(?P<value>\S+)\s*$"
)

#: Fetch a scrape body for a URL; raises ``httpx.HTTPError`` or ``OSError`` when
#: the server cannot be read. Tests pass their own.
MetricsFetch = Callable[[str], str]


def _parse_count(scrape: str, metrics: tuple[str, ...]) -> int | None:
    """The first of ``metrics`` a Prometheus scrape carries, or ``None`` when it has none.

    A counter reported once per engine (label set) is summed.
    """
    totals: dict[str, float] = {}
    for line in scrape.splitlines():
        match = _SAMPLE.match(line)
        if match is None or match["name"] not in metrics:
            continue
        try:
            value = float(match["value"])
        except ValueError:
            continue
        totals[match["name"]] = totals.get(match["name"], 0.0) + value
    for name in metrics:
        if name in totals:
            return max(0, round(totals[name]))
    return None


def parse_waiting_count(scrape: str) -> int | None:
    """The waiting-request count in a scrape: vLLM's counter, else llama.cpp's, else ``None``."""
    return _parse_count(scrape, (VLLM_WAITING_METRIC, LLAMACPP_WAITING_METRIC))


def parse_running_count(scrape: str) -> int | None:
    """The count of requests being worked on in a scrape, read the same way (OMN-28167)."""
    return _parse_count(scrape, (VLLM_RUNNING_METRIC, LLAMACPP_RUNNING_METRIC))


def metrics_url(endpoint_url: str) -> str:
    """The server's ``/metrics`` URL: the endpoint's own origin, the scrape path."""
    parts = urlsplit(endpoint_url)
    return f"{parts.scheme}://{parts.netloc}/metrics"


def status_url(endpoint_url: str) -> str:
    """The server's ``/api/status`` URL: the endpoint's own origin, the status path."""
    parts = urlsplit(endpoint_url)
    return f"{parts.scheme}://{parts.netloc}/api/status"


def skipping_silent[**P](
    select_by_order: Callable[P, ModelTierModel | None],
) -> Callable[P, ModelTierModel | None]:
    """Wrap a selection by order so it never takes a silent server over a read one.

    OMN-19215: when the pick is a backend ``load_state`` reads as not answering
    and another eligible backend of this tier can be read, the selection runs
    again without the silent ones. With none readable the pick is kept.
    """
    signature = inspect.signature(select_by_order)
    select_again = cast("Callable[..., ModelTierModel | None]", select_by_order)

    @functools.wraps(select_by_order)
    def select(*args: object, **kwargs: object) -> ModelTierModel | None:
        selected = select_again(*args, **kwargs)
        call = signature.bind(*args, **kwargs)
        call.apply_defaults()
        load_state: ModelEndpointLoadSnapshot | None = call.arguments["load_state"]
        if selected is None or load_state is None:
            return selected
        silent = load_state.unanswering()
        if selected.backend_ref not in silent:
            return selected
        tier_models: tuple[ModelTierModel, ...] = call.arguments["tier_models"]
        excluded: frozenset[str] = call.arguments["exclude_backend_refs"]
        call.arguments["tier_models"] = tuple(
            model
            for model in tier_models
            if (reading := load_state.load_of(model.backend_ref)) is not None
            and reading.readable
        )
        if select_again(*call.args, **call.kwargs) is None:
            return selected
        call.arguments["tier_models"] = tier_models
        call.arguments["exclude_backend_refs"] = excluded | silent
        return select_again(*call.args, **call.kwargs) or selected

    # The wrapper is typed as the wrapped function here; ``P.args`` inside the
    # closure reads to CodeQL as an unbound local.
    return cast("Callable[P, ModelTierModel | None]", select)


def ordered_refs(
    config: ModelDelegationConfig,
    placements: tuple[ModelDelegationConfig, object, bool] | None,
    tier_names: AbstractSet[str],
) -> tuple[str, ...]:
    """Every rung and entry of ``tier_names``; none unless a backend was placed.

    ``placements`` is the loader's record for the config it built: the config,
    its spread groups, and whether any backend was placed into it.
    """
    if placements is None or placements[0] is not config or not placements[2]:
        return ()
    return tuple(
        model.backend_ref
        for tier in config.tiers
        if tier.name in tier_names
        for model in tier.models
    )


def parse_status_counts(body: str) -> tuple[int | None, int | None]:
    """``(waiting, running)`` of a status form; ``None`` for a count it does not carry."""
    try:
        form = json.loads(body)
    except ValueError:
        return None, None
    if not isinstance(form, dict):
        return None, None

    def count(field: str) -> int | None:
        value = form.get(field)
        return value if type(value) is int and value >= 0 else None

    return count(STATUS_WAITING_FIELD), count(STATUS_RUNNING_FIELD)


def endpoint_load_targets(
    spread_peers: Mapping[str, Sequence[str]],
    endpoints: Mapping[str, object],
    ordered_refs: Sequence[str] = (),
) -> dict[str, str]:
    """``backend_ref -> endpoint_url`` of every spread member and ordered entry.

    ``ordered_refs`` are the entries taken by order (a fallback placement and the
    rungs beside it), read so a silent one can be skipped (OMN-19215).

    ``spread_peers`` is the routing config's spread groups (rung to its peers, in
    declaration order) and ``endpoints`` the resolved bifrost backends. A member
    with no complete endpoint is left out. Empty when nothing is spread or
    placed, so a deployment that declares one lab host reads nothing.
    """
    targets: dict[str, str] = {}
    refs = [ref for rung, peers in spread_peers.items() for ref in (rung, *peers)]
    for ref in (*refs, *ordered_refs):
        endpoint_url = getattr(endpoints.get(ref), "endpoint_url", None)
        if isinstance(endpoint_url, str) and endpoint_url:
            targets.setdefault(ref, endpoint_url)
    return targets


def _fetch_scrape(url: str) -> str:
    with (
        httpx.Client(  # no-contract-check: read-only Prometheus scrape boundary, injectable seam
            timeout=LOAD_READ_TIMEOUT_SECONDS
        ) as client
    ):
        response = client.get(url)
        response.raise_for_status()
        return response.text


def _read_one(ref: str, endpoint_url: str, fetch: MetricsFetch) -> ModelEndpointLoad:
    waiting: int | None = None
    running: int | None = None
    scrape_reason = (
        f"scrape carries neither {VLLM_WAITING_METRIC} nor {LLAMACPP_WAITING_METRIC}"
    )
    try:
        scrape = fetch(metrics_url(endpoint_url))
    except (httpx.TransportError, OSError) as exc:
        # No HTTP answer at all: asking the same server again would only wait again.
        return ModelEndpointLoad(
            backend_ref=ref,
            answering=False,
            reason=f"{type(exc).__name__}: {exc}"[:200],
        )
    except (httpx.HTTPError, ValueError) as exc:
        scrape_reason = f"{type(exc).__name__}: {exc}"
    else:
        waiting = parse_waiting_count(scrape)
        running = parse_running_count(scrape)
    if waiting is None:
        try:
            waiting, running = parse_status_counts(fetch(status_url(endpoint_url)))
        except (httpx.HTTPError, OSError, ValueError) as exc:
            status_reason = f"{type(exc).__name__}: {exc}"
        else:
            status_reason = f"status form carries no {STATUS_WAITING_FIELD}"
        if waiting is None:
            return ModelEndpointLoad(
                backend_ref=ref,
                reason=f"{scrape_reason[:120]}; {status_reason[:120]}",
            )
    return ModelEndpointLoad(backend_ref=ref, waiting=waiting, running=running)


def read_endpoint_load(
    targets: Mapping[str, str],
    *,
    as_of: datetime,
    fetch: MetricsFetch | None = None,
) -> ModelEndpointLoadSnapshot:
    """Scrape every target's waiting-request count, in parallel, as of ``as_of``.

    Readings keep the order of ``targets`` (declaration order). Never raises on a
    server that cannot be read; the reading says so and the pick skips it.
    """
    if not targets:
        return ModelEndpointLoadSnapshot(as_of=as_of)
    scrape = packaged_factory(
        "omnimarket.nodes.node_llm_delegation_call_effect",
        "unanswered_load_read",
        "factory",
    )().around(fetch or _fetch_scrape)
    with ThreadPoolExecutor(max_workers=len(targets)) as pool:
        return ModelEndpointLoadSnapshot(
            as_of=as_of,
            loads=tuple(pool.map(_read_one, targets, targets.values(), repeat(scrape))),
        )


__all__: list[str] = [
    "LLAMACPP_WAITING_METRIC",
    "LOAD_READ_TIMEOUT_SECONDS",
    "STATUS_RUNNING_FIELD",
    "STATUS_WAITING_FIELD",
    "VLLM_WAITING_METRIC",
    "MetricsFetch",
    "endpoint_load_targets",
    "metrics_url",
    "ordered_refs",
    "parse_running_count",
    "parse_status_counts",
    "parse_waiting_count",
    "read_endpoint_load",
    "skipping_silent",
    "status_url",
]
