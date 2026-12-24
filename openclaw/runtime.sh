# Source from the checkout root in each terminal used for the live demo.
umask 077
export PATH="$PWD/.local/cli/node_modules/.bin:$PWD/.local/runtime/bin:$PATH"
unset OPENCLAW_PROFILE OPENCLAW_STATE_DIR OPENCLAW_CONFIG_PATH OPENCLAW_WORKSPACE_DIR
unset OPENCLAW_GATEWAY_TOKEN OPENCLAW_GATEWAY_URL OPENSHELL_GATEWAY OPENSHELL_GATEWAY_ENDPOINT
export OPENCLAW_HOME="$PWD/.local/claw"
export XDG_CONFIG_HOME="$PWD/.local/shell/config"
export XDG_DATA_HOME="$PWD/.local/shell/data"
export XDG_STATE_HOME="$PWD/.local/shell/state"
export OPENSHELL_LOCAL_TLS_DIR="$XDG_STATE_HOME/openshell/tls"
export LP_OPENCLAW_AGENT=lostdesk
export LP_AGENT_API_ORIGIN=http://host.openshell.internal:8765
export LP_BIND=127.0.0.1 LP_PORT=8765
