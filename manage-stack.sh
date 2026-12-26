#!/usr/bin/env bash
# Manage the systemd --user services defined in services.json (next to this
# script). Thin wrapper around stackctl.py (Python 3, stdlib only).
# See stackctl.py --help / README.md for the full command list.
exec python3 "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/stackctl.py" "$@"
