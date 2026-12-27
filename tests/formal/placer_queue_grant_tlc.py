# SPDX-License-Identifier: MIT
"""Run TLC over docs/formal/placer_queue_grant and write its configs and results.

Usage: ``TLA2TOOLS_JAR=<jar> JAVA=<java> python3 -m tests.formal.placer_queue_grant_tlc [case ...]``.
One case at a time, ``-Xmx4g``, at most 4 workers, states on disk, 9 minute limit.
Every fault changes one knob of the case Model and breaks one rule of it, so
Model is each fault's restored control.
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

ROOT = Path(__file__).resolve().parents[2] / "docs" / "formal"
MODEL_DIR = ROOT / "placer_queue_grant"
RESULTS = MODEL_DIR / "results"
MODEL = "PlacerQueueGrant.tla"
MODULES = (
    MODEL_DIR / MODEL,
    MODEL_DIR / "Reach.tla",
    ROOT / "placer_grant" / "PlacerGrant.tla",
)
LIMIT_SECONDS = 540

# Bounds are model parameters, not operating limits.
DESIGN: dict[str, object] = {
    "AssignAndMarkOneWrite": True,
    "NoRoundWriter": True,
    "GrantWritten": True,
    "IdentityBeforeSend": True,
    "SettleBy": '"identity"',
    "AgeAsksSlot": True,
    "AgeWaitsForSlot": True,
    "WrapperIsNotEvidence": True,
    "FirstReportMade": True,
    "MomentKept": True,
    "UnreadSaysSo": True,
    "Grants": True,
    "NeedsLiveLease": True,
    "CasOnGeneration": True,
    "LineKeyCompared": True,
    "TakeoverHoldsMark": True,
    "SettledOnceGuard": True,
    "LateReceiptsOnly": False,
    "MaxGen": 2,
    "MaxSend": 2,
    "MaxLaunch": 2,
    "MaxEdit": 1,
    "MaxAtt": 1,
    "MaxMom": 2,
    "Lapses": True,
    "Crashes": False,
    "Deaths": False,
    "Edits": True,
    "Dups": True,
    "Lost": True,
    "Outage": True,
    "Patient": False,
    "Watch": '"none"',
}
RULES = (
    "TypeOK",
    "AtMostOneStart",
    "AtMostOneStartPerGrant",
    "NoExecWithoutItsGrant",
    "NoStaleExec",
    "OneAnswerPerGrant",
    "NoStaleSettle",
    "UnresolvedStaysHeld",
    "EveryPassReports",
    "FirstMomentKept",
    "UnreadIsNotEmpty",
    "NoForeignSettle",
    "NoUnleasedSettle",
    "NoSupersededWrite",
    "SettledOnce",
    "SettleEnabled",
)
PROPERTIES = ("Projection", "SendNumberOnlyGrows", "MarkKeptByTakeover")

# fault name -> (changed constants, the one rule it must break)
FAULTS: dict[str, tuple[dict[str, object], str]] = {
    "assign_mark_split": ({"AssignAndMarkOneWrite": False}, "Projection"),
    "round_writer": ({"NoRoundWriter": False}, "AtMostOneStart"),
    "consume_not_stored": ({"GrantWritten": False}, "NoExecWithoutItsGrant"),
    "identity_collapsed": ({"IdentityBeforeSend": False}, "AtMostOneStart"),
    "stale_receipt_credited": ({"SettleBy": '"lane"'}, "NoStaleSettle"),
    "age_marks_row_only": ({"AgeAsksSlot": False}, "NoStaleExec"),
    "age_frees_without_answer": ({"AgeWaitsForSlot": False}, "NoStaleExec"),
    "wrapper_credited": ({"WrapperIsNotEvidence": False}, "NoStaleExec"),
    "first_report_left_out": ({"FirstReportMade": False}, "EveryPassReports"),
    "moment_set_anew": ({"MomentKept": False}, "FirstMomentKept"),
    "unread_is_empty": ({"UnreadSaysSo": False}, "UnreadIsNotEmpty"),
    "refuses_all": ({"Grants": False, "Watch": '"clean"'}, "NeverClean"),
    "older_mark_credited": ({"SettleBy": '"older"'}, "NoStaleSettle"),
    "foreign_receipt_credited": ({"LineKeyCompared": False}, "NoForeignSettle"),
    "settle_without_lease": ({"NeedsLiveLease": False}, "NoUnleasedSettle"),
    # the added projection step keeps the lease guard, so this is not one of its steps.
    # Three generations, so that a successor's lease can lapse at all.
    "successor_without_lease": (
        {"NeedsLiveLease": False, "MaxGen": 3, "MaxMom": 3},
        "Projection",
    ),
    "cas_mark_only": ({"CasOnGeneration": False}, "NoSupersededWrite"),
    "takeover_drops_mark": ({"TakeoverHoldsMark": False}, "MarkKeptByTakeover"),
    "second_settle": ({"SettledOnceGuard": False}, "SettledOnce"),
    "receipts_after_takeover_only": ({"LateReceiptsOnly": True}, "SettleEnabled"),
}
REACHED: dict[str, tuple[str, str]] = {
    "clean": ("clean", "NeverClean"),
    "race": ("race", "NeverRace"),
    "stale_equal_text": ("staleEqualText", "NeverStaleEqualText"),
    "unresolved_hold": ("none", "NeverUnresolvedHold"),
    "revoke_then_takeover": ("revokedTakeover", "NeverRevokedTakeover"),
    "late_receipt": ("none", "NeverLateReceipt"),
    "late_start_after_lapse": ("lateAfterLapse", "NeverLateAfterLapse"),
    "late_start_after_age": ("lateAfterAge", "NeverLateAfterAge"),
    "crash_before_commit": ("cutBeforeCommit", "NeverDoneAfterCutBeforeCommit"),
    "crash_after_commit": ("cutAfterCommit", "NeverDoneAfterCutAfterCommit"),
    "crash_after_consume": ("cutAfterConsume", "NeverHeldAfterCutAfterConsume"),
    "crash_after_start": ("cutAfterStart", "NeverDoneAfterCutAfterStart"),
    "settle_receipt_then_takeover": ("receiptFirst", "NeverSettledReceiptThenTakeover"),
    "settle_takeover_then_receipt": (
        "takeoverFirst",
        "NeverSettledTakeoverThenReceipt",
    ),
    "held_reassigned_with_receipt": ("none", "NeverHeldReassignedWithReceipt"),
}
# Stories that need an order of steps; their properties live in Reach.tla.
ORDERED = (
    "NeverStartAfterSlotWasTaken",
    "NeverSettledAfterCrashMidRun",
    "NeverHeldWithReceiptAfterCrashMidRun",
)


def cases() -> dict[
    str, tuple[dict[str, object], tuple[str, ...], tuple[str, ...], str]
]:
    """name -> (constants, invariants, properties, expected rule or PASS)."""
    found = {"Model": (DESIGN, RULES, PROPERTIES, "PASS")}
    found["strict_projection"] = (DESIGN, (), ("ProjectionStrict",), "ProjectionStrict")
    for name, (change, rule) in FAULTS.items():
        inv = () if rule in PROPERTIES else (rule,)
        prop = (rule,) if rule in PROPERTIES else ()
        constants = {**DESIGN, **change}
        # refuses_all passes "never clean": the fault is that the story is gone
        expected = "PASS" if name == "refuses_all" else rule
        found[f"mut_{name}"] = (constants, inv, prop, expected)
        # The restored control of every other fault IS the case Model: the same
        # constants, with this rule among all the others. refuses_all's is wit_clean.
    for name, (watch, rule) in REACHED.items():
        stopped = {"Crashes": True, "Deaths": True} if name.startswith("crash") else {}
        found[f"wit_{name}"] = (
            {**DESIGN, **stopped, "Watch": f'"{watch}"'},
            (rule,),
            (),
            rule,
        )
    found["wit_start_after_slot_was_taken"] = (
        DESIGN,
        (),
        ("NeverStartAfterSlotWasTaken",),
        "NeverStartAfterSlotWasTaken",
    )
    stopped_after = {
        **DESIGN,
        "Crashes": True,
        "Deaths": True,
        "Watch": '"cutAfterStart"',
    }
    # violated: a successor settles that line by the mark's identity
    found["chk_no_settle_after_crash_mid_run"] = (
        stopped_after,
        (),
        ("NeverSettledAfterCrashMidRun",),
        "NeverSettledAfterCrashMidRun",
    )
    # where the statement by lease generation differs from the one on the mark
    found["old_statement_by_generation"] = (
        {**DESIGN, "Watch": '"genSettle"'},
        ("NoStaleSettleByGeneration",),
        (),
        "NoStaleSettleByGeneration",
    )
    found["wit_held_with_receipt_after_crash"] = (
        stopped_after,
        ("NeverHeldWithReceiptAfterCrashMidRun",),
        (),
        "NeverHeldWithReceiptAfterCrashMidRun",
    )
    return found


def _text(value: object) -> str:
    return str(value).upper() if isinstance(value, bool) else str(value)


def config(
    constants: dict[str, object], inv: tuple[str, ...], prop: tuple[str, ...]
) -> str:
    lines = [f"CONSTANT {key} = {_text(value)}" for key, value in constants.items()]
    lines.append("SPECIFICATION Spec")
    lines += [f"INVARIANT {name}" for name in inv]
    lines += [f"PROPERTY {name}" for name in prop]
    lines.append("CHECK_DEADLOCK FALSE")
    return "\n".join(lines) + "\n"


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(name: str, jar: str, java: str) -> str:
    constants, inv, prop, expected = cases()[name]
    cfg = MODEL_DIR / f"{name}.cfg"
    cfg.write_text(config(constants, inv, prop))
    model = "Reach.tla" if any(p in ORDERED for p in (*inv, *prop)) else MODEL
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        for source in (*MODULES, cfg):
            shutil.copy(source, work / source.name)
        started = time.monotonic()
        try:
            done = subprocess.run(
                [
                    java,
                    "-Xmx4g",
                    "-XX:+UseParallelGC",
                    "-XX:ParallelGCThreads=4",
                    "-cp",
                    jar,
                    "tlc2.TLC",
                    "-config",
                    cfg.name,
                    "-workers",
                    "4",
                    "-metadir",
                    str(work / "states"),
                    model,
                ],
                cwd=work,
                capture_output=True,
                text=True,
                timeout=LIMIT_SECONDS,
                check=False,
            )
            output, code = done.stdout + done.stderr, done.returncode
        except subprocess.TimeoutExpired as error:
            output, code = str(error.stdout or ""), None
        seconds = round(time.monotonic() - started)
    output = output.replace(tmp, "<work>")
    # no local path or machine line is recorded
    output = re.sub(r"jar:file:[^!]*!", "jar:file:<jar>!", output)
    output = re.sub(r"/tmp/tlc-\d+", "<tlc>", output)
    output = re.sub(r" \[pid: \d+\] \([^)]*\)\.", ".", output)
    (RESULTS / f"{name}.out").write_text(output)
    counts = re.findall(r"(\d+) states generated, (\d+) distinct states", output)
    states, distinct = counts[-1] if counts else ("?", "?")
    broken = re.search(r"(?:Invariant|Action property) (\w+) is violated", output)
    if code is None:
        result = "DID-NOT-END"
    elif broken:
        result = f"VIOLATED {broken.group(1)}"
    elif code == 0 and "No error has been found" in output:
        result = "PASS"
    else:
        # a property from an INSTANCE is reported by its line, not its name
        line = re.search(
            r"Action property line \d+.*? of module (\w+) is violated", output
        )
        result = f"VIOLATED {prop[0]}" if line and prop else "ERROR"
    want = "PASS" if expected == "PASS" else f"VIOLATED {expected}"
    return (
        f"{name} cfg_sha256={sha(cfg)} out_sha256={sha(RESULTS / f'{name}.out')} "
        f"states={states} distinct={distinct} seconds={seconds} "
        f"result={result} expected={want.replace(' ', ':')} ok={'yes' if result == want else 'NO'}"
    )


def main(argv: list[str]) -> int:
    jar = os.environ.get("TLA2TOOLS_JAR")
    java = os.environ.get("JAVA") or shutil.which("java")
    if not jar or not java:
        raise SystemExit("set TLA2TOOLS_JAR and JAVA")
    RESULTS.mkdir(exist_ok=True)
    summary = RESULTS / "SUMMARY.txt"
    header = [f"tlc: jar_sha256={sha(Path(jar))}"] + [
        f"model: {m.name} sha256={sha(m)}" for m in MODULES
    ]
    failed = 0
    for name in argv or list(cases()):
        line = run(name, jar, java)
        print(line, flush=True)
        failed += line.endswith("ok=NO")
        kept = []
        if summary.exists():
            kept = [
                row
                for row in summary.read_text().splitlines()
                if not row.startswith(("tlc:", "model:", f"{name} "))
            ]
        summary.write_text("\n".join([*header, *kept, line]) + "\n")
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
