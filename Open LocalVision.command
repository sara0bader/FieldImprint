#!/bin/bash
set -e

cd -- "$(dirname -- "$0")"
export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin:/Library/Frameworks/Python.framework/Versions/Current/bin"
if ! command -v python3 >/dev/null || ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))'; then
    printf '\nLocalVision needs Python 3.9 or later. See README.md for setup.\n'
    printf 'Press Return to close. '
    read -r ignored
    exit 1
fi

export PYTHONPATH="$PWD/src${PYTHONPATH:+:$PYTHONPATH}"
python3 -m localvision serve --open "$@" || {
    printf '\nSee README.md for setup and troubleshooting. Press Return to close. '
    read -r ignored
    exit 1
}
