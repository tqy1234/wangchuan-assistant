#!/bin/zsh
set -e
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
if ! command -v gh >/dev/null 2>&1; then
  if command -v brew >/dev/null 2>&1; then
    brew install gh
  else
    echo 'Please install GitHub CLI (gh), then run this file again.'
    read '?Press Enter to close.'
    exit 1
  fi
fi
python3 tools/publish_github.py "$@"
echo 'Finished. Review the repository URL printed above.'
read '?Press Enter to close.'
