# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_secret_reading_effect.runtime_secret_reading_tick [--probe]``.

The host installer's tick form of the hourly secret reading: one pass resolves every declared consumer's key and
appends the piece 5 row, exactly as ``python -m omnimarket.nodes.node_secret_reading_effect read`` does. ``--probe``
loads the overlay and prints ``PROBE ok``: it reads no key, builds no appender and writes nothing (the installer runs
a probe before it loads the unit). ``--omni-home`` and ``--state-dir`` are the installer's tick arguments; the reading
takes its settings from the overlay and its environment, not from them.

Exit codes are the node's own: 0 the row was written, 1 the run or its row failed, 3 a deployment fact is missing.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from omnimarket.nodes.node_secret_reading_effect.runtime_secret_reading import (
    main as reading_main,
)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="secret-reading-tick", description=__doc__)
    parser.add_argument("--omni-home", default="")
    parser.add_argument("--state-dir", default="")
    parser.add_argument("--probe", action="store_true")
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    if args.probe:
        return reading_main(["overlay-check"])
    return reading_main(["read"])


if __name__ == "__main__":
    raise SystemExit(main())
