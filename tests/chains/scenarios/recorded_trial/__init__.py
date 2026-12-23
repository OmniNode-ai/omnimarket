# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Recorded scenario trial over effect, reducer and orchestrator nodes (OMN-28227).

The cases, their expected values and the planted faults are recorded data from a trial
run before the runner could judge these nodes. The pull request lander cases were
written against a lander tree that was not merged, so a lander case can name behaviour
the node on this branch does not have. Such a case stays recorded and is listed, and no
expected value is changed to make a case pass. The GitHub effect cases bind only the
transport, because the handler on this branch takes no gate or pending-command argument.
"""
