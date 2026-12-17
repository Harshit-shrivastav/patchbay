#!/usr/bin/env bash
# Build a fresh git repo holding the shoplite bug in its broken state.
# Used by the demo and by anyone who cloned the project: the example ships as
# plain files, this turns them into the git repo the isolation layer needs.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
src="$here/examples/shoplite"
target="${1:-${TMPDIR:-/tmp}/patchbay-demo}"

rm -rf "$target"
mkdir -p "$target"
# copy the sources, never the nested .git
tar -C "$src" --exclude=.git -cf - . | tar -C "$target" -xf -

cd "$target"
git init -q -b main
git add -A
git -c user.email=demo@patchbay.local -c user.name=patchbay commit -qm "shoplite 1.4.2 (broken state)"
echo "$target"
