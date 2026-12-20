"""The runtime boundary failure terminals a projection writer skips (OMN-18389, OMN-27387)."""

from __future__ import annotations

import logging
import threading
from collections import Counter
from collections.abc import Mapping
from typing import Any, Final

logger = logging.getLogger(__name__)

#: The wire ``payload_type`` the runtime's auto-wiring boundary stamps on the
#: terminal it publishes when it refuses a command before any handler runs
#: (``omnibase_infra.runtime.boundary_failure_terminal``). Spelled here because
#: the name is the wire contract and this package does not import the runtime.
BOUNDARY_FAILURE_TERMINAL_PAYLOAD_TYPE: Final[str] = "ModelBoundaryFailureTerminal"


def is_boundary_failure_terminal(data: Mapping[str, Any]) -> bool:
    """Whether this delivery is the runtime's answer to a refused command.

    OMN-18389. Such a terminal rides a contract's own failure topic but is not a
    record of the work that topic describes: it carries a failure class and
    code, no ``task_type``, no tenant, no attempts. Keyed on the
    ``payload_type`` the emitter stamps on the wire envelope (on the runner seam
    :func:`unwrap_envelope` hands that envelope back under ``_envelope``), or, for
    the publisher-malformed command terminal that stamps none (OMN-27387), on its
    typed ``failure_class`` and ``origin_topic``. A terminal that names neither is
    still malformed.

    OMN-27557: on the dev runtime every delegate-skill-failed event the delegation
    projection group read in ten minutes (113 of 113) carried a ``failure_code``
    (``ONEX_CORE_345`` or ``ONEX_CORE_095``) and no ``task_type``, so each one
    opened a pool, failed a dispatch and routed to the dead letter topic. A
    ``failure_code`` with no ``task_type`` is that same answer to a refused
    command and counts here too.
    """
    envelope = data.get("_envelope")
    if (
        isinstance(envelope, Mapping)
        and envelope.get("payload_type") == BOUNDARY_FAILURE_TERMINAL_PAYLOAD_TYPE
    ):
        return True
    return _is_publisher_malformed_command_terminal(
        data
    ) or _is_failure_code_without_task_type(data)


#: OMN-27387: the ``failure_class`` the runtime's ``ModelMalformedCommandTerminal``
#: carries (a ``Literal`` there) when it refuses a command whose envelope or
#: payload failed validation, before any handler ran.
PUBLISHER_MALFORMED_FAILURE_CLASS: Final[str] = "publisher_malformed"


def _is_publisher_malformed_command_terminal(data: Mapping[str, Any]) -> bool:
    """Whether this delivery is the runtime's ``ModelMalformedCommandTerminal``.

    OMN-27387. That terminal rides the same failure topic with a null wire
    ``payload_type``, and the deployed KERNEL seam hands a handler no
    ``_envelope`` at all, so the envelope key cannot name it. It is named by the
    typed fields the emitter always writes: ``failure_class`` is the literal
    ``publisher_malformed`` and ``origin_topic`` is the refused command's topic.
    A delivery that names a ``task_type`` is a delegation terminal and never
    matches, so a malformed delegation terminal is still refused.
    """
    if data.get("failure_class") != PUBLISHER_MALFORMED_FAILURE_CLASS:
        return False
    origin_topic = data.get("origin_topic")
    if not isinstance(origin_topic, str) or not origin_topic.strip():
        return False
    return not data.get("task_type")


def _is_failure_code_without_task_type(data: Mapping[str, Any]) -> bool:
    """Whether this delivery carries a runtime failure code and no ``task_type`` (OMN-27557)."""
    failure_code = data.get("failure_code")
    if not isinstance(failure_code, str) or not failure_code.strip():
        return False
    return not data.get("task_type")


_acknowledged: Counter[str] = Counter()
_acknowledged_lock = threading.Lock()


def acknowledge_boundary_failure_terminal(
    data: Mapping[str, Any], *, node: str, fallback_id: str = ""
) -> bool:
    """Count and log a boundary failure terminal and answer True; answer False for any other delivery.

    OMN-27557. Called by a projection writer before it opens a pool, dispatches
    or routes to a dead letter topic, so the consumer commits the offset at the
    cost of one dictionary read. The count is per ``node`` and
    ``failure_code`` and is read back with :func:`acknowledged_boundary_failure_counts`.
    """
    if not is_boundary_failure_terminal(data):
        return False
    failure_code = str(data.get("failure_code") or "none")
    with _acknowledged_lock:
        _acknowledged[f"{node}:{failure_code}"] += 1
        total = _acknowledged[f"{node}:{failure_code}"]
    logger.info(
        "OMN-27557: acknowledged boundary failure terminal "
        "(node=%s, failure_code=%s, correlation_id=%s, acknowledged=%d)",
        node,
        failure_code,
        data.get("correlation_id", fallback_id),
        total,
    )
    return True


def acknowledged_boundary_failure_counts() -> dict[str, int]:
    """The acknowledged terminals so far, keyed ``<node>:<failure_code>``."""
    with _acknowledged_lock:
        return dict(_acknowledged)
