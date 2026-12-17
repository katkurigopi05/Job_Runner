# Source from the pane that will run the agent. Never print the bearer token.
_jobrunner_token_file="$HOME/.config/jobrunner/kaggle-bridge.token"
if ! [ -r "$_jobrunner_token_file" ] || ! IFS= read -r OPENAI_API_KEY < "$_jobrunner_token_file"; then
    unset _jobrunner_token_file OPENAI_API_KEY
    return 1
fi
unset _jobrunner_token_file
[ -n "$OPENAI_API_KEY" ] || return 1
export OPENAI_API_KEY
export OPENAI_BASE_URL=http://127.0.0.1:8790/v1
export OPENAI_MODEL=qwen4-35b-a3b-ud-iq4-xs
export JOBRUNNER_KAGGLE_BRIDGE_ROOT="${JOBRUNNER_KAGGLE_BRIDGE_ROOT:-/private/tmp/jr-kaggle-bridge}"
export QWEN_CODE_SYSTEM_SETTINGS_PATH="$JOBRUNNER_KAGGLE_BRIDGE_ROOT/scripts/kaggle_agent_settings.json"
export PATH="$JOBRUNNER_KAGGLE_BRIDGE_ROOT/scripts/kaggle_agent_bin:$PATH"
