# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run TLC over the placer_start matrix, one config at a time.

Usage: ``TLA2TOOLS_JAR=<tla2tools.jar> python3 tests/formal/placer_start_tlc.py``
rewrites docs/formal/placer_start/results/. Java: ``JAVA``, then ``java`` on PATH.
Every run uses ``-Xmx4g``, at most 4 workers and states on disk, and a run that
does not end within 9 minutes is recorded as not proven. Mutations and witnesses
use one worker, so their counterexample is a shortest one.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

MODEL_DIR = Path(__file__).resolve().parents[2] / "docs" / "formal" / "placer_start"
MODEL = "PlacerStart.tla"
RUN_LIMIT_SECONDS = 540
PASS = "PASS"
ASSUMPTIONS = ("A-CAS", "A-DELIVERY")

DESIGN = ("Model", "Model_answers", "Model_wide")
LIVENESS = {
    "live_review": ("ReachesDoneOrReview", ("A-RECONCILE",)),
    "live_evidence": ("EvidenceResolves", ("A-RECONCILE", "A-EVIDENCE")),
}
# broken version -> (the one knob it sets FALSE, the one rule it violates)
MUTATIONS = {
    "mut_no_generation": ("GenerationChecked", "NoStaleSettle"),
    "mut_observer_settles": ("ObserverIsolated", "ObservationTouchesNothing"),
    "mut_mark_by_name": ("MarkComparesAll", "MarkedWhatWasRead"),
    "mut_second_send": ("OneSendPerMark", "AtMostOneStart"),
    "mut_exit_code_settles": ("ReceiptOnly", "OnlyReceiptSettles"),
    "mut_fresh_attempt": ("ExclusionHeld", "NoSendOverUnresolved"),
    "mut_absence_not_started": ("AbsenceUnresolved", "AtMostOneStart"),
}
WITNESSES = {
    "wit_second_taker": "NeverSecondTaker",
    "wit_late_answer": "NeverLateAnswer",
    "wit_lost_answer": "NeverLostAnswer",
    "wit_changed_before_mark": "NeverChangedBetweenReadAndMark",
    "wit_died_after_start": "NeverDiedAfterStart",
    "wit_settled": "NeverSettled",
    "wit_start_after_refusal": "NeverSecondStartAfterRefusal",
    "wit_review_never_started": "NeverReviewNeverStarted",
    "wit_review_still_running": "NeverReviewStillRunning",
    "wit_review_ended_no_receipt": "NeverReviewEndedNoReceipt",
}
EXPECTED = {
    **dict.fromkeys(DESIGN, PASS),
    **dict.fromkeys(LIVENESS, PASS),
    **{name: f"VIOLATED {rule}" for name, (_, rule) in MUTATIONS.items()},
    **{name: f"VIOLATED {rule}" for name, rule in WITNESSES.items()},
}
# What varies between runs of one model: clock times, temp paths, the machine.
VOLATILE = re.compile(
    r"^(TLC2 Version|Warning: Please run|\(Use the -nowarning|Running breadth-first|"
    r"Starting\.\.\.|Finished in|Finished computing|Progress\(|Computed \d+ initial|"
    r"Finished checking temporal|Checking \d+ branches)"
)
STANDARD_MODULE = re.compile(
    r"[^\s(]*/(Naturals|Integers|Sequences|FiniteSets|TLC)\.tla"
)
STATES = re.compile(r"^(\d+) states generated, (\d+) distinct", re.MULTILINE)


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def assumptions(name: str) -> tuple[str, ...]:
    return ASSUMPTIONS + LIVENESS.get(name, ("", ()))[1]


def verdict(name: str, text: str) -> str:
    if "\nexit=0\n" in text and "No error has been found" in text:
        return PASS
    invariant = re.search(r"Invariant ([A-Za-z0-9_]+) is violated", text)
    if invariant:
        return f"VIOLATED {invariant.group(1)}"
    if name in LIVENESS and re.search(r"Temporal propert\w+ .*violated", text):
        return f"VIOLATED {LIVENESS[name][0]}"
    return "NOT-PROVEN"


def run(name: str, jar: str, work: Path, results: Path) -> str:
    """One checker run; writes ``<name>.out`` at once and returns the summary row."""
    java = os.environ.get("JAVA") or shutil.which("java")
    if not java:
        raise SystemExit("no java")
    for source in (MODEL_DIR / MODEL, MODEL_DIR / f"{name}.cfg"):
        shutil.copy(source, work / source.name)
    single = name in MUTATIONS or name in WITNESSES
    command = [
        java, "-Xmx4g", "-XX:+UseParallelGC", "-cp", jar, "tlc2.TLC",
        "-config", f"{name}.cfg", "-workers", "1" if single else "4",
        "-metadir", str(work / "states" / name), "-cleanup",
        "-noGenerateSpecTE", "-lncheck", "final", MODEL,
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
        f"{name} cfg_sha256={sha(MODEL_DIR / f'{name}.cfg')} out_sha256={sha(out)} "
        f"states={states} distinct={distinct} seconds={seconds} "
        f"assumes={','.join(assumptions(name))} result={verdict(name, text)}"
    )


def main() -> int:
    jar = os.environ.get("TLA2TOOLS_JAR")
    if not jar:
        raise SystemExit("set TLA2TOOLS_JAR")
    results = MODEL_DIR / "results"
    results.mkdir(exist_ok=True)
    summary = results / "SUMMARY.txt"
    lines = [
        f"tlc: jar_sha256={sha(Path(jar))}",
        f"model: {MODEL} sha256={sha(MODEL_DIR / MODEL)}",
    ]
    wrong = []
    with tempfile.TemporaryDirectory() as tmp:
        for name in EXPECTED:
            row = run(name, jar, Path(tmp), results)
            lines.append(row)
            summary.write_text("\n".join(lines) + "\n", encoding="utf-8")
            sys.stdout.write(row + "\n")
            sys.stdout.flush()
            if not row.endswith(f"result={EXPECTED[name]}"):
                wrong.append(name)
    if wrong:
        sys.stderr.write(f"not the expected result: {' '.join(wrong)}\n")
    return 1 if wrong else 0


if __name__ == "__main__":
    raise SystemExit(main())
