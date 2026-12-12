#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
PYTHON=${PYTHON:-.venv/bin/python}
export MESSENGER_CONFIG="$PWD/tests/fixture-config.json"
unset MESSENGER_LIVE_SEND PYTHONPATH PYTHONHOME
# Use two profiles for the dashboard tests; the browser fixture includes extra fake identities.
for file in test_delayed_reply.py test_generic_inbox.py test_greeting_reply.py test_reply_context.py test_reply_history.py; do
  "$PYTHON" "$file"
done
if [[ ${1:-} == --browser ]]; then
  "$PYTHON" -u test_autoreply_fixture.py
  "$PYTHON" -u test_autoreply_fixture.py --draft-only
  MESSENGER_CONFIG="$PWD/tests/web-fixture-config.json" "$PYTHON" -u test_settings_web.py
fi
