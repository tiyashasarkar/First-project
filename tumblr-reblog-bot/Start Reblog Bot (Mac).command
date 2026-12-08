#!/bin/bash
# Double-click me to start Reblog Bot.
cd "$(dirname "$0")" || exit 1
if /usr/bin/env python3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)" 2>/dev/null; then
  python3 app.py
else
  echo ""
  echo "Reblog Bot needs Python, which isn't on this Mac yet."
  echo "Opening the download page: install it, then double-click this file again."
  open "https://www.python.org/downloads/"
  read -r -p "Press Enter to close this window."
fi
