#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
if [ -z "${OPENAI_API_KEY:-}" ]; then
    JOBRUNNER_KAGGLE_BRIDGE_ROOT="$root"
    . "$root/scripts/kaggle_agent_env.sh" || {
        printf '%s\n' 'Start the Kaggle bridge before launching the agent.' >&2
        exit 1
    }
fi
exec "$root/.venv/bin/python" -I "$root/scripts/kaggle_agent.py" "$@"
