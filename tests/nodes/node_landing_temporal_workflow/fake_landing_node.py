# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A recorded stand-in for the bus tick node (decide) and the merge command (act).

Each call appends ``<role>:<step key>`` to FAKE_LOG when it starts and ``done-<role>:<step key>`` when it ends, so a
test counts how often each step ran and finished. While the file FAKE_HANG names exists, the role FAKE_HANG_ROLE waits.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path


def main() -> int:
    role = sys.argv[1]
    step = json.loads(sys.stdin.read())
    log = Path(os.environ["FAKE_LOG"])
    key = f"{role}:{step['step_key']}"
    if role == "act":
        key = f"act:{step['action']['kind']}:{step['action']['subject']}"
    with log.open("a", encoding="utf-8") as fh:
        fh.write(key + "\n")
    hang = os.environ.get("FAKE_HANG", "")
    if hang and os.environ.get("FAKE_HANG_ROLE", "") == role:
        while Path(hang).exists():
            time.sleep(0.1)
    if role == "decide":
        answer = {
            "status": "completed",
            "actions": [
                {"kind": "merge", "subject": "OmniNode-ai/omnimarket#1"},
                {"kind": "rerun", "subject": "OmniNode-ai/omnimarket#2"},
                {"kind": "merge", "subject": "OmniNode-ai/omnimarket#3"},
            ],
            "correlation_id": "c-1",
        }
    else:
        answer = {"merged": step["action"]["subject"]}
    with log.open("a", encoding="utf-8") as fh:
        fh.write("done-" + key + "\n")
    sys.stdout.write(json.dumps(answer) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
