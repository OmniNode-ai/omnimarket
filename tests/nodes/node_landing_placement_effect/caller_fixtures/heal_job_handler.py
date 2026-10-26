# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
from __future__ import annotations

import re
import subprocess
from pathlib import Path

_FAILED_HOOK_RE = re.compile(r"^- hook id: (\S+)$", re.MULTILINE)


def raise_commit_failure(res: subprocess.CompletedProcess[str], kept: Path) -> None:
    """Raise for a heal commit that exited nonzero, naming the hooks that failed first, the whole output kept in ``kept``.

    pre-commit prints a failed hook's ``- hook id:`` and output where the hook ran, then every hook after it, so the last
    200 characters of the output, the error this raised before (OMN-19998), named only hooks it skipped: 75 heal commits
    failed so from 2026-10-18 to 2026-10-20, omnibase_infra#5165 and #5167 among them, and no record named the hook. With
    no hook id the message is the output's tail, as before."""
    if res.returncode == 0:
        return
    text = (res.stdout or "") + (res.stderr or "")
    try:
        kept.write_text(text, encoding="utf-8")
        where = f" (output in {kept.name})"
    except OSError:
        where = ""
    hooks = list(dict.fromkeys(_FAILED_HOOK_RE.findall(text)))
    if not hooks:
        raise RuntimeError(
            f"git commit exited {res.returncode}: {text.strip()[-200:]}{where}"
        )
    first = text[text.index(f"- hook id: {hooks[0]}") :].split("\n\n", 2)
    said = " ".join(first[1].split()) if len(first) > 1 else ""
    raise RuntimeError(
        f"git commit exited {res.returncode}: hook {', '.join(hooks)} failed{where}: {said}"[
            :400
        ]
    )
