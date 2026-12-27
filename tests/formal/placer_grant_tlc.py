# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run TLC over the placer_grant matrix, one config at a time.

Usage: ``TLA2TOOLS_JAR=<tla2tools.jar> python3 tests/formal/placer_grant_tlc.py``
rewrites docs/formal/placer_grant/results/. Java: ``JAVA``, then ``java`` on PATH.
Every run uses ``-Xmx4g``, at most 4 workers and states on disk, and a run that
does not end within 9 minutes is recorded as not proven. Broken versions and
witnesses use one worker, so their counterexample is a shortest one. Each broken
version also has a control: the same environment and rule with the knob at its
design value, which must pass.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from tests.formal.placer_start_tlc import STANDARD_MODULE, STATES, VOLATILE, sha

FORMAL = Path(__file__).resolve().parents[2] / "docs" / "formal"
MODEL_DIR = FORMAL / "placer_grant"
MODULES = (
    MODEL_DIR / "PlacerGrant.tla",
    MODEL_DIR / "PausedBefore.tla",
    FORMAL / "placer_start" / "PlacerStart.tla",
)
RUN_LIMIT_SECONDS = 540
PASS = "PASS"
NOT_PROVEN = "NOT-PROVEN"
ASSUMPTIONS = ("A-CAS", "A-FENCE", "A-DELIVERY")

DESIGN = (
    "Model",
    "Model_dup",
    "Model_lost",
    "Model_down",
    "Model_wide",
    "PausedAfter",
)
# config -> (temporal property, extra assumptions, expected to hold)
LIVENESS = {
    "live_undisturbed": ("UndisturbedSettles", ("A-FAIR", "A-PATIENCE"), True),
    "live_held": ("HeldIsReported", ("A-FAIR",), True),
    "live_refuses_all": ("UndisturbedSettles", ("A-FAIR", "A-PATIENCE"), False),
    "live_held_never_reviewed": ("HeldIsReported", ("A-FAIR",), False),
}
# broken version -> (the one knob it changes, its design value, the rule it violates)
MUTATIONS = {
    "mut_two_grants": ("IdentityBeforeSend", "TRUE", "AtMostOneStart"),
    "mut_grant_not_written": ("GrantWritten", "TRUE", "NoStaleExec"),
    "mut_expiry_before_lock": ("ExpiryAfterLock", "TRUE", "NoGrantAfterExpiry"),
    "mut_equal_text_keeps_revision": ("RevisionGrows", "TRUE", "NoStaleExec"),
    "mut_answer_again": ("OneAnswer", "TRUE", "OneAnswerPerGrant"),
    "mut_takeover_drops_mark": ("TakeoverKeepsMark", "TRUE", "AtMostOneStart"),
    "mut_reset_lowers_send": ("SendNoGrows", "TRUE", "NoStaleExec"),
    "mut_inline_after_lost_confirm": ("HoldOnLostConfirm", "TRUE", "AtMostOneStart"),
    "mut_local_after_lost_ack": ("NoLocalFallback", "TRUE", "AtMostOneStart"),
    "mut_cloud_without_grant": ("CloudNeedsGrant", "TRUE", "NoExecWithoutItsGrant"),
    "mut_settle_by_lane": ("SettleBy", '"identity"', "NoStaleSettle"),
    "mut_settle_by_time": ("SettleBy", '"identity"', "NoStaleSettle"),
    "mut_settle_by_only_receipt": ("SettleBy", '"identity"', "NoStaleSettle"),
    "mut_last_read": ("Fence", "TRUE", "NoStaleExec"),
    "mut_takeover_unrevoked": ("TakeoverNeedsDecided", "TRUE", "NoStaleExec"),
}
# the version that refuses everything: it passes "never done", so it fails the witness
REFUSES_ALL = "mut_refuses_all"
WITNESSES = {
    "wit_undisturbed_settled": "NeverDone",
    "wit_denied_after_takeover": "NeverDeniedAfterTakeover",
    "wit_fence_refused": "NeverFenceRefused",
    "wit_revoked_then_settled": "NeverRevokedThenSettled",
    "wit_held_target_down": "NeverHeldReported",
    "wit_dead_with_slot": "NeverDeadWithSlot",
    "wit_late_reply_after_takeover": "NeverLateReplyAfterTakeover",
    "wit_late_reply_after_replacement": "NeverLateReplyAfterReplacement",
    "wit_late_receipt": "NeverLateReceipt",
}
# the paused launcher in the finished model: it starts, which is the gap
PAUSED_BEFORE = "PausedBefore"
CONTROLS = {f"ctl_{name[4:]}": name for name in MUTATIONS}
EXPECTED = {
    PAUSED_BEFORE: "VIOLATED NoStartAfterTakeover",
    **dict.fromkeys(DESIGN, PASS),
    **{
        name: PASS if holds else f"VIOLATED {rule}"
        for name, (rule, _, holds) in LIVENESS.items()
    },
    **{name: f"VIOLATED {rule}" for name, (_, _, rule) in MUTATIONS.items()},
    **dict.fromkeys(CONTROLS, PASS),
    REFUSES_ALL: PASS,
    **{name: f"VIOLATED {rule}" for name, rule in WITNESSES.items()},
}


def module_of(name: str) -> str:
    return "PausedBefore.tla" if name == PAUSED_BEFORE else "PlacerGrant.tla"


def config_text(name: str) -> str:
    """The committed config; a control is its broken version with the knob restored."""
    if name not in CONTROLS:
        return (MODEL_DIR / f"{name}.cfg").read_text(encoding="utf-8")
    mutant = CONTROLS[name]
    knob, design, _ = MUTATIONS[mutant]
    text, count = re.subn(rf"\b{knob} = \S+", f"{knob} = {design}", config_text(mutant))
    if count != 1:
        raise SystemExit(f"{mutant}: knob {knob} not set exactly once")
    return text


def assumptions(name: str) -> tuple[str, ...]:
    if name == PAUSED_BEFORE:
        return ("A-CAS", "A-DELIVERY of the finished model")
    return ASSUMPTIONS + LIVENESS.get(name, ("", (), True))[1]


def verdict(name: str, text: str) -> str:
    if "\nexit=0\n" in text and "No error has been found" in text:
        return PASS
    violated = re.search(
        r"(?:Invariant|Action property) ([A-Za-z0-9_]+) is violated", text
    )
    if violated:
        return f"VIOLATED {violated.group(1)}"
    if name in LIVENESS and re.search(r"Temporal propert\w+ .*violated", text):
        return f"VIOLATED {LIVENESS[name][0]}"
    return NOT_PROVEN


def run(name: str, jar: str, work: Path, results: Path) -> str:
    """One checker run; writes ``<name>.out`` at once and returns the summary row."""
    java = os.environ.get("JAVA") or shutil.which("java")
    if not java:
        raise SystemExit("no java")
    for source in MODULES:
        shutil.copy(source, work / source.name)
    config = work / f"{name}.cfg"
    config.write_text(config_text(name), encoding="utf-8")
    single = name not in DESIGN and name not in LIVENESS and name not in CONTROLS
    command = [
        java, "-Xmx4g", "-XX:+UseParallelGC", "-cp", jar, "tlc2.TLC",
        "-config", config.name, "-workers", "1" if single else "4",
        "-metadir", str(work / "states" / name), "-cleanup",
        "-noGenerateSpecTE", "-lncheck", "final", module_of(name),
    ]  # fmt: skip
    started = time.monotonic()
    try:
        proc = subprocess.run(
            command,
            cwd=work,
            capture_output=True,
            text=True,
            check=False,
            timeout=RUN_LIMIT_SECONDS,
        )
        output, code = proc.stdout + proc.stderr, str(proc.returncode)
    except subprocess.TimeoutExpired:
        output, code = "not finished within the run limit\n", "none"
    seconds = round(time.monotonic() - started)
    kept = [
        STANDARD_MODULE.sub(r"\1.tla", line).replace(f"{work}/", "")
        for line in output.splitlines()
        if not VOLATILE.match(line)
    ]
    text = "\n".join(kept) + f"\nexit={code}\n"
    out = results / f"{name}.out"
    out.write_text(text, encoding="utf-8")
    found = STATES.findall(text)
    states, distinct = found[-1] if found else ("unknown", "unknown")
    return (
        f"{name} cfg_sha256={sha(config)} out_sha256={sha(out)} "
        f"states={states} distinct={distinct} seconds={seconds} "
        f"assumes={','.join(assumptions(name))} result={verdict(name, text)}"
    )


def main(argv: list[str]) -> int:
    jar = os.environ.get("TLA2TOOLS_JAR")
    if not jar:
        raise SystemExit("set TLA2TOOLS_JAR")
    results = MODEL_DIR / "results"
    results.mkdir(exist_ok=True)
    summary = results / "SUMMARY.txt"
    header = [f"tlc: jar_sha256={sha(Path(jar))}"] + [
        f"model: {m.name} sha256={sha(m)}" for m in MODULES
    ]
    rows: dict[str, str] = {}
    wrong = []
    if argv and summary.exists():  # keep rows recorded for these same modules
        lines = summary.read_text(encoding="utf-8").splitlines()
        if lines[: len(header)] == header:
            rows = {line.split(" ", 1)[0]: line for line in lines[len(header) :]}
    with tempfile.TemporaryDirectory() as tmp:
        for name in argv or list(EXPECTED):
            rows[name] = run(name, jar, Path(tmp), results)
            summary.write_text(
                "\n".join(header + list(rows.values())) + "\n", encoding="utf-8"
            )
            sys.stdout.write(rows[name] + "\n")
            sys.stdout.flush()
            if not rows[name].endswith(f"result={EXPECTED[name]}"):
                wrong.append(name)
    if wrong:
        sys.stderr.write(f"not the expected result: {' '.join(wrong)}\n")
    return 1 if wrong else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
