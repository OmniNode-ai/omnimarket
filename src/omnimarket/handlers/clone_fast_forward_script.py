# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The shell script that brings one clone to the tip of its branch, shared by the nodes that keep a clone current.

A tracked file edited in place (a settings-set) is backed up as a patch first and laid over the new head when it
applies, so a dirty file neither blocks the fast-forward nor is lost (OMN-26966).
"""

from __future__ import annotations

# Runs on the host that holds the clone: argv is (path, ref). Prints KEY=value lines and always
# exits 0, so a transport failure (nonzero exit) is told apart from a refusal. A path may be written
# `$HOME/...`, `~/...` or `$OMNI_HOME/...`, expanded on that host. The here/there comparison uses a
# physical cd so a `..` after a symlinked registry root resolves where the kernel does (OMN-19998).
HOST_SCRIPT = r"""
p=$1; ref=$2; reapply=${3:-}
case "$p" in
  "~/"*) p="$HOME/${p#"~/"}" ;;
  '$HOME/'*) p="$HOME/${p#'$HOME/'}" ;;
  '$OMNI_HOME/'*)
    if [ -z "${OMNI_HOME:-}" ]; then echo STATE=PATH_UNRESOLVED; exit 0; fi
    p="$OMNI_HOME/${p#'$OMNI_HOME/'}" ;;
esac
case "$p" in /*) ;; *) echo STATE=PATH_UNRESOLVED; exit 0 ;; esac
[ -d "$p" ] || { echo STATE=PATH_MISSING; exit 0; }
top=$(git -C "$p" rev-parse --show-toplevel 2>/dev/null) || { echo STATE=NOT_A_CLONE; exit 0; }
here=$(cd -P "$p" && pwd -P); there=$(cd -P "$top" && pwd -P)
[ "$here" = "$there" ] || { echo STATE=NOT_A_CLONE; exit 0; }
echo BEFORE=$(git -C "$p" rev-parse HEAD 2>/dev/null)
if ! err=$(git -C "$p" fetch --quiet origin "+refs/heads/$ref:refs/remotes/origin/$ref" 2>&1); then
  echo STATE=FETCH_FAILED; echo "MESSAGE=$err" | tr '\n' ' '; echo; exit 0
fi
echo ORIGIN=$(git -C "$p" rev-parse "refs/remotes/origin/$ref")
branch=$(git -C "$p" symbolic-ref --short -q HEAD || echo "")
if [ "$branch" = "$ref" ]; then
  if ! git -C "$p" merge --quiet --ff-only "refs/remotes/origin/$ref" >/dev/null 2>&1 \
      && [ -n "$(git -C "$p" status --porcelain --untracked-files=no)" ]; then
    # A tracked file edited in place (a settings-set) holds the fast-forward back: keep the edit as a patch
    # first, move the clone to origin, then lay the edit over the new head when the third argument is `reapply` and it applies (OMN-26966).
    bk="${XDG_STATE_HOME:-$HOME/.local/state}/omni/declared-clone-backup/$(basename "$p")-$(date -u +%Y%m%dT%H%M%SZ)"
    mkdir -p "$bk"
    git -C "$p" diff --binary HEAD > "$bk/dirty.patch"
    git -C "$p" status --porcelain --untracked-files=no > "$bk/status.txt"
    git -C "$p" reset --quiet --hard HEAD
    git -C "$p" merge --quiet --ff-only "refs/remotes/origin/$ref" >/dev/null 2>&1
    if [ "$reapply" != reapply ]; then
      echo "MESSAGE=dirty tracked files were backed up in $bk; the clone holds origin"
    elif git -C "$p" apply --3way "$bk/dirty.patch" >/dev/null 2>&1; then
      git -C "$p" reset --quiet
      echo "MESSAGE=dirty tracked files were backed up in $bk and applied again on the new head"
    else
      git -C "$p" reset --quiet --hard HEAD
      echo "MESSAGE=dirty tracked files did not apply on the new head; the edit is kept in $bk/dirty.patch"
    fi
  fi
else
  echo "MESSAGE=clone is on '${branch:-a detached head}', not '$ref'"
fi
echo AFTER=$(git -C "$p" rev-parse HEAD 2>/dev/null)
echo STATE=READ
"""

__all__ = ["HOST_SCRIPT"]
