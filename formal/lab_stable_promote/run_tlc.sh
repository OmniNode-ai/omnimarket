#!/usr/bin/env bash
# Runs the whole LabStablePromote matrix and writes results/<cfg>.out and results/SUMMARY.txt.
# TLC exits 0 on no error and 12 on a violation. -deadlock is passed because the finished and
# crashed states of every actor are terminal on purpose. Run from any directory.
# TLA2TOOLS_JAR and JAVA name the jar and the java binary; the jar's sha256 goes into SUMMARY.txt.
set -euo pipefail
cd "$(dirname "$0")"
JAR="${TLA2TOOLS_JAR:-tla2tools.jar}"
RUN="${JAVA:-java}"
mkdir -p results
MATRIX=(base base_rollback_at_quota M1_no_fence M2_no_watchdog M3_no_quiesce M4_no_rollforward
        wit_promoted wit_restored wit_stale_refused wit_watchdog_used wit_rolled_back_at_quota)
sha() { sha256sum "$1" | cut -d' ' -f1; }
{
  echo "model: LabStablePromote.tla sha256=$(sha LabStablePromote.tla)"
  echo "tlc: $("$RUN" -cp "$JAR" tlc2.TLC -h 2>&1 | head -1 || true) tla2tools.jar sha256=$(sha "$JAR")"
  for c in "${MATRIX[@]}"; do
    rc=0
    "$RUN" -XX:+UseParallelGC -Xmx2g -cp "$JAR" tlc2.TLC -deadlock -config "$c.cfg" -workers 2 \
      -metadir "/tmp/lsp-$c" -cleanup LabStablePromote.tla > "results/$c.raw" 2>&1 || rc=$?
    grep -v -E '^(Finished in|Starting\.\.\.|Finished computing|Computing initial|TLC2 Version|Running breadth|Parsing file|Semantic|SANY|Starting SANY|Linting|Trace exploration|Implied-temporal|Checking|Progress)' "results/$c.raw" \
      | sed -E 's#/tmp/[^ ]*##g' > "results/$c.out" || true
    rm -f "results/$c.raw" LabStablePromote_TTrace_*
    echo "exit=$rc" >> "results/$c.out"
    if [ "$rc" = 0 ]; then r=PASS; else r="VIOLATED $(grep -m1 -oE '(Invariant|Temporal property|Action property) [A-Za-z0-9_]+ (is|was) violated' "results/$c.out" | cut -d' ' -f1-3 | sed 's/ was$//;s/ is$//') (exit=$rc)"; fi
    echo "$c cfg_sha256=$(sha "$c.cfg") out_sha256=$(sha "results/$c.out") result=$r"
  done
} | tee results/SUMMARY.txt
