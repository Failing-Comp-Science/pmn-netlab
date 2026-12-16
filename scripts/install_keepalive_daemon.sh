#!/usr/bin/env bash
set -euo pipefail

LABEL="com.netlab.render-keepalive"
PLIST_PATH="${HOME}/Library/LaunchAgents/${LABEL}.plist"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DAEMON_SCRIPT="${REPO_ROOT}/scripts/render_keepalive_daemon.py"
LOG_PATH="/tmp/netlab-render-keepalive.log"
BACKEND_URL="${1:-https://pmn-netlab-backend.onrender.com}"
HEALTH_URL="${BACKEND_URL%/}/api/health"

if [[ "${1:-}" == "--uninstall" ]]; then
  launchctl bootout "gui/$(id -u)/${LABEL}" 2>/dev/null || true
  rm -f "$PLIST_PATH"
  echo "Removed LaunchAgent: $PLIST_PATH"
  exit 0
fi

mkdir -p "${HOME}/Library/LaunchAgents"
cat > "$PLIST_PATH" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/python3</string>
    <string>${DAEMON_SCRIPT}</string>
    <string>--url</string>
    <string>${HEALTH_URL}</string>
    <string>--interval</string>
    <string>300</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>${LOG_PATH}</string>
  <key>StandardErrorPath</key>
  <string>${LOG_PATH}</string>
</dict>
</plist>
EOF

launchctl bootout "gui/$(id -u)/${LABEL}" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST_PATH"
echo "Installed and started keep-alive daemon (${LABEL}) -> ${HEALTH_URL}"
echo "Logs: ${LOG_PATH}"
