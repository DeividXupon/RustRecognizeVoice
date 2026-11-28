#!/bin/sh
# Lefthook's script interface preserves Git's message path as one argument, including spaces.
exec python3 scripts/check-commit-msg.py --git-cleanup -- "$1"
