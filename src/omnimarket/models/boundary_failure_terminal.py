"""The runtime boundary failure terminals a projection writer skips (OMN-18389, OMN-27387)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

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
    """
    envelope = data.get("_envelope")
    if (
        isinstance(envelope, Mapping)
        and envelope.get("payload_type") == BOUNDARY_FAILURE_TERMINAL_PAYLOAD_TYPE
    ):
        return True
    return _is_publisher_malformed_command_terminal(data)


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
