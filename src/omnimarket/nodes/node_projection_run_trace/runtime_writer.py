# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Runtime dispatch entrypoint for the run-trace projection (OMN-28138).

It sits beside the node, not under handlers/: the handler DI gate bars a handler importing another
handler module, and this adapter is the one place the node names the shared runtime writer."""

from omnimarket.handlers.handler_projection_runtime_writer import (
    RuntimeProjectionWriter,
)
from omnimarket.nodes.node_projection_run_trace.handlers.handler_run_trace_writer import (
    RunTraceProjectionWriter,
)


class RunTraceRuntimeWriter(RuntimeProjectionWriter):
    """Apply the existing run-trace writer once for each runtime delivery."""

    runner_type = RunTraceProjectionWriter
