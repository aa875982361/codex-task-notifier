#!/bin/sh
# Launch the desktop with a shared local app-server. No global environment change.
set -eu
exec python3 "$(dirname "$0")/start_sidebar.py" "$@"
