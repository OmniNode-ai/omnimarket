# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_onex_install_canary_effect`` - the nightly install canary (OMN-19454, OMN-25070).

Installs onex in an empty HOME with the marketplace file's install line and runs the canary's stages through
``run_canary``; ``--model-url`` and ``--container-image`` select the real-model run in a clean container. The summary is written to ``--summary-json`` and printed. Exit 0 when every stage passed, 1 when one
failed. Standard library only except to start a container: the nightly workflow runs it with the runner's plain ``python3`` and this checkout's
``src`` on ``PYTHONPATH``.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from omnimarket.nodes.node_onex_install_canary_effect.cli_container_run import (
    run_container_on_engine,
)
from omnimarket.nodes.node_onex_install_canary_effect.handlers import (
    canary_stages as canary,
)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--marketplace-json", required=True, type=Path)
    parser.add_argument("--work-dir", type=Path)
    parser.add_argument("--plant-bad-pin", action="store_true")
    parser.add_argument(
        "--pass-env",
        action="append",
        default=[],
        metavar="NAME",
        help="copy this variable into the install environment (repeatable)",
    )
    parser.add_argument(
        "--model-url",
        help="a model server's address: run onex setup against it and ask it one question, in place of the stub",
    )
    parser.add_argument("--model", help="the model that server runs")
    parser.add_argument(
        "--container-image",
        help="run the whole canary inside a new container of this image (Ubuntu with uv); needs the repository's environment (uv run)",
    )
    parser.add_argument("--summary-json", required=True, type=Path)
    args = parser.parse_args(argv)
    summary = canary.run_canary(
        args.marketplace_json,
        args.work_dir,
        args.plant_bad_pin,
        args.pass_env,
        args.model_url,
        args.container_image,
        args.model,
        run_container_on_engine,
    )
    rendered = json.dumps(summary, indent=2) + "\n"
    args.summary_json.parent.mkdir(parents=True, exist_ok=True)
    args.summary_json.write_text(rendered, encoding="utf-8")
    sys.stdout.write(rendered)
    return 1 if summary["failed_stage"] is not None else 0


if __name__ == "__main__":
    raise SystemExit(main())
