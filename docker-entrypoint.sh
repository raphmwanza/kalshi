#!/bin/sh
set -e

STRATEGY="${BOT_STRATEGY:-tennis}"
INTERVAL="${BOT_INTERVAL:-30}"
LOG_LEVEL="${LOG_LEVEL:-INFO}"

LIVE_FLAG=""
LOOP_FLAG=""

live_on() {
    v=$(printf '%s' "${1:-}" | tr '[:upper:]' '[:lower:]')
    [ "$v" = "1" ] || [ "$v" = "true" ] || [ "$v" = "yes" ] || [ "$v" = "on" ]
}

# Read-only journal dashboard. No Kalshi key is required.
mode=$(printf '%s' "${BOT_MODE:-trade}" | tr '[:upper:]' '[:lower:]')
if [ "$mode" = "dashboard" ] || [ "${1:-}" = "dashboard" ]; then
    echo "Starting trade dashboard on port ${PORT:-8080}"
    exec python -m src.journal.web
fi

app_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

# Local report and help commands can run before account setup.
case "${1:-}" in
    tennis-report|--help|-h) exec python "$app_dir/cli.py" "$@" ;;
esac

# PEM body in the environment skips the file entirely.
# A worker that only uses dashboard-stored accounts has no env key. It may
# start when the encryption key and database URL are set; the cycle loader
# still refuses to decrypt if the Fernet key is missing or invalid.
if [ -z "${KALSHI_PRIVATE_KEY:-}${KALSHI_ACCOUNTS:-}${KALSHI_API_KEY_ID_1:-}${KALSHI_API_KEY_1:-}" ]; then
    found=""
    if [ -n "${KALSHI_PRIVATE_KEY_PATH:-}" ] && [ -f "$KALSHI_PRIVATE_KEY_PATH" ]; then
        found="$KALSHI_PRIVATE_KEY_PATH"
    else
        for dir in /run/kalshi /host-project /app; do
            for name in kalshi_private_key.pem kalshi_private_key; do
                if [ -f "$dir/$name" ]; then
                    found="$dir/$name"
                    break 2
                fi
            done
        done
    fi
    if [ -n "$found" ]; then
        export KALSHI_PRIVATE_KEY_PATH="$found"
    elif [ -n "${KEYS_ENCRYPTION_KEY:-}" ] && [ -n "${DATABASE_URL:-}" ]; then
        echo "No environment Kalshi key. Enabled accounts will be loaded from the database."
    else
        echo "Kalshi private key not found." >&2
        echo "Place kalshi_private_key.pem or kalshi_private_key in ./secrets on the host," >&2
        echo "set KALSHI_PRIVATE_KEY to the PEM body, or paste accounts in the dashboard" >&2
        echo "with KEYS_ENCRYPTION_KEY and DATABASE_URL set on this service." >&2
        exit 1
    fi
fi

if live_on "${BOT_LIVE:-${LIVE_TRADING_ENABLED:-false}}"; then
    LIVE_FLAG="--live"
fi

if live_on "${BOT_LOOP:-true}"; then
    LOOP_FLAG="--loop"
fi

if [ $# -gt 0 ]; then
    exec python "$app_dir/cli.py" "$@"
fi

case "$STRATEGY" in
    tennis)
        exec python "$app_dir/cli.py" run --tennis $LIVE_FLAG $LOOP_FLAG --interval "$INTERVAL" --log-level "$LOG_LEVEL"
        ;;
    safe-compounder)
        exec python "$app_dir/cli.py" run --safe-compounder $LIVE_FLAG $LOOP_FLAG --interval "$INTERVAL" --log-level "$LOG_LEVEL"
        ;;
    directional)
        exec python "$app_dir/cli.py" run $LIVE_FLAG --log-level "$LOG_LEVEL"
        ;;
    *)
        echo "Unknown BOT_STRATEGY='$STRATEGY' (use tennis, safe-compounder, or directional)" >&2
        exit 1
        ;;
esac
