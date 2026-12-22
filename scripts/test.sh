#!/bin/zsh
set -euo pipefail
TASK_ROOT=${0:A:h:h}
TASK_TEST_DIR=$(mktemp -d)
trap 'rm -rf "$TASK_TEST_DIR"' EXIT
cd "$TASK_ROOT"
/usr/bin/swiftc native/Policy.swift tests/main.swift -o "$TASK_TEST_DIR/policy-test"
"$TASK_TEST_DIR/policy-test"
TASK_PYTHON=${WHIP_PYTHON:-python3}
if ! "$TASK_PYTHON" -c 'import tomllib' 2>/dev/null; then
  TASK_PYTHON=/opt/homebrew/bin/python3
fi
"$TASK_PYTHON" -B -m unittest discover -s tests -p 'test_*.py'
/bin/zsh -n Install.command scripts/build.sh scripts/test.sh
/usr/bin/codesign --verify --deep --strict 'app/Codex 429 Resume.app'
/usr/bin/plutil -lint 'app/Codex 429 Resume.app/Contents/Info.plist'
