#!/bin/bash
# Temp helper: report which lines of the given files are admitted by the
# hardcoded-model baseline (those lines must not be edited).
ROOT="$1"; shift
BASE="$ROOT/config/hardcoded_model_config_baseline.yaml"
for f in "$@"; do
  rel="${f#"$ROOT"/}"
  hashes=$(grep -F -A2 "  - path: $rel" "$BASE" | grep content_sha1 | sed 's/.*content_sha1: //' | sort -u)
  if [ -z "$hashes" ]; then
    echo "== $rel: no baseline entries"
    continue
  fi
  echo "== $rel: baselined lines:"
  n=0
  total=$(wc -l < "$f")
  while [ "$n" -lt "$total" ]; do
    n=$((n + 1))
    line=$(sed -n "${n}p" "$f")
    stripped=$(printf '%s' "$line" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')
    [ -z "$stripped" ] && continue
    h=$(printf '%s' "$stripped" | sha1sum | sed 's/ .*//')
    if printf '%s' "$hashes" | grep -qx "$h"; then
      echo "  $n: $stripped"
    fi
  done
done
