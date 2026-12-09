# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scan's ledger read failure, with the setting a refusal by the read command's client configuration lacks."""

from __future__ import annotations

_CONFIGURATION_REFUSAL = "ProtocolConfigurationError"
_READ_COMMAND_SETTING = "ONEX_LEDGER_BUS_READ_COMMAND"


def ledger_read_failure(error: str) -> OSError:
    """The error one failed ledger read raises.

    The read command prints only the class of a refusal it does not own the words of, so a
    ``ProtocolConfigurationError`` reaches the scan as a bare class name. That class means the command could not build its
    bus client from the process it runs in: the settings it reads are the stored dev lane identity and, without one,
    ``KAFKA_SASL_USERNAME`` and ``KAFKA_SASL_PASSWORD``. The text names them so the log line points at a setting.
    """
    if error.endswith(f":{_CONFIGURATION_REFUSAL}"):
        return OSError(
            f"ledger read: {error}: the command in {_READ_COMMAND_SETTING} could not build its bus client; "
            "it needs the stored dev lane identity or KAFKA_SASL_USERNAME and KAFKA_SASL_PASSWORD in its environment"
        )
    return OSError(f"ledger read: {error}")
