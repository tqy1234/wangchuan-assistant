#!/bin/zsh
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
python3 tools/restart_mac_service.py
result=$?
if [ "$result" -ne 0 ]; then
  echo 'Recovery did not complete. Diagnostics: runtime-data/diagnostics/mac-service.json and mac-service.log'
fi
read '?Press Enter to close this window.'
exit "$result"
