#!/bin/sh
# Build a wheel that contains what is in the tree right now.
#
# setuptools reuses build/lib between runs and never deletes files that have
# left the source tree, so a wheel built on top of an old build/ can ship
# package data that no longer exists. It happened: 72 skill directories were
# removed from skills_preloaded and a wheel built afterwards still carried all
# 81. Always clean first.
set -eu
cd "$(dirname "$0")/.."
rm -rf build dist ./*.egg-info
python3 -m pip wheel . --no-deps -w dist "$@"
ls -l dist
